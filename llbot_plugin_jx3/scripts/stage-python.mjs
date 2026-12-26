import { cp, mkdir, rm } from 'node:fs/promises'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const source = resolve(root, '..', 'jx3_bot')
const target = join(root, 'python', 'jx3_bot')
await rm(target, { recursive: true, force: true })
await mkdir(join(root, 'python'), { recursive: true })
const excluded = new Set(['adapter.py', 'bot.py', 'config.py', 'config.example.toml', 'migration.py',
  'onebot.py', '__main__.py', 'persistence.py', 'sender.py', 'web.py'])
await cp(source, target, {
  recursive: true,
  filter: (path) => {
    const relative = path.slice(source.length + 1).replaceAll('\\', '/')
    const top = relative.split('/')[0]
    return !relative.includes('__pycache__') && !relative.includes('.pytest_cache')
      && !relative.startsWith('tests/') && !relative.startsWith('deploy/') && !relative.startsWith('webui/')
      && !excluded.has(top)
  },
})
