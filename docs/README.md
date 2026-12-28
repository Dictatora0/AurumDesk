# AurumDesk 文档目录

[项目首页](../README.md) · [个人使用指南](personal.md) · [当前版本验收](acceptance-1.8.md)

初次使用建议依次完成安装、登记持仓、设置预算和测试提醒。已有账本时先确认当前工作库和备份位置，避免重复建账。

## 按任务查找

| 我想做什么 | 从哪里开始 |
| --- | --- |
| 首次安装，或沿用原来的 GoldPrice 账本和登录项 | [首次安装](mac-monitor.md#首次安装) · [沿用旧版目录](mac-monitor.md#从-goldprice-升级) · [回退前核对](personal.md#升级与回退) |
| 启动、停止、重启，或用独立账本查看新版网页 | [常用命令速查](commands.md#常用命令速查) · [安装版启停](mac-monitor.md#启动和停止) · [源码预览](commands.md#预览最新网页) |
| 从终端打开指定页面、切换离线模式或排查启动失败 | [打开页面](commands.md#打开指定页面) · [切换模式](commands.md#切换联网模式或端口) · [常见问题](commands.md#常见问题) |
| 看内外盘、收盘走势、美元汇率和价差 | [查看行情](personal.md#查看行情) · [来源与时效](mac-monitor.md#行情口径与当前限制) |
| 查询银行公开报价、比较同一克重的实际费用 | [银行积存金与含费比价](personal.md#银行积存金与含费比价) |
| 核对宏观事件前后的价格变化 | [宏观日历](personal.md#宏观日历) |
| 添加到价提醒、试算过去会触发几次 | [设置与静默](mac-monitor.md#试运行提醒) · [历史模拟](personal.md#预警历史模拟) |
| 建立期初、批量导入、补记或撤销成交 | [积存金期初示例](ledger.md#银行积存金示例) · [个人账本](ledger.md) · [文件格式](ledger.md#导入-csv-和-excel) · [更正与撤销](ledger.md#更正撤销与恢复) |
| 仅保留历史行情和监控设置，清空个人投资数据 | [备份、换账与恢复](rebuild-book.md) · [换账核对表](acceptance-1.8.md#换账核对表) |
| 后台启动失败，临时排除某个版本 | [启动检查与恢复候选](mac-launch-recovery.md) |
| 设置分批目标、关联已买入的流水 | [建立计划](plans.md#建立计划) · [记录与核对](plans.md#记录与核对) |
| 管理总预算和计划上限，确认卖出回款 | [三层限额与手动回补](personal.md#三层限额如何配合) |
| 查支持的基金、登记待确认申购、释放预留 | [自动采集范围](funds.md#自动采集范围) · [确认申购](funds.md#如何登记一笔联接基金申购) |
| 比较买入、减仓和等待，记录当时的判断 | [从提醒到决定](personal.md#从一次提醒到一次决定) · [跨周比较](personal.md#跨周决策表现) |
| 看周报、复盘策略、核对预测 | [本周概览](review.md#本周概览) · [策略复盘](review.md#策略复盘) · [预测验证](review.md#预测验证) |

## 常见问题

| 现象 | 先检查什么 |
| --- | --- |
| 浏览器提示未授权，旧书签打不开 | 从菜单栏重新选择「今日」或「打开行情看板」。[会话与菜单入口](mac-monitor.md#从菜单栏开始) |
| 今日页只剩行情，找不到预算或持仓 | 点「显示金额」。隐藏设置在刷新后保留，只影响今日页。[首次使用](personal.md#第一次打开) |
| 国内和国际都有价格，价差仍显示横线 | 对照状态与报价时间。休市、失效或三路时间相差过大都会暂停计算。[价差口径](mac-monitor.md#行情口径与当前限制) |
| 看得到日线，分时为空 | 分时只显示最近 24 小时的有效报价。历史补录不生成分时或触发通知。[行情说明](personal.md#查看行情) |
| 规则触发了，却没看到横幅 | 先看「活动记录」中的提交结果，再查静默、冷却、通知授权和专注模式。[运行自检](mac-monitor.md#查看运行自检) |
| 申购已导入，仍显示待确认 | 在「确认份额」核对已有流水，避免重复入账。[申购处理](funds.md#如何登记一笔联接基金申购) |
| 卖出后总余额没变 | 在「今日 → 资金与回补 → 卖出回款」手动选择回补金额。原计划和批次支出保留。[预算示例](personal.md#三层限额如何配合) |
| 需要从备份找回记录 | 先保留现有工作库，在新目录检查备份与增量。[恢复演练](mac-monitor.md#恢复演练) |

## 开发与验收

- [命令手册](commands.md) 提供安装版与预览版的启停对照、日志、预览库维护和测试示例。
- [开发指南](development.md) 包含源码入口、预览目录配置、离线测试、Mac 打包和本机运维命令。
- [1.8 六阶段验收](acceptance-1.8.md) 包括版本兼容、双实例、大账本和回退结果。
- [本机会话与通知](architecture-runtime.md) 说明双实例隔离和写锁重试。[行情与复盘试点](market-review-pilot.md) 记录时间口径和组件选型依据。
- [1.7 系列验收](acceptance-1.7.md) 按版本列出界面变更、自动化证据、预览数据和实机边界。
- [设备场景记录](mac-monitor.md#第一轮验收记录) 与 [跨夜实测方法](mac-monitor.md#第二轮跨夜实测) 用于核对真实的采集、恢复与通知。

## 历史资料

以下文档保留对应时期的证据。旧版本号、测试数量、部署命令和运行指标只适用于各自记录的环境。

- **早期 Mac 版**　[1.6 个人版验收](personal-acceptance.md) · [分阶段验收记录](acceptance-stages.md) · [1.5 与 1.5.1 资源对比](runtime.md)
- **GoldPrice 旧版**　[原开发说明](archive/goldprice.md) · [初期功能总结](COMPLETION_SUMMARY.md) · [性能与稳定性总结](superpowers/implementation-summary.md)
- **架构决策**　[存储](adr/0001-storage-choice.md) · [缓存](adr/0002-cache-namespaces.md) · [配置](adr/0003-env-config.md) · [日志](adr/0004-logging-choice.md)
- **设计稿**　[行情监控](superpowers/specs/2026-03-13-gold-price-monitor-design.md) · [功能扩展](superpowers/specs/2026-03-16-gold-price-enhancements-design.md) · [性能与稳定性](superpowers/specs/2026-03-16-performance-stability-design.md) · [增强方案](superpowers/specs/2026-03-16-performance-stability-enhancement-design.md)
- **实施计划**　[性能优化](superpowers/plans/2026-03-17-performance-stability-implementation.md) · [工程加固](superpowers/plans/2026-05-21-goldprice-hardening-fix-plan.md)
