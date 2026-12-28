# 开发、测试与打包

[文档目录](README.md) · [Mac 安装与恢复](mac-monitor.md) · [验收记录](acceptance-1.7.md)

下面的命令从仓库根目录执行。日常使用已安装的 App 无需 Python 环境。**双击构建目录里的 App 会使用正式工作目录**。测试时运行源码或把随包服务传给回归脚本。

## 准备环境

本轮构建使用 Apple Silicon、Python 3.12、PyInstaller 6.22.3 和 Swift 工具链。浏览器回归调用本机安装的 Google Chrome。安装依赖需要网络。

```bash
python3.12 -m venv .venv-personal
source .venv-personal/bin/activate
python -m pip install -r requirements.txt -r requirements-dev.txt pyinstaller==6.22.3 playwright==1.66.1
```

已有环境可以直接激活。检查 JavaScript 语法时需要 Node.js，构建菜单栏应用时需要能运行 `xcrun swiftc`。

## 隔离预览

在项目根目录执行下列命令。启动完成后，浏览器会通过一次性授权打开「今日」。服务在后台运行，可以关闭终端。需要控制安装版时请用[菜单栏启停命令](mac-monitor.md#启动和停止)。

```bash
./manage.sh doctor
./manage.sh start --open
```

**默认联网采集公开行情**，首选端口为 8170，工作库为 `tmp/dev-preview/monitor.db`，重启会保留预览记录。要离线查看页面，首次启动用 `./manage.sh start --offline --open`。新建的离线库没有持仓、分时或日线。源码预览关闭系统通知，无法验证菜单栏通知和夜间防睡眠。

| 操作 | 命令 |
| --- | --- |
| 查看解释器、预览库和日志路径 | `./manage.sh config`。用 `./manage.sh doctor` 额外检查依赖与目录 |
| 查看进程、实际端口、服务和行情状态 | `./manage.sh status` 或 `./manage.sh daemon-check` |
| 再次授权打开页面 | `./manage.sh open` 默认打开今日，也可指定 `monitor`、`ledger`、`funds` 或 `review`，例如 `./manage.sh open monitor` |
| 重新加载代码 | `./manage.sh restart --open` 沿用当前实例的模式和首选端口 |
| 切换模式或端口 | `./manage.sh restart --offline` 关闭采集，`./manage.sh restart --live --port 8171` 恢复联网并优先使用 8171 |
| 看最近 50 行日志 | `./manage.sh logs 50 --no-follow`，去掉 `--no-follow` 可持续查看，按 Ctrl+C 退出日志 |
| 结束预览 | `./manage.sh stop`，保留账本和日志。重复执行不会影响安装版 |

**端口与进程。** 首选端口被占用时会自动另选。请用 `open` 获取新会话，直接输入端口无法授权。重复启动会复用同一实例，变更配置请用 `restart`。状态查询返回 0 表示应用、数据库和运行状态就绪，返回 3 表示未运行。行情过期或为空会另行列出。遇到锁冲突、进程身份不符或退出超时，脚本会报告原因，保留原进程，不强制结束。旧脚本和手动启动的服务应从各自的原入口退出。

**目录与配置。** 脚本优先使用 `PYTHON_BIN`，随后查找 `.venv-personal`、`.venv312`、`.venv` 和 `python3`。预览跳过项目 `.env` 和旧库导入。可在独立终端设置 `GOLDPRICE_HOME` 和 `DATABASE_PATH` 切换到另一套预览数据，后续命令须沿用相同设置。请用独立的 `.db` 文件，脚本会拒绝默认正式目录和旧行情库。启动可通过 `PORT` 和 `GOLDPRICE_OFFLINE=1` 指定默认端口和离线模式。启动和停止默认分别等待 25 秒、15 秒，可设置 `HEALTHCHECK_TIMEOUT_SECONDS` 与 `STOP_TIMEOUT_SECONDS` 调整。

### 维护预览库

- 需要补入上金所日线时，执行 `./manage.sh sync-history 2026-09-01 2026-09-30`，按需替换日期。该命令主动联网，运行中的离线预览会拒绝补录。加 `--refresh` 可重新核对已同步区间。补录后刷新网页查看结果。
- 停止预览后可执行 `./manage.sh init-db` 初始化或升级预览库。按创建时间清理回填数据前，先用 `./manage.sh cleanup-backfill --created-after 2026-09-01T00:00:00 --created-before 2026-09-01T23:59:59 --dry-run` 核对范围。去掉 `--dry-run` 会删除匹配的记录。
- `./manage.sh help` 列出所有入口。启动、停止等操作由 [manage.sh](../manage.sh) 分派给[预览管理脚本](../scripts/manage.py)或[安装版管理脚本](../scripts/mac_app.js)。

## 离线测试

在已激活的项目环境运行。下面的自动化检查使用各自的临时数据，浏览器回归会启动本地服务和无头 Chrome。

| 检查 | 命令 | 重点 |
| --- | --- | --- |
| 自动化测试 | `./manage.sh test -q` | 本机访问、采集、规则、账本、预算、复盘、页面导航等 |
| 预览启停 | `python scripts/check_lifecycle.py` | 端口冲突、重复启停、异常记录、离线限制、保留手工启动的服务 |
| 页面和接口冒烟 | `./manage.sh smoke` | 用合成报价检查本地页面和 API。仅显式加 `--live` 才联网采集 |
| 浏览器交互 | `python scripts/check_dashboard.py` | 导航、走势图、窄屏、交易导入、提醒、试算、回补和复盘 |
| 迁移与接口计时 | `python scripts/check_personal.py` | 合成工作库 v5 升 v9、重复初始化、恢复和今日页接口耗时 |

以下命令检查 JavaScript、应用清单及菜单栏监控策略。

```bash
(set -e; for file in static/js/*.js; do node --check "$file"; done)
plutil -lint macos/AurumDesk/Info.plist
mkdir -p tmp
xcrun swiftc -module-cache-path "$PWD/tmp/swift-cache" -parse-as-library macos/AurumDesk/MonitoringPolicy.swift macos/Tests/MonitoringPolicyTests.swift -o tmp/check-mac
tmp/check-mac
git diff --check
```

## 构建 Mac 应用

```bash
./manage.sh build
codesign --verify --deep --strict tmp/mac/AurumDesk.app
python scripts/check_personal.py --packaged
python scripts/check_dashboard.py tmp/mac/AurumDesk.app/Contents/Resources/service/AurumDeskService
```

[构建脚本](../scripts/build_mac.sh)先通过 [PyInstaller](../scripts/build_backend.sh)打包服务和整个 `static/`，再编译 Swift 菜单栏并临时签名。改了 Python 或网页资源后要完整构建。`--reuse-backend` 会沿用旧服务和旧网页。脚本不自动安装应用，也不自动生成发布 ZIP。

`check_personal.py --packaged` 用随包服务执行迁移，接口计时仍由源码完成。浏览器检查将截图和服务日志写入 `tmp/browser-check/`，再次运行会更新这些文件。正式发布前按[验收记录](acceptance-1.7.md)区分临时库、公开行情与真实设备测试。

## 源码入口

| 任务 | 入口和调用关系 |
| --- | --- |
| 菜单与通知 | [AurumDesk.swift](../macos/AurumDesk/AurumDesk.swift) 启动服务、处理授权与系统通知。[MonitoringPolicy.swift](../macos/AurumDesk/MonitoringPolicy.swift) 决定防睡眠和点击通知后的页面 |
| 启动与访问 | [run.py](../run.py) → [单实例与端口](../app/instance.py) → [页面和路由](../app/main.py)。[本机授权](../app/access.py) 处理票据、会话和目标页面 |
| 数据目录与迁移 | [config.py](../config.py) 解析目录与开关，[local_store.py](../app/local_store.py) 创建基础库和快照，[schema.py](../app/ledger/schema.py) 按顺序校验并迁移 |
| 采集与提醒 | [定时任务](../app/scheduler.py) · [市场数据](../app/collectors/markets.py) · [上金所日线](../app/official.py) · [事件与通知](../app/monitoring/events.py) · [提醒模拟](../app/monitoring/replay.py) |
| 今日 | [页面](../static/today.html) · [展示逻辑](../static/js/today.js) · [收盘走势](../static/js/trend.js) · [今日接口](../app/api/today.py) · [预算](../app/api/budgets.py) · [决策](../app/api/decisions.py) |
| 行情监控 | [页面](../static/monitor.html) · [交互与图表](../static/js/monitor.js) · [行情接口](../app/api/markets.py) |
| 个人账本 | [页面](../static/ledger.html) · [资产与交易](../app/api/ledger.py) · [计划](../app/api/plans.py) · [基金](../app/api/funds.py) · [预算计算](../app/ledger/budgets.py) |
| 周报与复盘 | [页面](../static/review.html) · [复盘接口](../app/api/review.py) · [决策对照](../app/analyzers/decision_review.py) |

应用版本与构建号以 [Info.plist](../macos/AurumDesk/Info.plist) 为准。FastAPI 的版本字段、接口路径中的 `v2`、SQLite 的迁移版本各有用途。新增迁移应追加到既有顺序之后，已发布迁移的 SQL 和摘要需要保持一致。

## 本机运维命令

以下命令在默认配置下访问真实工作目录。先确认目标库，尤其注意终端中的 `GOLDPRICE_HOME` 和 `DATABASE_PATH`。不要向他人提供实例文件或含个人记录的日志。

| 命令 | 影响 |
| --- | --- |
| `python scripts/check_local.py` | 查询当前实例、端口、最近采集、行情状态、菜单栏状态和测试回执 |
| `python scripts/check_local.py --open` | 通过一次性授权打开本机行情看板 |
| `python scripts/check_local.py --test` | 请求发送一次真实的本机测试通知，之后再次查状态 |
| `python scripts/recovery_report.py` | 只读核对设备事件、恢复采样和旧价触发 |
| `python scripts/night_report.py 2026-12-28` | 按静默开始日读取跨夜记录，日期为示例。判读见[跨夜实测](mac-monitor.md#第二轮跨夜实测) |
| `python scripts/prepare_local.py` | 首次创建工作库，已有工作库时拒绝覆盖。可用 `--history 路径` 导入已核验的日线库 |
| `python scripts/sync_history.py 2024-01-01 2024-01-31` | 初始化或升级目标工作库后，联网补录指定区间。加 `--refresh` 可复查已完成区间，保留修订 |

原生应用启动子服务时会移除命令行预览的工作目录和离线变量，使用正式目录。源码服务按 [config.py](../config.py) 的规则取值，进程中显式指定的 `DATABASE_PATH` 优先。日常 Mac 版关闭 Redis、PostgreSQL 日志和外部告警渠道，无需启动容器。
