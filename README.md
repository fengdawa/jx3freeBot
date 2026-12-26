# Jx3Bot / 剑三助手

剑三助手是一个面向 [LuckyLillia LLBot](https://github.com/LuckyLilliaDev/LuckyLilliaBot) 的剑网 3 查询插件。它提供游戏资讯、区服状态、日常周常、物品与图鉴、配方、成就和奇遇等查询，并支持在私聊或群聊中按账号和群组进行访问控制。

项目采用 TypeScript 插件加 Python worker 的结构。LLBot 负责消息接收、指令注册、权限过滤和回复，Python worker 负责查询分发、接口请求、结果渲染和区服偏好。两者通过 JSON Lines 在本机通信。插件不依赖 AstrBot，也不会自行启动 OneBot 服务。

## 功能概览

- 使用 `/jx3` 或 `/剑三` 作为指令入口
- 查询游戏版本、维护、新闻、技改、活动、科举、小药、鲜花、帮战和统战频道
- 查询日常周常、物品、宠物、任务、声望、副本掉落、配方和外观资料
- 查询区服别名、开服状态和当前负载
- 设置个人区服、群默认区服和全局默认区服，省略区服参数时自动复用偏好
- 查询成就、奇遇图鉴、成就目录、成就点数和奇遇关联成就
- 对群聊、私聊、机器人管理员和群管理员分别进行权限控制
- 为物品库分页、区服状态和常用资料提供缓存，网络超时或主来源不可用时对部分资讯切换到官网栏目
- 统一限制请求超时、结果条数和回复长度，避免单条消息过大

项目只调用代码中声明的 HTTPS 路由。当前查询主要来自 JX3API、剑网 3 魔盒资料接口和剑网 3 官网栏目，接口异常时会在回复中给出可读提示。

## 使用示例

在 LLBot 已启用插件并完成访问控制后，可以发送以下指令。

```text
/jx3 帮助
/剑三 新闻
/jx3 物品 五行石
/jx3 成就 三山四海
/jx3 设区服 华乾
/jx3 开服
/jx3 物品库 百脉根
/jx3 状态
```

`/jx3 状态` 只对机器人管理员开放。群聊默认要求先 @ 机器人，私聊默认只允许管理员账号。

## 指令一览

帮助中的内容会根据功能开关和当前账号权限动态生成。下表列出当前 worker 默认注册的查询类指令，参数写法以帮助回复为准。

### 资讯和官网

| 指令 | 用途 | 示例 |
| --- | --- | --- |
| `活动` | 查询地图活动 | `/jx3 活动 披风会` |
| `版本` | 查询当前版本信息 | `/jx3 版本` |
| `维护`、`官网维护` | 查询维护公告 | `/jx3 维护` |
| `新闻`、`官网新闻` | 查询最新新闻 | `/jx3 新闻` |
| `技改` | 查询最近技改 | `/jx3 技改` |
| `科举` | 查询科举题目 | `/jx3 科举 天策` |
| `小药` | 查询小药和食品 | `/jx3 小药 花间游` |
| `鲜花` | 查询区服鲜花 | `/jx3 鲜花 长安城` |
| `帮战` | 查询帮战记录 | `/jx3 帮战 长安城` |
| `统战` | 查询统战频道 | `/jx3 统战 长安城` |
| `循环` | 查询心法循环 | `/jx3 循环 shxj` |
| `官网活动` | 查询官网活动栏目 | `/jx3 官网活动` |

### 日历、物品和图鉴

| 指令 | 用途 | 示例 |
| --- | --- | --- |
| `日常`、`周常` | 查询日常或周常 | `/jx3 日常` |
| `物品` | 搜索物品 | `/jx3 物品 五行石` |
| `精确物品` | 精确搜索物品 | `/jx3 精确物品 百脉根` |
| `物品详情` | 查询物品详情 | `/jx3 物品详情 5_17030` |
| `物品库` | 查询物品库并支持下一页 | `/jx3 物品库 百脉根` |
| `宠物` | 搜索宠物 | `/jx3 宠物 阿里` |
| `任务` | 按页查询任务 | `/jx3 任务 1` |
| `声望` | 搜索声望 | `/jx3 声望 万花` |
| `地图列表` | 查询地图列表 | `/jx3 地图列表` |
| `外观` | 搜索外观 | `/jx3 外观 白发` |

### 副本、技艺和区服

| 指令 | 用途 | 示例 |
| --- | --- | --- |
| `掉落` | 查询副本掉落 | `/jx3 掉落 828` |
| `百战首领` | 查询百战首领 | `/jx3 百战首领 1` |
| `配方` | 搜索制作配方 | `/jx3 配方 大力丸` |
| `配方详情` | 查询配方详情 | `/jx3 配方详情 medicine 344` |
| `商店价` | 查询 NPC 商店价格 | `/jx3 商店价 旦火油` |
| `区服` | 解析区服别名 | `/jx3 区服 华乾` |
| `设区服`、`清除区服`、`我的区服` | 管理个人区服偏好 | `/jx3 设区服 华乾` |
| `设群服`、`清除群服` | 管理本群默认区服 | `/jx3 设群服 长安城` |
| `开服` | 查询开服状态 | `/jx3 开服 长安城` |
| `负载` | 查询区服负载 | `/jx3 负载 长安城` |

### 成就和奇遇

| 指令 | 用途 | 示例 |
| --- | --- | --- |
| `成就` | 搜索成就并显示关联奇遇 | `/jx3 成就 三山四海` |
| `奇遇图鉴` | 查询奇遇图鉴 | `/jx3 奇遇图鉴 1` |
| `成就目录` | 查询成就目录 | `/jx3 成就目录` |
| `成就点数` | 查询成就点数 | `/jx3 成就点数 4605` |
| `奇遇成就` | 查询奇遇关联成就 | `/jx3 奇遇成就 1` |

事件订阅相关代码保留在 Python 查询核心中，但当前 LLBot worker 不会注入事件服务，因此默认不会注册 `订阅`、`取消订阅`、`订阅列表` 和 `最近事件` 指令。

## 工作方式

```text
QQ / 其他聊天平台
        │
        ▼
LuckyLillia LLBot
        │  TypeScript 插件
        │  权限过滤、指令注册、生命周期管理
        ▼  JSON Lines
Python worker
        │  CommandDispatcher、查询服务、区服偏好、结果渲染
        ▼  HTTPS
JX3API / 剑网 3 魔盒资料 / 剑网 3 官网栏目
```

插件启动后按需创建一个 Python worker。worker 退出或请求失败时，插件会回收未完成请求并在聊天中返回固定错误提示。`dataDir` 目录用于保存区服偏好等运行状态。

## 目录结构

| 路径 | 说明 |
| --- | --- |
| `llbot_plugin_jx3/` | LLBot 原生插件的 TypeScript 源码、打包配置和 Python worker 入口 |
| `jx3_bot/` | Python 查询核心、命令分发器、数据提供器、渲染器和核心单元测试 |
| `tests/` | LLBot 连接、入口、迁移和查询回归测试 |
| `requirements/` | 运行依赖和测试依赖的输入文件 |
| `scripts/` | 构建、打包和测试机部署脚本 |
| `deploy/llbot/` | systemd 服务配置示例 |
| `docs/` | 部署说明、迁移计划和验收记录 |

仓库只提交源码和测试。`node_modules/`、TypeScript 编译结果、打包时生成的 `python/` 目录、`.tgz` 发布包、日志和运行数据都由 `.gitignore` 排除。

## 环境要求

- Python 3.12
- Node.js 22.15 或更高版本
- LuckyLillia LLBot 9.2.1 或更高版本
- Linux 测试机需要安装 `jx3_bot/requirements.lock` 中的 Python 运行依赖
- 从源码部署到远程测试机还需要 `ssh` 和 `scp`

## 本地开发

### 安装 Python 依赖

在仓库根目录执行。

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r jx3_bot/requirements.lock
```

Linux 环境可以使用 `python3` 和对应的虚拟环境激活命令。LLBot 运行账号必须能读取插件内的 Python 文件，并能在 `dataDir` 中创建状态文件。

### 运行测试

运行 Python 核心单元测试。

```powershell
$env:PYTHONPATH = (Get-Location).Path
python -m unittest discover -s jx3_bot/tests -p "test*.py" -v
```

安装测试依赖后运行完整回归。

```powershell
python -m pip install -r requirements/test.lock
python -m pytest -q tests
```

检查 TypeScript 类型。

```powershell
Set-Location .\llbot_plugin_jx3
npm ci
npm run check
```

### 构建插件包

在 `llbot_plugin_jx3` 目录执行。

```powershell
npm pack
```

`npm pack` 会先编译 TypeScript，再运行 `stage-python`，把 `jx3_bot/` 中的运行文件复制到发布包。生成的 `.tgz` 文件位于 `llbot_plugin_jx3/`，可以直接安装到 LLBot 的 Node 运行目录。

## 安装和部署

### 使用部署脚本

项目提供了面向 Linux 测试机的部署脚本。它会进行类型检查、打包、SHA-256 校验、远程备份、安装和重启。

从仓库根目录执行。

```powershell
.\scripts\deploy-llbot-plugin.ps1 `
  -Target '<SSH账号>@<主机>' `
  -LlbotDir '/opt/llbot/9.2.1'
```

远程目录必须是包含 `package.json` 的 LLBot Node 运行目录。脚本默认执行 `sudo systemctl restart llbot.service`。如果服务名不同，可以传入自己的重启命令，部署参数和回滚步骤见 [`docs/发布说明书.md`](docs/发布说明书.md)。

### 手动安装

先在本地生成插件包，然后在 LLBot 的 Node 运行目录安装。

```powershell
npm install --no-save --no-package-lock 'C:\path\to\jx3tool-llbot-plugin-jx3-0.3.0.tgz'
```

安装后在 LLBot WebUI 中启用“剑三助手”插件。首次启动前请先在插件设置中填写访问控制，并确认运行账号已经安装 Python 依赖。

## 配置说明

LLBot 插件的配置通过 WebUI 完成，字段名称如下。`jx3_bot/config.example.toml` 是独立版配置示例，不是 LLBot 插件的首选配置入口。

| 配置项 | 默认值 | 作用 |
| --- | --- | --- |
| `pythonPath` | `python3` | Python 3.12 可执行文件路径，Windows 通常填写 `python` |
| `dataDir` | `data/jx3` | 保存区服偏好等运行状态的目录 |
| `defaultServer` | 空 | 全局默认区服，留空时要求指令提供区服或已有个人、群偏好 |
| `queryTimeoutSeconds` | `8` | 单次资料请求超时，范围为 1 到 8 秒 |
| `maxItems` | `5` | 单次结果最多展示条数，范围为 1 到 5 |
| `adminIds` | `[]` | 机器人管理员 QQ 号，可使用管理指令和状态查询 |
| `allowedGroupIds` | `[]` | 允许使用插件的群号，空列表会拒绝全部群聊 |
| `allowedPrivateIds` | `[]` | 允许私聊的 QQ 号，留空时继承 `adminIds` |
| `privateEnabled` | `true` | 是否启用私聊 |
| `groupRequireAt` | `true` | 群聊是否要求 @ 机器人 |

建议先只填写一个测试群和一个测试账号。管理员账号、允许的群号和私聊账号都应使用纯数字 QQ 号。令牌、账号密码和本地运行数据不要提交到仓库。

## 权限和区服偏好

- 群聊必须同时满足 `allowedGroupIds` 和 @ 规则
- 私聊必须启用 `privateEnabled`，并且账号出现在 `allowedPrivateIds` 或继承的 `adminIds` 中
- `状态` 仅对机器人管理员开放
- `设群服` 和 `清除群服` 需要当前群管理员或机器人管理员权限
- 查询区服时优先使用个人区服，其次使用群默认区服，最后使用全局默认区服

## 常见问题

### 插件没有回复

先确认消息来自 `allowedGroupIds` 中的群，群聊是否按要求 @ 机器人，私聊账号是否在允许列表中。再查看 LLBot 日志中是否有插件加载错误。

### 提示 Python worker 不可用

检查 `pythonPath` 是否指向 Python 3.12，运行账号是否安装 `httpx`，并确认 `dataDir` 可写。插件包内会包含 worker 代码，但不会把本机虚拟环境或依赖一起打包。

### 查询要求补充区服

可以直接在指令后填写区服，也可以先发送 `/jx3 设区服 长安城`。群管理员可以用 `/jx3 设群服 长安城` 设置本群默认区服。

### 接口暂时不可用

公共资料接口可能受网络、维护或限流影响。重试前请查看回复中的来源和时间，维护、新闻等栏目在主来源超时时会尝试官网备用栏目。

## 开源协议

本项目采用 [MIT License](LICENSE)。发布前请根据实际维护者信息检查 `LICENSE` 中的版权人信息。
