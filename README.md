# AurumDesk 金衡

在 Mac 菜单栏查看国内、国际金价，收到提醒后核对渠道报价和预算，把实际成交记入本机账本，再按周复盘。应用不会向银行或券商提交委托。

**Mac 版 1.8.0 · 构建 13 · SQLite 工作库 v10**　[使用指南](docs/personal.md) · [命令手册](docs/commands.md) · [文档目录](docs/README.md) · [开发与测试](docs/development.md) · [版本验收](docs/acceptance-1.8.md)

## 开始使用

1. [首次安装](docs/mac-monitor.md#首次安装)时，将解压后的 `AurumDesk.app` 放入 `~/Applications/` 并打开。已有 GoldPrice 的用户请先阅读[升级与备份](docs/mac-monitor.md#从-goldprice-升级)。从源码开始可直接看[本机构建](docs/development.md#构建-mac-应用)。
2. 点菜单栏金价，选择**「今日」**。若浏览器提示会话过期，请从菜单栏重新打开。
3. 需要记账时，已有银行积存金可用[克数和均克价登记期初](docs/ledger.md#银行积存金示例)，有完整明细可以[导入交易](docs/ledger.md#导入-csv-和-excel)。同一份持仓只录一次。只看行情可以跳过这一步。
4. 在「打开行情看板 → 提醒设置」添加规则，通过菜单栏「测试本机通知」核对横幅。关闭网页后，菜单栏应用仍可采集行情。

**已有账本**　普通升级保留流水及原核算口径。新建账本按账户独立核算。同一银行开了多个账户时请分别命名。需要清空个人投资记录、保留行情与监控时，先读[备份并重新建账](docs/rebuild-book.md)。这项操作不会随升级自动执行。

**日常启停**　有项目源码时，可在访达双击[启动金衡.command](启动金衡.command)运行[已安装的最新版](docs/mac-monitor.md#启动和停止)。双击[停止金衡.command](停止金衡.command)会退出当前菜单栏应用并停止监控。

**查看最新源码**　在[准备好开发环境](docs/development.md#准备环境)后，执行 `./manage.sh start --open` 打开「今日」，执行 `./manage.sh stop` 结束[独立预览](docs/commands.md#预览最新网页)。预览默认联网查看公开行情，使用单独的账本。

![今日页同时显示两地报价、上金所收盘走势、宏观日历和个人预算](docs/images/today-1.7.2.png)

*图为 2026-12-27 休市时的独立预览，使用公开行情和空白账本。报价时间与收盘日期分别标注。*

## 四个页面

| 页面 | 适合做什么 | 进一步阅读 |
| --- | --- | --- |
| 今日 | 看市场状态、估算盈亏和待办，比较渠道含费价格，试算方案 | [价格口径](docs/personal.md#查看行情) · [银行报价](docs/personal.md#银行积存金与含费比价) · [限额与回补](docs/personal.md#三层限额如何配合) |
| 行情监控 | 切换分时、K 线和收盘线，配置提醒，核对采集与通知记录 | [运行自检](docs/mac-monitor.md#查看运行自检) · [历史模拟](docs/personal.md#预警历史模拟) |
| 个人账本 | 记录投资金、首饰和基金，关联成交与买入批次 | [记账](docs/ledger.md) · [分批计划](docs/plans.md) · [基金申购](docs/funds.md) |
| 周报与复盘 | 对账，比较当时的判断与后续成交，检查模拟和预测的样本 | [周报与复盘](docs/review.md) · [跨周决策表现](docs/personal.md#跨周决策表现) |

方案试算会同时核对总预算、计划和批次的剩余额度。卖出后由本人决定是否将回款全部或部分补回总额度。保存试算不会预留资金。

## 数据与运行边界

- 工作库位于 `~/Library/Application Support/GoldPrice/monitor.db`。旧目录名用于兼容已有账本。备份、恢复和升级前检查见[数据与恢复](docs/mac-monitor.md#数据与恢复)。
- 账本和判断记录保存在本机。公开行情需要联网，网页服务只监听本机回环地址。请勿分享带授权的链接、`monitor.instance`、个人数据库或备份。
- 当前构建面向 Apple Silicon，使用本机临时签名，未经 Apple 公证。开市跨夜、真实设备恢复和通知可见性仍有[待验证项目](docs/acceptance-1.8.md#仍待实机验证)。睡眠、断网或退出应用可能漏采。

旧版 GoldPrice 的部署说明、架构决策和早期设计已列入[历史资料](docs/README.md#历史资料)。
