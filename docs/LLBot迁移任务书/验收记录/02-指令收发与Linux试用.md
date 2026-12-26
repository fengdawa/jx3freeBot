# 任务 02　指令收发与 Linux 试用验收记录

[任务书](../02-指令收发与Linux试用.md) · [迁移计划](../../LLBot独立版迁移计划书.md) · [122 个旧用例对照](02-旧用例迁移对照.md)

**2026-12-26　离线回归通过，里程碑 A 待实机验证。** 本次测试使用 Windows、Python 3.12.10、独立版 0.2.0 开发源码、httpx 0.28.1、websockets 16.0 和 pytest 9.2.0。测试只使用内存传输、临时 SQLite 和本机回环模拟服务。未连接正式 LLBot、QQ 或游戏接口，未重新打包或部署。

## 测试结果

| 范围 | 结果 | 证据 |
|---|---|---|
| 独立版联合回归 | 196 个主用例、279 个子测试全部通过 | `tests` 与 `jx3_bot/tests`，包含下列独立版子集 |
| 任务 02 专项单元测试 | 15 个主用例、59 个子测试通过 | [消息、权限及回执](../../jx3_bot/tests/test_task2.py) · [日志](../../jx3_bot/tests/test_task2_diagnostics.py) |
| 隔离查询回归 | 72 个主用例、215 个子测试通过，外部网络尝试 0 次 | [隔离运行器](../../tests/queries/run_isolated.py)只复制独立包与查询样本，排除 AstrBot 和旧插件 |
| 仅运行依赖 | unittest 30 个用例通过 | 使用独立版运行锁，执行包内测试 |
| 旧插件 v1.0.1 | 116 个主用例通过、6 个已知失败，148 个子测试通过 | 与[历史基线](../../astrbot_plugin_jx3/测试任务书/独立测试汇总.md)一致。T02-02 和 T03-01 至 T03-05 在独立版对应测试中已通过 |

## 修复与边界

| 修复前复现 | 修复后行为 |
|---|---|
| 一天前的消息仍被识别为新闻指令 | [适配器](../../jx3_bot/adapter.py)先检查 OneBot 整数秒时间戳及消息号，再登记去重键。沿用 120 秒窗口，时间差绝对值达到 120 秒、时间缺失或类型异常时丢弃。LLBot 与 Python 主机需校时 |
| `/ jx3 新闻`、斜杠后带制表符或换行仍触发 | [解析器](../../jx3_bot/commands.py)按完整首词识别根命令。允许前导空白，保留多段文本中参数的内部空格 |
| 布尔值、空白字符串等无效消息号被记为调用成功 | [OneBot](../../jx3_bot/onebot.py)统一校验有符号整数消息号及其十进制字符串。[发送器](../../jx3_bot/sender.py)要求 `status=ok`、整数 `retcode=0` 及有效消息号。有效回执仅确认调用成功，实际送达仍未知 |

去重按实例、机器人账号、会话、发送者与消息号隔离。测试覆盖首次登记、重复、过期、容量淘汰和无效帧不占键。仅群事件内的 `owner` 和 `admin` 授予当前群管理权限，私聊和群角色缺失均不授予。回复限制验证 6 项取前 5 项，以及 499、500、501 字边界。

## Q01–Q05 分项证据

| 编号 | 离线预期与实测结果 | 实机或发布待验 |
|---|---|---|
| Q01 | [回环测试](../../tests/connection/integration/test_cutover.py)中，私聊两个入口各回一次帮助，游戏请求为 0。[独立入口](../../tests/connection/integration/test_entry.py)可在临时目录启动 | Linux 低权限账号启动、停止和重复启动，真实私聊 |
| Q02 | 群聊 @ 本机查新闻只发一个文本段。普通聊天、@ 他人、自身消息、重复帧、历史消息和错误前缀均无额外业务请求或回复 | 获准测试群在线查新闻，核对摘要和实际送达 |
| Q03 | [内存测试](../../tests/connection/unit/test_onebot.py)验证并发上限为 2 时慢查询不阻塞回执。[回环测试](../../tests/connection/integration/test_loopback.py)覆盖错误凭据、账号不符、乱序回执和发送后断线。重连重新核号，旧回复未重发，新新闻查询成功 | 实际重启 LLBot 后复验，确认 Python 服务无需重启 |
| Q04 | 群主、群管理员及普通成员均不能查看管理员状态。日志通过字段过滤、排查码一致性、并发隔离、写入失败及轮转测试。默认每份 5 MiB，保留 3 份备份 | 核查真实 LLBot 控制台、日志文件与采集端脱敏 |
| Q05 | [查询回归](../../tests/queries/test_independent_bot.py)验证新闻和维护网络异常或超时各回退一次。业务拒绝、429、本地异常和格式错误均无备用请求，失败只附一个 12 位排查码 | 用本次修复后的试用包复核清单、校验值及敏感数据排除情况 |

慢查询期间处理回执、断线恢复查询、并发查询日志隔离三项另连续复跑 3 轮，每轮全部通过。

**脱敏样例**　单独复跑 Q05 时，新闻主源网络故障、官网 503，错误提示发送调用成功，排查码 `f7bac116f15c`。维护主源超时、官网 503，错误提示发送回执超时，结果未知且未重发，排查码 `d35cc6f43c25`。排查码每次运行重新生成。

## 复跑

在 `` 目录执行。以下命令使用本机 uv 离线缓存。

```powershell
uv run --offline --isolated --no-project --with-requirements requirements/test.lock --python 3.12 python -B -X utf8 -W error -m pytest -p no:cacheprovider -q --tb=short tests jx3_bot/tests
uv run --offline --isolated --no-project --with-requirements requirements/test.lock --python 3.12 python -B -X utf8 -W error -m pytest -p no:cacheprovider -q --tb=short jx3_bot/tests/test_task2.py jx3_bot/tests/test_task2_diagnostics.py
uv run --offline --isolated --no-project --with-requirements requirements/test.lock --python 3.12 python -B -X utf8 -W error tests/queries/run_isolated.py
uv run --offline --isolated --no-project --with-requirements jx3_bot/requirements.lock --python 3.12 python -B -X utf8 -W error -m unittest discover -s jx3_bot/tests -p 'test*.py' -q
```

旧插件使用上级目录的同一测试依赖锁。下列命令因 6 个已知失败返回非零退出码，核对时需检查具体失败名称。

```powershell
Set-Location -LiteralPath 'astrbot_plugin_jx3'
uv run --offline --isolated --no-project --with-requirements ../requirements/test.lock --python 3.12 python -B -X utf8 -W error -m pytest -p no:cacheprovider -q --tb=short tests 测试任务书/t01_acceptance.py 测试任务书/t02_acceptance.py 测试任务书/t03_acceptance.py
```

