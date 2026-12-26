import { spawn, type ChildProcessWithoutNullStreams } from 'node:child_process'
import { createInterface } from 'node:readline'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import type { Config } from './config.js'

export interface WorkerContext {
  platform: string
  sessionId: string
  userId: string
  groupId: string
  isAdmin: boolean
  isGroupAdmin: boolean
}

interface WorkerRequest {
  id: number
  text: string
  context: WorkerContext
  config: Pick<Config, 'dataDir' | 'defaultServer' | 'queryTimeoutSeconds' | 'maxItems'>
}

interface WorkerResponse {
  id: number
  ok: boolean
  reply?: string
  error?: string
}

type Pending = { resolve: (value: string) => void; reject: (error: Error) => void }

export class WorkerClient {
  private child?: ChildProcessWithoutNullStreams
  private sequence = 0
  private readonly pending = new Map<number, Pending>()
  private starting?: Promise<void>

  constructor(
    private readonly pythonPath: string,
    private readonly dataDir: string,
    private readonly logger: { warn(message: string, ...args: unknown[]): void; error(message: string, ...args: unknown[]): void },
  ) {}

  private async start(): Promise<void> {
    if (this.child) return
    if (this.starting) return this.starting
    this.starting = (async () => {
      const packageRoot = resolve(dirname(fileURLToPath(import.meta.url)), '..')
      const worker = join(packageRoot, 'python_worker.py')
      const pythonRoot = join(packageRoot, 'python')
      const child = spawn(this.pythonPath, [worker], {
        cwd: packageRoot,
        stdio: ['pipe', 'pipe', 'pipe'],
        env: {
          ...process.env,
          PYTHONPATH: [pythonRoot, process.env.PYTHONPATH].filter(Boolean).join(process.platform === 'win32' ? ';' : ':'),
          PYTHONUNBUFFERED: '1',
          JX3_DATA_DIR: resolve(process.cwd(), this.dataDir),
        },
        windowsHide: true,
      })
      this.child = child
      const lines = createInterface({ input: child.stdout })
      lines.on('line', line => this.handleLine(line))
      child.stderr.on('data', chunk => {
        const text = String(chunk).trim()
        if (text) this.logger.warn('Python worker: %s', text)
      })
      child.once('error', error => this.fail(error instanceof Error ? error : new Error(String(error))))
      child.once('exit', (code, signal) => {
        this.child = undefined
        if (code !== 0 && code !== null) this.fail(new Error(`Python worker exited with code ${code}`))
        else if (signal) this.fail(new Error(`Python worker stopped by ${signal}`))
        else this.fail(new Error('Python worker stopped'))
      })
      await new Promise<void>((resolveStart, rejectStart) => {
        const timer = setTimeout(() => resolveStart(), 1000)
        child.once('spawn', () => {
          clearTimeout(timer)
          resolveStart()
        })
        child.once('error', error => {
          clearTimeout(timer)
          rejectStart(error)
        })
      })
    })()
    try {
      await this.starting
    } finally {
      this.starting = undefined
    }
  }

  private handleLine(line: string): void {
    let response: WorkerResponse
    try {
      response = JSON.parse(line) as WorkerResponse
    } catch {
      this.logger.warn('Python worker returned invalid JSON')
      return
    }
    const pending = this.pending.get(response.id)
    if (!pending) return
    this.pending.delete(response.id)
    if (response.ok) pending.resolve(response.reply ?? '')
    else pending.reject(new Error(response.error || 'Python worker request failed'))
  }

  private fail(error: Error): void {
    this.child = undefined
    for (const pending of this.pending.values()) pending.reject(error)
    this.pending.clear()
  }

  async request(text: string, context: WorkerContext, config: Pick<Config, 'defaultServer' | 'queryTimeoutSeconds' | 'maxItems'>): Promise<string> {
    await this.start()
    const child = this.child
    if (!child || !child.stdin.writable) throw new Error('Python worker is unavailable')
    const id = ++this.sequence
    const request: WorkerRequest = {
      id,
      text,
      context,
      config: {
        dataDir: this.dataDir,
        defaultServer: config.defaultServer,
        queryTimeoutSeconds: config.queryTimeoutSeconds,
        maxItems: config.maxItems,
      },
    }
    const result = new Promise<string>((resolve, reject) => this.pending.set(id, { resolve, reject }))
    child.stdin.write(`${JSON.stringify(request)}\n`)
    return result
  }

  close(): void {
    const child = this.child
    this.child = undefined
    this.fail(new Error('Python worker closed'))
    child?.stdin.end()
    child?.kill()
  }
}
