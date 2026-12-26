# 剑三助手查询核心

`jx3_bot/` 是 LLBot 插件内 Python worker 使用的查询核心。LLBot 原生插件位于 `../llbot_plugin_jx3/`，负责消息接收、指令注册、权限和生命周期。worker 通过 JSON Lines 调用本目录中的 `CommandDispatcher`、资料查询和区服偏好。

## 本地回归

从仓库根目录执行：

```powershell
$env:PYTHONPATH = (Get-Location).Path
python -m unittest discover -s jx3_bot/tests -p "test*.py" -v
```

测试使用固定样本和模拟请求，不会连接 QQ 或 OneBot。真实测试请使用 `scripts/deploy-llbot-plugin.ps1` 部署到隔离 LLBot 账号。

## 运行依赖

Python 3.12 和 `requirements.lock` 中的依赖。插件包的 `prepack` 脚本会复制查询核心的运行文件到 npm 包内，不会把本地数据库、日志或测试用例带入发布包。
