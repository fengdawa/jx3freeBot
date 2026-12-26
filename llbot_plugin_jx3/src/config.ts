import { Schema } from '@luckylillia-dev/plugin-sdk'

export interface Config {
  pythonPath: string
  dataDir: string
  defaultServer: string
  queryTimeoutSeconds: number
  maxItems: number
  adminIds: string[]
  allowedGroupIds: string[]
  allowedPrivateIds: string[]
  privateEnabled: boolean
  groupRequireAt: boolean
}

export const Config: Schema<Config> = Schema.intersect([
  Schema.object({
    pythonPath: Schema.string().default('python3')
      .description('Python 3.12 可执行文件路径。Windows 可填 python，Linux 通常填 python3。'),
    dataDir: Schema.string().default('data/jx3')
      .description('插件状态目录，保存区服偏好和查询日志。相对路径以 LLBot 工作目录为基准。'),
  }).description('运行环境'),
  Schema.object({
    defaultServer: Schema.string().default('')
      .description('全局默认区服，留空时要求指令提供区服。'),
    queryTimeoutSeconds: Schema.natural().min(1).max(8).default(8)
      .description('资料接口请求超时秒数。'),
    maxItems: Schema.natural().min(1).max(5).default(5)
      .description('单次结果最多展示条数。'),
  }).description('查询设置'),
  Schema.object({
    adminIds: Schema.array(Schema.string()).default([])
      .description('机器人管理员 QQ 号。状态和管理指令只对这些账号开放。'),
    allowedGroupIds: Schema.array(Schema.string()).default([])
      .description('允许使用机器人的群号。空列表拒绝全部群聊。'),
    allowedPrivateIds: Schema.array(Schema.string()).default([])
      .description('允许私聊的 QQ 号。留空时继承管理员账号。'),
    privateEnabled: Schema.boolean().default(true)
      .description('是否启用私聊。'),
    groupRequireAt: Schema.boolean().default(true)
      .description('群聊是否要求先 @ 机器人。'),
  }).description('访问控制'),
])
