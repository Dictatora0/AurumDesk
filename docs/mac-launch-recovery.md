# Mac 启动检查与故障版本排除

在源码目录双击 `启动金衡.command` 或运行 `./manage.sh app start`，启动器会选择未排除的最高安装版本，同版本再比较构建号。切换前先校验目标签名，再正常退出原应用并等待工作库锁释放。脚本通过 macOS 自带的 JXA 执行，启动和停止均不需要 Python。

## 如何读启动结果

- **后台已就绪**。新包在清单中声明 `AurumDeskReadyProtocol=1`。启动器等待菜单栏完成启动后，给当前菜单进程发出一次检查，最多等待约 30 秒。菜单栏从自己的后台子进程成功取得行情响应、核对服务 PID 后才应答。启动器核对本次检查编号、菜单 PID、实际安装路径、服务父子关系和工作库锁。就绪只表示菜单栏能与该后台通信，不保证外部行情源在线或系统通知可见。
- **旧版后台就绪未验证**。旧包没有声明检查协议。启动器只能确认菜单栏已启动，需从应用的运行自检核对采集情况。
- **后台未就绪**。启动命令返回失败，不自动换用较低版本。此时菜单栏可能仍在运行。先用 `./manage.sh app status` 核对路径和版本，并查看本机 `startup.log`。状态命令只查看安装候选和菜单进程，不发出后台检查。

检查使用应用工作目录中的短期文件 `monitor.probe` 和 `monitor.ready`，仅包含随机检查编号、进程号和应用路径。启动器不读取 `monitor.instance`，不向任何端口发送请求，也不将访问凭据交给其他进程。

## 暂时排除故障版本

先停止菜单栏和服务，再对照 `status` 输出填写故障安装包的实际完整路径。下面以用户应用目录中的 AurumDesk 为例。

```sh
./manage.sh app status
./manage.sh app stop
./manage.sh app exclude "$HOME/Applications/AurumDesk.app"
./manage.sh app status
```

`exclude` 只更新工作目录下的 `launcher-exclusions.json`。记录按解析符号链接后的安装路径、版本号和构建号匹配。别名与本体视为一份安装，同路径的新构建可以重新参与选择。全部候选被排除或记录损坏时，启动器拒绝启动。此设置只影响上述脚本，不改变 Finder 手动打开的应用，也不修改系统登录项。

**回退应用前应单独核对数据库兼容性。** 如果新版已升级工作库，应先保存当前数据，再按[数据与恢复](mac-monitor.md#数据与恢复)恢复与旧版兼容的快照。确认应用与工作库配套后再运行 `./manage.sh app start`。

恢复同一版本的候选资格时，也要先停机。

```sh
./manage.sh app stop
./manage.sh app restore "$HOME/Applications/AurumDesk.app"
./manage.sh app status
```

`app restore` 只取消候选排除。它不会自动启动应用、还原数据库或更改个人账本。

## 隔离验收

`python scripts/check_mac_app.py` 在临时目录编译独立标识的签名假菜单和持锁子进程，覆盖别名、版本选择、签名失败、后台迟退、错误应答、显式排除与恢复。测试使用实际的 Swift 应答代码和 JXA 启动逻辑，不启动已安装应用，不使用正式工作库，也不模拟系统通知授权。

另可用 `python scripts/check_upgrade.py` 验证两版随包服务的真实应答和旧库回退。该脚本仅在临时目录中编译演练菜单栏，使用独立应用标识、模拟持仓和离线服务，跳过登录项与授权请求。参见[版本验收](acceptance-1.8.md)。
