# 训练数据同步和 AI 查询

Windows 计划任务 `PersonalTrainingData-DailySync` 每天北京时间 22:30 更新 [本地数据库](../outputs/health-data/health.sqlite)、[运动清单](../outputs/health-data/workouts.csv) 和[每日汇总](../outputs/health-data/daily.csv)。它使用当前 Windows 用户的登录会话，可以在锁屏时工作。电脑关机或休眠错过计划时，任务配置为在机器恢复且用户已登录后补跑。失败时 Windows 每隔 20 分钟重试一次，最多两次。

华为从每类数据上次成功的版本游标继续，按日期读取的接口重查最近七天、漏跑期间以及历史记录发生变化的日期。Intervals.icu 每次核对运动和健康目录，只更新有变动的记录，对新增或重新分析的运动读取 FIT 与逐点数据。近期运动的分段额外复查，便于发现手工修改。每个来源单独记录成功时间，数据库事务保证中断后能从已提交的位置继续。

## 在其他 AI 客户端接入

把 [mcp-client.json](mcp-client.json) 里的 `training-data` 服务项合并到支持本地 stdio 的客户端配置。文件里的 Node 和服务路径已按这台 Windows 电脑填写。客户端启动服务后，可以让它“按周汇总我最近八周的跑量，再看每周的睡眠和 HRV”。

MCP 用只读连接打开 SQLite。客户端会收到它所调用工具的查询结果，华为登录会话和 Intervals.icu 密钥由同步程序管理。服务的启动和查询都通过本机标准输入输出进行。[MCP stdio 规范](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports)

| 用途 | 工具 |
| --- | --- |
| 查看两边的数据更新到了何时 | `sync_status` |
| 查运动（含自动识别间歇/节奏/冲刺结构，可按 `workout_type` 筛选）、按周或按月汇总（含逐秒快/中/慢里程） | `list_workouts`、`training_summary` |
| 查单次运动、逐段间歇快跑明细（`structure.bouts`）、分段、心率等逐点信号 | `get_workout`、`workout_stream` |
| 查每日跑量、睡眠、静息心率与 HRV | `daily_health` |
| 计算当日 0–100 身体准备度、长期/短期负荷（CTL/ATL/TSB/ACWR）与当日课型建议 | `training_readiness` |
| 查看 12 周冬训课次池、手表实跑自动核销进度、漏练/身体状态实时重排与今日调度 | `training_plan`、`update_training_plan` |
| 查其他健康指标、报告及分页原始明细 | `list_health_series`、`health_records`、`native_record_text` |

## 查看运行结果

在项目目录的 PowerShell 运行以下命令。第一条显示最近一次运行和两个来源各自的成功时间，第二条立即同步，第三条查看 Windows 下次计划时间和上次退出码。

```powershell
.\health-tools\sync.ps1 --status
.\health-tools\sync.ps1
Get-ScheduledTaskInfo -TaskName PersonalTrainingData-DailySync
```

## 回写缺失指标到 Intervals.icu Wellness

华为官方同步到 Intervals.icu 时不会推送夜间 HRV（`hrv`）、睡眠心率（`avgSleepingHR`）、血氧（`spO2`）和睡眠呼吸率（`respiration`）。可使用 `intervals_push.py` 按增量只补齐 Intervals.icu 当天为 `null` 的字段（不覆盖已有数据）：

```powershell
# 预览将补齐的天数与字段（默认 dry-run，不发写请求）
python .\health-tools\intervals_push.py

# 确认无误后执行批量写入（需要 Intervals.icu API Key 具备 WELLNESS:WRITE 权限）
python .\health-tools\intervals_push.py --apply
```

同步依赖当前用户已有的 Windows Python、WSL 发行版 `Ubuntu-24.04` 和华为导出项目。Intervals.icu 密钥使用 Windows 当前用户 DPAPI 加密保存。更换密钥时，用同步脚本所用的 Windows Python 运行 `credential.py`，按隐藏输入提示录入。华为需要重新登录时，通过原导出项目更新本人的会话，可用 `HEALTH_HUAWEI_SESSION` 指定 WSL 中的新会话路径。

历史导出的逐接口覆盖仍可在 [coverage.txt](../outputs/health-data/coverage.txt) 中查看。此后的同步状态以 `sync_status` 或 `sync.ps1 --status` 为准。
