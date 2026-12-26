# 剑三助手 LLBot 插件版

这是 LuckyLillia LLBot 原生插件包。消息接收、指令注册、权限过滤和回复由 LLBot 完成，查询与区服偏好由插件内的 Python worker 处理。项目不依赖 AstrBot，也不启动独立 OneBot 服务。

插件要求 LLBot 9.2.1 或更高版本、Node.js 22.15 或更高版本和 Python 3.12。配置中将 `allowedGroupIds` 填入测试群号，将 `adminIds` 和 `allowedPrivateIds` 填入获准账号。群聊默认要求先 @ 机器人，私聊默认只允许管理员。

## 本地打包

在仓库根目录执行：

```powershell
Set-Location .\llbot_plugin_jx3
npm ci
npm run check
npm pack
```

`prepack` 会把当前仓库的 `../jx3_bot/` 查询代码复制进包内并编译 TypeScript，生成可安装的 npm 插件包。

## 测试机安装

从仓库根目录执行：

```powershell
.\scripts\deploy-llbot-plugin.ps1 -Target '<SSH账号>@<主机>' -LlbotDir '/opt/llbot/9.2.1'
```

测试机的 Python 依赖需先安装 `jx3_bot/requirements.lock`。首次加载后，在 LLBot 插件设置中填写访问控制，再验证 `/jx3 帮助`、`/剑三 新闻` 和 `/jx3 状态`。
