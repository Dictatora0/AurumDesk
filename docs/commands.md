# AurumDesk 金衡命令手册

[项目首页](../README.md) · [安装与升级](mac-monitor.md) · [开发环境](development.md#准备环境) · [常见问题](#常见问题)

日常看盘、记账和接收提醒，用**安装版**。想看仓库里的最新网页，或试填一笔交易，用**源码预览**。两者可以同时运行，默认使用不同的账本。

## 常用命令速查

打开 Mac 的「终端」，先进入包含 [manage.sh](../manage.sh) 的项目目录。项目放在「下载」下的 `GoldPrice` 文件夹时，执行下面这行。放在其他位置时，输入 `cd` 和一个空格，把项目文件夹拖进终端，再按回车。

```bash
cd "$HOME/Downloads/GoldPrice"
```

每次新开终端窗口都要先进入项目目录。然后按需要选一条命令执行。

| 要做什么 | 安装版 · 正式账本 | 源码预览 · 独立账本 |
| --- | --- | --- |
| 启动 | `./manage.sh app start` | `./manage.sh start --open` |
| 查看状态 | `./manage.sh app status` | `./manage.sh status` |
| 重新打开网页 | 点菜单栏金价，选择「今日」 | `./manage.sh open` |
| 重启 | `./manage.sh app restart` | `./manage.sh restart --open` |
| 停止 | `./manage.sh app stop` | `./manage.sh stop` |

**退出安装版会停止行情监控和提醒。** 只想关掉网页，直接关闭浏览器标签页即可。两种模式下，关闭网页都不会结束后台服务。

## 使用安装版

安装版需要先[安装到 Mac](mac-monitor.md#首次安装)。有项目源码时，可以在访达双击[启动金衡.command](../启动金衡.command)或[停止金衡.command](../停止金衡.command)，效果与上表对应的 `app` 命令相同。两种方式都无需配置 Python。

1. 执行 `./manage.sh app status` 查看版本、运行状态和实际安装路径。已有用户可能看到 `GoldPrice.app`，这是[兼容旧登录项的路径](mac-monitor.md#从-goldprice-升级)。
2. 执行 `./manage.sh app start` 运行已安装的最新版。若状态显示「可切换至」，启动命令会先校验新版，再等待旧版退出。已经运行最新版时，重复启动会沿用原进程。
3. 点菜单栏金价进入「今日」。要确认采集和通知是否正常，打开「行情监控 → 运行自检」。`app status` 只检查应用进程。

启动和重启会按版本号、构建号依次比较用户与系统应用目录中的安装版。脚本不会下载更新或把 `tmp/mac/` 中的开发构建直接用于正式账本。只有源码或 ZIP 时，请先看[构建方法](development.md#构建-mac-应用)和[升级与备份](mac-monitor.md#从-goldprice-升级)。

### 后台就绪与版本排除

1.8 开始，`app start` 和 `app restart` 会等待菜单栏确认后台可用。显示「旧版后台就绪未验证」时需在原应用中查看运行自检。若显示未就绪，请先停止并检查日志，核对应用和工作库版本。

停服后可用 `./manage.sh app exclude "/实际路径/AurumDesk.app"` 临时排除某个故障构建。用 `./manage.sh app restore "/实际路径/AurumDesk.app"` 恢复其候选资格。这两条命令均不更改安装文件或数据库。参见[启动检查与故障版本排除](mac-launch-recovery.md)。

### 重新建账与整库恢复

普通升级保留交易。需要重新建账时，先用 `./manage.sh rebuild-book --help` 查看参数，再按[备份、换账与恢复](rebuild-book.md)核对完整路径。换账命令会清空指定工作库的个人投资数据，保留行情和监控设置。整库恢复会先另存当前工作库，新增流水和行情须单独核对。

## 预览最新网页

首次使用先按[准备环境](development.md#准备环境)安装依赖。然后运行下面两行。若第一行报告缺少依赖或目录不可写，先处理提示再启动。

```bash
./manage.sh doctor
./manage.sh start --open
```

看到「服务就绪」后，浏览器会自动打开「今日」。默认联网采集公开行情，关闭系统通知。预览记录保存在项目内的 `tmp/dev-preview/monitor.db`，停止后仍保留。网页顶部会标明源码预览。同一浏览器可同时打开两个服务，重启其中一个后仅需重新授权该服务。新预览库没有个人持仓，正式账本位于 `~/Library/Application Support/GoldPrice/monitor.db`。

### 打开指定页面

预览已经启动时，用下表命令重新获取一次性授权。直接输入端口或收藏旧授权链接可能打不开页面。请勿分享带授权的地址或 `monitor.instance` 文件。

| 页面 | 已启动时执行 |
| --- | --- |
| 今日 | `./manage.sh open` 或 `./manage.sh open today` |
| 行情监控 | `./manage.sh open monitor` |
| 个人账本 | `./manage.sh open ledger` |
| 账本中的基金区域 | `./manage.sh open funds` |
| 周报与复盘 | `./manage.sh open review` |

启动时也能指定页面，例如 `./manage.sh start --open monitor`。只想在后台启动时，执行 `./manage.sh start`。

### 切换联网模式或端口

| 场景 | 执行一条即可 |
| --- | --- |
| 第一次启动就关闭联网采集 | `./manage.sh start --offline --open` |
| 把运行中的预览改为离线 | `./manage.sh restart --offline --open` |
| 恢复联网并查看行情 | `./manage.sh restart --live --open monitor` |
| 改用首选端口 8171 | `./manage.sh restart --port 8171 --open` |
| 改完代码，沿用当前模式和首选端口 | `./manage.sh restart --open` |

重复执行 `start` 会复用当前实例。要修改正在运行的参数，请用 `restart`。首选端口默认为 8170，遇到占用会自动另选。用 `./manage.sh status` 看实际端口。离线模式不会自动采集行情，空白库里也没有分时和日线。

### 看状态和日志

| 命令 | 如何读结果 |
| --- | --- |
| `./manage.sh config` | 查看 Python、预览库、日志路径和默认首选端口。切换目录或维护数据前先核对路径 |
| `./manage.sh doctor` | 在配置之外，检查常用依赖和预览目录的写入权限 |
| `./manage.sh status` | 查看运行模式、进程号、实际端口、服务状态和各路行情。服务就绪时，行情仍可能过期或为空 |
| `./manage.sh daemon-check` | 和 `status` 做相同检查，适合在脚本中判断服务是否就绪 |
| `./manage.sh logs 50 --no-follow` | 打印预览日志的最后 50 行后退出 |
| `./manage.sh logs` | 显示最近 80 行并持续跟踪。按 Ctrl+C 只退出日志查看 |

查看帮助用 `./manage.sh help`。查看某条预览命令的参数用 `./manage.sh start --help` 或 `./manage.sh logs --help`。预览状态检查的退出码为 `0` 表示就绪，`3` 表示未运行，`1` 表示检查异常，`2` 通常表示命令参数有误。

## 维护预览库

先执行 `./manage.sh config`，确认「预览库」指向自己的测试目录。下面的命令只用于预览。直接运行 `python scripts/sync_history.py` 等[本机运维命令](development.md#本机运维命令)时，默认目标可能是正式账本。

### 补录上金所日线

下面的示例会联网补录指定区间的日线，日期按北京时间填写，起始日不能晚于结束日，结束日不能晚于今天。若预览正在离线运行，先执行 `./manage.sh stop` 或切回联网模式。

```bash
./manage.sh sync-history 2026-12-21 2026-12-25
```

检查输出里的「新增或修订」数量和日期覆盖范围，再刷新网页。若要再次核对已同步区间，在命令末尾加 `--refresh`。补录日线不会生成分时数据。

### 初始化和清理预演

日常启动会自动准备预览库。需要单独初始化或升级时，先停止预览，再执行 `./manage.sh init-db`。这条命令不会清空已有账本。

只有排查旧回填记录时才需要下面的命令。先停止预览，按记录的**创建时间**填写起止范围，两端均包含在内。

```bash
./manage.sh cleanup-backfill --dry-run \
  --created-after 2026-09-01T00:00:00 \
  --created-before 2026-09-01T23:59:59
```

带 `--dry-run` 时只统计。输出中的 `deleted_history` 是缺少来源关联的行情记录数，`deleted_signals` 是数据不完整的分析信号数。**去掉 `--dry-run` 会实际删除匹配记录。** 只想看数量时保留该参数。

## 测试和打包

| 目标 | 命令 | 说明 |
| --- | --- | --- |
| 快速检查网页和接口 | `./manage.sh smoke` | 使用临时库和离线样本 |
| 检查公开行情源 | `./manage.sh smoke --live` | 在临时库联网采集一轮 |
| 只测管理命令 | `./manage.sh test -q tests/test_manage_script_static.py` | 检查参数、目录保护和网页授权 |
| 运行全量测试 | `./manage.sh test -q` | 其余参数传给 pytest |
| 构建 Mac 应用 | `./manage.sh build` | 输出到 `tmp/mac/AurumDesk.app`，不会自动安装 |

改过网页或 Python 代码时，应完整构建。`./manage.sh build --reuse-backend` 会沿用上次打包的服务和网页，只适合已有构建且仅改了原生菜单栏的情况。**双击构建出的应用会访问正式工作目录。** 验证新版时可按[开发指南](development.md#构建-mac-应用)用临时库检查随包服务。

## 常见问题

| 现象 | 处理方法 |
| --- | --- |
| 提示找不到 `./manage.sh` | 运行 `pwd` 和 `ls -l manage.sh`，确认终端已进入项目根目录 |
| 提示未找到已安装的金衡 | 检查 `~/Applications/` 或 `/Applications/` 下的应用。只有源码时，先用[网页预览](#预览最新网页) |
| 菜单栏还在，`status` 却显示未运行 | 用 `./manage.sh app status` 查看安装版。单独的 `status` 只查预览 |
| 浏览器提示未授权或刚重启过服务 | 安装版从菜单栏重新进入。预览执行 `./manage.sh open` |
| 启动失败或超时 | 依次检查 `./manage.sh doctor`、`./manage.sh status` 和 `./manage.sh logs 50 --no-follow` |
| 端口变化或提示实例归属无法验证 | 先核对 `config` 的库路径和 `status` 的实际端口。手工运行的服务请回到原终端退出，不要按端口强制结束进程 |
| 看到多个菜单栏实例或运行路径不在安装目录 | 从各自菜单栏退出多余副本，再执行 `./manage.sh app status` 核对路径 |

需要另一套测试账本或调整等待时间时，参见[预览目录与配置](development.md#隔离预览)。
