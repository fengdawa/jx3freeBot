# 剑三助手 · LLBot 插件版迁移说明

当前发布目标是 LuckyLillia LLBot 原生插件，不再部署 AstrBot，也不再运行独立 OneBot
Python 服务。插件入口在 `llbot_plugin_jx3/`，Node/TypeScript 负责消息、权限、
指令和生命周期，包内 Python worker 复用已经验证的查询、渲染和区服偏好代码。

## 交付结构

- `llbot_plugin_jx3/` 是带 `llbot` manifest 的 npm 插件包。
- `jx3_bot/` 是 worker 使用的 Python 查询核心，不是 systemd 服务。
- `scripts/deploy-llbot-plugin.ps1` 负责类型检查、打包、SSH 上传、SHA-256 校验、旧包备份、npm 安装和 LLBot 重启。
- `deploy/llbot/llbot.service` 仅记录 LLBot 主服务示例，剑三助手不再单独安装 systemd 服务。

## 测试机部署

```powershell
.\scripts\deploy-llbot-plugin.ps1 `
  -Target '<SSH账号>@<主机>' `
  -LlbotDir '/opt/llbot/9.2.1'
```

测试机需要 LLBot 9.2.1、Node.js 22.15、Python 3.12 和 `httpx`。部署后在 LLBot
WebUI 启用“剑三助手”，填写 `adminIds`、`allowedGroupIds` 和测试私聊账号，验证
`/jx3 帮助`、`/剑三 新闻`、`/jx3 状态`。

## 运行边界

群聊默认要求 @ 机器人，空群白名单拒绝所有群消息，私聊默认只开放管理员。普通聊天
不进入查询。查询接口失败时只返回脱敏提示，日志不记录令牌、QQ 号、原始帧或消息正文。
事件推送、趣味开关和未验收能力默认关闭。

## 回滚

部署脚本会把现有 `node_modules/@jx3tool/llbot-plugin-jx3` 压缩到 LLBot 目录下的
`.backups/`。停止 LLBot，恢复该压缩包后再启动即可。首次部署无旧目录时，直接在
WebUI 关闭并卸载插件。

