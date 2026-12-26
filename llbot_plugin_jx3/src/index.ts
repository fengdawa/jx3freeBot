import { h, type Context, type Session } from '@luckylillia-dev/plugin-sdk'
import { Config, type Config as PluginConfig } from './config.js'
import { WorkerClient, type WorkerContext } from './worker-client.js'

export { Config }
export const name = 'jx3'
export const inject = ['commands', 'bots']

function validId(value: unknown): value is string {
  return typeof value === 'string' && /^[1-9][0-9]{0,19}$/.test(value)
}

function isConfiguredOwner(ctx: Context, config: PluginConfig, session: Session): boolean {
  if (!session.userId) return false
  if (config.adminIds.includes(session.userId)) return true
  return ctx.commands.isOwner({ platform: session.platform, userId: session.userId })
}

function isGroupAdmin(session: Session): boolean {
  const roles = session.event.member?.roles ?? []
  return roles.some(role => role.name === 'owner' || role.name === 'admin' || role.name === 'administrator'
    || role.id === '4' || role.id === '3')
}

function allowed(session: Session, config: PluginConfig): boolean {
  if (!session.userId || !validId(session.userId)) return false
  if (session.isDirect) {
    if (!config.privateEnabled) return false
    const privateIds = config.allowedPrivateIds.length ? config.allowedPrivateIds : config.adminIds
    return privateIds.includes(session.userId)
  }
  if (!session.guildId || !config.allowedGroupIds.includes(session.guildId)) return false
  return !config.groupRequireAt || session.stripped.atSelf
}

function toText(value: unknown): string {
  if (typeof value !== 'string') return ''
  return h.parse(value)
    .filter(element => element.type === 'text')
    .map(element => String(element.attrs.content ?? ''))
    .join('')
    .trim()
}

function workerContext(session: Session, owner: boolean): WorkerContext {
  return {
    platform: session.platform,
    sessionId: `${session.platform}:${session.selfId}:${session.isDirect ? `private:${session.userId}` : `group:${session.guildId}`}`,
    userId: session.userId ?? '',
    groupId: session.isDirect ? '' : session.guildId ?? '',
    isAdmin: owner,
    isGroupAdmin: isGroupAdmin(session),
  }
}

export function apply(ctx: Context, config: PluginConfig): void {
  const logger = ctx.logger(name)
  const worker = new WorkerClient(config.pythonPath, config.dataDir, logger)
  ctx.effect(() => () => worker.close())

  const action = async (argv: { session: Session }, raw?: string) => {
    const session = argv.session
    if (!allowed(session, config)) return
    const query = toText(raw ?? '')
    const owner = isConfiguredOwner(ctx, config, session)
    try {
      const reply = await worker.request(query ? `/jx3 ${query}` : '/jx3 帮助', workerContext(session, owner), config)
      return reply ? h.text(reply) : undefined
    } catch (error) {
      logger.error('剑三助手处理失败：%s', error instanceof Error ? error.message : String(error))
      return h.text('剑三助手暂时不可用，请检查 Python 3.12 和插件日志。')
    }
  }

  ctx.command('jx3 [query:text]', '剑网3资料与资讯查询', { authority: 'everyone' }).action(action)
  ctx.command('剑三 [query:text]', '剑网3资料与资讯查询', { authority: 'everyone' }).action(action)
}
