# 1.6.0 个人版验收记录

2026-12-27，Mac arm64，macOS 27.3，Python 3.12.5。基线为 `e530594`，开发分支为 `aurumdesk-personal`，构建号 8，工作库 v9。构建、测试、迁移和恢复均使用独立目录和合成数据。没有启动安装版、覆盖现有应用、修改登录项或迁移个人工作库。

## 五阶段核对

| 功能 | 复测要点 | 证据入口 |
| --- | --- | --- |
| 1 行情与通知 | 120 秒可比，121 和 200 秒不可比。合并后过滤部分事件、触发时与当前批次、拒绝权限、迟到和丢失回执、唤醒后旧汇率、票据和目标跳转均有隔离用例 | [通知回放](../tests/test_notifications.py)、[恢复](../tests/test_mac_recovery.py)、[Swift 策略](../macos/Tests/MonitoringPolicyTests.swift) |
| 2 今日与资产 | 10 克按 600 元为基准，新增 2 克实付 1,222 元，现价 620 元，估算盈亏 +218 元。另有一项缺估值时覆盖为 1/2。清仓、同日往返、暂停估值、未知成本另测 | [今日测试](../tests/test_today.py)、[历史估值](../tests/test_review.py) |
| 3 预算与回补 | 申购预留 500 元，关联 498 元实付后只扣 498 元。回款 3,000 元确认 1,200 元，再更正为实收 900 元，仅冲回 300 元。覆盖双窗口重复提交、跨期更正、导入匹配、期前卖出冲回、ETF 整份、最低佣金和费用跳档 | [预算测试](../tests/test_budgets.py)、[基金测试](../tests/test_funds.py) |
| 4 决策辅助 | 2 克按 697 元加 5 元手续费合计 1,399 元，最高可接受单价 695 元时没有执行数量。独立检查渠道可售、整件约束、条件冲突、缺费、暂停、失效、暂缓与重新越线 | [个人决策测试](../tests/test_personal_decision.py) |
| 5 复盘 | 判断后第一笔同渠道报价、迟到数据排除、部分成交、更正重新关联、撤销、样本外窗口。每项结果取自当时可用的证据，缺失的案例单列 | [复盘测试](../tests/test_review.py)、[信号测试](../tests/test_decision_engine.py) |

## 数据恢复与性能

- [迁移测试](../tests/test_ledger.py)逐一创建 v1 到 v8，再升至 v9。检查重复启动、未知摘要、备份磁盘错误及中断回滚。独立脚本对 v5 合成库调用两次 `run.py --init-db`，再从迁移前快照恢复 v5。核对 1 条买入、2 克、成本和批次实付各 1,222 元、手续费 2 元、待确认申请 500 元。早期数据库没有虚构预算周期。
- [今日接口测试](../scripts/check_personal.py)另加入合成流水至 3,000 条，包含预算和待确认申购。FastAPI TestClient 预热 5 次再测 100 次，逐次核对返回数量及总余额。首轮 P50 52.25 毫秒，P95 68.09 毫秒，最长 77.55 毫秒。目标为 P95 不超过 500 毫秒。计时包含接口处理和序列化，不含浏览器绘制。
- [离线服务对照](../scripts/compare_services.py)复用 [macOS 进程采样](../scripts/measure_runtime.py)。同一台 Mac 同时运行基线与本轮开发中版本，各用空临时库，同一解释器，禁止采集和通知，页面未打开。每行依次为旧版与新版的数据。此项仅反映 Python 后台空闲成本，不含 Swift、实时行情或页面负载。

| 90 秒窗口 | 单核 CPU % | 平均内存占用 MiB | 磁盘写入 KiB | 中断唤醒次数 |
| --- | --- | --- | --- | --- |
| 1 | 0.1556 → 0.1791 | 95.175 → 95.672 | 0 → 0 | 1798 → 1795 |
| 2 | 0.1517 → 0.1684 | 95.403 → 96.260 | 0 → 0 | 1792 → 1794 |
| 3 | 0.1577 → 0.1620 | 95.461 → 96.367 | 0 → 0 | 1799 → 1798 |

三组均观察到新版平均内存略高，差距小于 1 MiB。没有观察到文件描述符或线程数增长。中断唤醒是进程统计，不能解释为 Mac 被唤醒的次数。

## 本机构建检查

- 交付代码为 `91b8a0b`。全量回归 476 项通过，0 项失败，17 条警告。警告包括框架与依赖弃用，以及已有训练测试的优化器选项提示。Ruff、改动的 JavaScript 文件语法、Swift 策略程序、Info.plist 与差异检查均通过。
- 隔离冒烟覆盖 16 个页面与接口。使用随包服务在临时库中通过 1320 和 390 像素浏览器检查，覆盖隐藏金额、键盘退出、规则编辑、通知详情、导入、基金申购、预算预览、减仓条件、多批比较、保存与暂缓、复盘，以及实收 700 元后只回补 200 元。样例截图位于构建机的 `tmp/browser-check/`，成交和渠道均为合成数据。
- 使用打包的服务执行两次升级，逐版对比 v9 数据库摘要并恢复 v5 快照。随后用源码 TestClient 重测 3,000 条流水的今日接口，100 次请求的 P50 为 62.12 毫秒，P95 为 104.54 毫秒，最长 173.24 毫秒。此数不含安装版启动时间。
- 完整构建后通过严格深度签名校验，ZIP 完整性与解压后签名复验均通过。使用本机临时签名，未做 Apple 公证。构建机在 `tmp/personal-release/previous/` 另存了此前 1.5.2 的构建包并通过签名检查，没有将其当作正式安装版的备份。
- 本机归档为 `tmp/personal-release/AurumDesk-1.6.0-arm64-91b8a0b.zip`，SHA-256 为 `7a4cec4a1c204d23185f4a2b3400e21eb2f41d7fd9988cc2141bea1d857684bd`。对应测试、构建与迁移日志分别在 `tmp/verified-full.log`、`tmp/buildReviewed.log` 和 `tmp/migrationReviewed.log`。应用包与本机测试产物不入 Git。

## 可复测步骤

先按[开发与复测](mac-monitor.md#开发与复测)准备虚拟环境，执行完整构建与签名验证。浏览器检查必须把服务可执行文件传入脚本，双击构建包会读取正常工作目录。以下命令在项目根目录运行。

```sh
python -m pytest -q
python scripts/check_personal.py
PYTHON_BIN="$VIRTUAL_ENV/bin/python" bash scripts/smoke_test.sh
PYTHON_BIN="$VIRTUAL_ENV/bin/python" bash scripts/build_mac.sh
codesign --verify --deep --strict tmp/mac/AurumDesk.app
python scripts/check_personal.py --packaged
python scripts/check_dashboard.py tmp/mac/AurumDesk.app/Contents/Resources/service/AurumDeskService
base="$(mktemp -d)"
git archive e530594 app static run.py config.py | tar -xf - -C "$base"
python scripts/compare_services.py "$base"
```

## 实机边界

公开源冒烟使用单独临时库，执行 `scripts/smoke_test.sh --live`。Au99.99、XAU/USD、USD/CNY 和 GC 均取得带时间的休市结果，XAU/CNY 不可用。此次为周日，未验证开市行情延迟、真实越线或静默摘要。

本版没有对正在使用的 Mac 强制注销、断网、熄屏、睡眠或改变供电。真实登录与重复启动、唤醒首价、实际横幅及历史通知点击、接电夜间防睡眠与拔电释放、开市跨夜连续采样、安装版菜单和服务联合资源占用均待实机复验。旧版本实机记录单独保留。需按[监控验收与恢复说明](mac-monitor.md)分别核对采集、触发、提交与可见结果。没有样本时不能据此认定长期监控有效。回放仅检验规则和记账逻辑，未验证投资收益。
