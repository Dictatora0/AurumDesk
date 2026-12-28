# 开发、测试与打包

[文档目录](README.md) · [命令手册](commands.md) · [Mac 安装与恢复](mac-monitor.md) · [验收记录](acceptance-1.8.md)

下面的命令从仓库根目录执行。日常使用已安装的 App 无需 Python 环境。**双击构建目录里的 App 会使用正式工作目录**。测试时运行源码或把随包服务传给回归脚本。

## 准备环境

本轮构建使用 Apple Silicon、Python 3.12、PyInstaller 6.22.3 和 Swift 工具链。浏览器回归调用本机安装的 Google Chrome。安装依赖需要网络。

```bash
python3.12 -m venv .venv-personal
source .venv-personal/bin/activate
python -m pip install -r requirements.txt -r requirements-dev.txt pyinstaller==6.22.3 playwright==1.66.1
```

`requirements.txt` 覆盖本机运行。只在需要旧版 Redis、PostgreSQL 或外部通知适配器的独立环境中追加 `requirements-optional.txt`。Mac 版本默认关闭这些服务，打包时排除对应模块。正式网页无需 Node，也无需下载运行时资源。参见[复盘组件对照试验](market-review-pilot.md)。

已有环境可以直接激活。检查 JavaScript 语法时需要 Node.js，构建菜单栏应用时需要能运行 `xcrun swiftc`。

## 隔离预览

第一次用终端先看[常用命令速查](commands.md#常用命令速查)。准备好环境后，在项目根目录执行 `./manage.sh doctor` 和 `./manage.sh start --open`。结束预览用 `./manage.sh stop`。默认联网获取公开行情，预览关闭系统通知。指定页面、切换模式和排查启动失败见[预览最新网页](commands.md#预览最新网页)。

[manage.sh](../manage.sh) 把源码预览交给[预览管理脚本](../scripts/manage.py)，把 `app` 命令交给[安装版管理脚本](../scripts/mac_app.js)。预览跳过项目 `.env` 和旧库导入。下面的配置只针对命令行操作。

| 设置 | 默认行为 |
| --- | --- |
| `PYTHON_BIN` | 未指定时依次查找 `.venv-personal`、`.venv312`、`.venv` 下的 Python 和系统 `python3` |
| `GOLDPRICE_HOME`、`DATABASE_PATH` | 默认使用 `tmp/dev-preview/monitor.db`。显式指定的数据库路径优先，需使用独立的 `.db` 文件，脚本拒绝正式目录和旧行情库 |
| `PORT`、`GOLDPRICE_OFFLINE` | 首选端口 8170，设 `GOLDPRICE_OFFLINE=1` 可关闭自动采集。重启运行中的预览时，默认沿用之前的模式和首选端口 |
| `HEALTHCHECK_TIMEOUT_SECONDS`、`STOP_TIMEOUT_SECONDS` | 预览启动和退出分别等待 25 秒和 15 秒。脚本核对进程归属，退出超时不会强制结束进程 |

要用另一套测试账本，在**单独的终端窗口**进入项目目录后执行下面的命令。使用同一目录会复用之前的测试记录。

```bash
export GOLDPRICE_HOME="$PWD/tmp/second-preview"
export DATABASE_PATH="$GOLDPRICE_HOME/monitor.db"
./manage.sh config
./manage.sh start --offline --open
```

在同一窗口中执行 `./manage.sh status` 和 `./manage.sh stop`。如果窗口已关闭，在新窗口重新进入项目目录并执行上面两行 `export`，再查询或停止。用完后关闭该窗口，避免后续运维命令沿用测试目录。

### 维护预览库

[维护预览库](commands.md#维护预览库)列出了日线补录、初始化和清理预演的完整示例。预览命令与下文[本机运维命令](#本机运维命令)的默认数据库不同，执行前请核对目标路径。

## 离线测试

在已激活的项目环境运行。下面的自动化检查使用各自的临时数据，浏览器回归会启动本地服务和无头 Chrome。

| 检查 | 命令 | 重点 |
| --- | --- | --- |
| 自动化测试 | `./manage.sh test -q` | 本机访问、采集、规则、账本、预算、复盘、页面导航等 |
| 预览启停 | `python scripts/check_lifecycle.py` | 端口冲突、重复启停、异常记录、离线限制、保留手工启动的服务 |
| Mac 启停 | `python scripts/check_mac_app.py` | 在 Mac 图形会话下编译三份独立标识的临时应用，检查版本选择、签名失败保护、重复启动和后台退出等待 |
| 页面和接口冒烟 | `./manage.sh smoke` | 用合成报价检查本地页面和 API。仅显式加 `--live` 才联网采集 |
| 浏览器交互 | `python scripts/check_dashboard.py` | 导航、走势图、窄屏、交易导入、提醒、试算、回补和复盘 |
| 迁移与接口计时 | `python scripts/check_personal.py` | 合成工作库 v5 升 v10、重复初始化、恢复和 3,000 笔今日接口耗时 |
| 双实例网页 | `python scripts/check_sessions.py` | 同一浏览器的两个端口，单侧重启和实时连接恢复 |
| 账户与换账 | `./manage.sh test -q tests/test_account_book.py tests/test_rebuild_book.py` | 按账户重放、前后端金额、切换前后中断、整库恢复 |
| 一万笔混合流水 | `python scripts/check_personal.py --scale` | 含前述 3,000 笔、真实 HTTP 计时和 Chrome 翻页。加 `--packaged` 对照随包服务 |
| 账本优先冷启动 | `python scripts/check_scale.py --ledger-first` | 让账本接口先做全量重放。加 `--packaged` 使用打包结果 |
| 两版服务演练 | `python scripts/check_upgrade.py` | 需已构建 1.8.0 和本地 1.7.3 构建 12 归档。可用 `--previous` 指定该 ZIP 的路径。脚本核对摘要并使用临时标识及离线菜单栏 |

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

`check_personal.py --packaged` 用随包服务执行迁移，3,000 笔的接口计时仍由源码完成。增加 `--scale` 后，一万笔的接口和浏览器使用对应服务。浏览器检查将截图和服务日志写入 `tmp/browser-check/`，再次运行会更新这些文件。正式发布前按[验收记录](acceptance-1.8.md)区分临时库、公开行情与真实设备测试。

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
