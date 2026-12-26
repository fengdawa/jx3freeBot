# 任务 01　独立服务与 LLBot 连接验收记录

[任务书](../01-独立服务与LLBot连接.md) · [迁移计划](../../LLBot独立版迁移计划书.md) · 2026-12-26 · Windows / Python 3.12.10

**结论**　独立单元测试及本机模拟验收通过。按本次约定，实机联调留到获准的 LLBot 环境就绪后执行。本次未连接真实 QQ、发送群消息或切换线上服务。

## 实测结果

| 范围 | 结果 | 核对内容 |
|---|---|---|
| [独立单元测试](../../tests/connection/unit/) | 64 通过，0 失败 | 配置、令牌来源、路径、访问名单、身份和消息段过滤、登录前丢弃、乱序与重复回执、动作取消、队列溢出、退避上限、停机清理 |
| [回环联调](../../tests/connection/integration/) | 9 通过，0 失败 | 临时令牌握手、错误令牌拒绝、账号不符停机、数组消息、并发动作、断线重连与重新核号、发送超时不重发、正常停止和命令行启动 |
| 独立版联合回归 | 161 通过，0 失败，另有 189 个子测试通过 | 本次运行覆盖 `tests` 和 `jx3_bot/tests`，包含前两行，不重复累计 |
| 旧插件 v1.0.1 复核 | 116 通过，6 个已知失败，另有 148 个子测试通过 | 失败项与[历史记录](../../astrbot_plugin_jx3/测试任务书/独立测试汇总.md)一致，为 T02-02、T03-01 至 T03-05 |

单元测试用内存队列代替 WebSocket，测试期间禁止 DNS、网络连接与监听。联调使用[模拟 OneBot 服务](../../tests/connection/integration/mock_onebot.py)，只监听 `127.0.0.1` 随机端口。模拟端与客户端均使用临时生成的令牌。

- **隔离启动**　仅安装 [9 个运行依赖](../../jx3_bot/requirements.lock)时，在临时目录核对 `astrbot`、`astrbot_plugin_jx3`、`pytest` 均不可导入，独立入口可加载。核对 httpx 0.28.1、websockets 16.0、SQLite 3.49.1 和上海时区可用。
- **进程验证**　[入口测试](../../tests/connection/integration/test_entry.py)只复制独立包到临时目录，使用子进程执行 `python -m jx3_bot`。`--check` 校验时连接数为 0。正常运行后完成登录，模拟服务撤销授权时进程停止并返回 3。另测正常停止、重复停止及后台任务清理。
- **Q03**　单连接并发发出 3 个动作，逆序回执仍逐一匹配。模拟发出后断线，旧等待项清零，重连先核对账号，迟到回执无法完成新动作。重连账号变化时停止接单。连续失败按 1、2、4、8、16、32 秒递增并加随机延迟，最长 60 秒。
- **脱敏**　检查模拟联调日志、子进程输出和临时日志，未检出测试令牌、鉴权头、测试账号与群号、正文或关闭原因。真实 LLBot 控制台、文件和集中采集端待查。

## 旧版回退基线

[发布包](../../dist/astrbot_plugin_jx3-v1.0.1.tar.gz)与[校验文件](../../dist/astrbot_plugin_jx3-v1.0.1.tar.gz.sha256)一致，SHA-256 为 `92686d0ad47ab15659b3d4e808f8d16c1ce19aa21e05f4f9044fedfe3453cc42`。包内路径与[清单](../../dist/astrbot_plugin_jx3-v1.0.1.manifest.txt)一致，25 个文件逐一与复核时的旧插件目录比对相同。保留[配置表](../../astrbot_plugin_jx3/_conf_schema.json)。工作区未找到已部署实例的运行配置，未对线上配置进行备份。

## 复跑与交接

从 `` 目录执行。测试锁包含运行依赖，使用 [pytest 9.2.0](../../requirements/test.lock)。本次使用本机 uv 缓存，首次安装时可去掉 `--offline`。

```powershell
uv run --offline --isolated --no-project --with-requirements requirements/test.lock --python 3.12 python -B -X utf8 -W error -m pytest -p no:cacheprovider -q --tb=short tests/connection/unit
uv run --offline --isolated --no-project --with-requirements requirements/test.lock --python 3.12 python -B -X utf8 -W error -m pytest -p no:cacheprovider -q --tb=short tests/connection/integration
uv run --offline --isolated --no-project --with-requirements requirements/test.lock --python 3.12 python -B -X utf8 -W error -m pytest -p no:cacheprovider -q --tb=short tests jx3_bot/tests
```

[配置样例](../../jx3_bot/config.example.toml)复制为 `config.toml`，填写获准的账号与白名单。令牌从 `JX3_ONEBOT_TOKEN` 读取。空群名单拒绝所有群消息，未指定私聊名单时仅允许管理员私聊。可用 `JX3_DATA_DIR` 指定数据目录。

```powershell
uv run --isolated --no-project --with-requirements jx3_bot/requirements.lock --python 3.12 python -m jx3_bot --config config.toml --check
uv run --isolated --no-project --with-requirements jx3_bot/requirements.lock --python 3.12 python -m jx3_bot --config config.toml
```

[连接接口](../../jx3_bot/onebot.py)使用 `OneBotClient(config)`。调用 `await client.start()` 后通过 `client.ready` 确认已核对账号。以 `async for event in client.events()` 消费事件，`await client.call_action(action, params)` 返回完整回执。队列满时丢弃新事件并计数，回执继续处理。`ActionTimeout` 和 `ConnectionUnavailable` 均不能作为自动重发的依据。退出时调用 `await client.stop()`。

## 留给实机联调

- [ ] 核实 NTQQ 测试账号、测试群、LLBot 及 OneBot 11 插件实际版本。若有旧部署，先另行备份真实配置。
- [ ] 验证正向 WebSocket 根路径、数组消息、关闭自身及离线消息上报，在真实 LLBot 检查临时令牌拒绝与两端日志脱敏，随后轮换令牌。
- [ ] 由[任务 02](../02-指令收发与Linux试用.md)复验 Linux 环境、私聊、群消息、重启 LLBot 后恢复及 Q01–Q05。真实 QQ 送达需单独记录。

