# 方块控制台

在 Windows 上管理 Ubuntu 里的 Minecraft Java 服务端。通过 SSH 连上后，可以上传开服包、收发控制台指令、看 CPU 和内存占用，也可以在地图上看地形和玩家位置。

**下载 1.3.2**　Windows 电脑用 `MinecraftUbuntuConsole.exe`，Ubuntu 服务器用 `minecraft-ubuntu-agent-1.3.2.tar.gz`。两个文件都在[版本下载页](https://github.com/Feliicity709/mc-ubuntu-console/releases/tag/v1.3.2)。

## 首次安装

1. 将 `minecraft-ubuntu-agent-1.3.2.tar.gz` 上传到 Ubuntu 上的普通 SSH 用户目录，在该目录执行以下命令。

   ```bash
   tar -xzf minecraft-ubuntu-agent-1.3.2.tar.gz
   cd minecraft-ubuntu-agent
   bash install.sh
   ```

   代理使用 Python 3.10 或更新版本。首次安装只显示一次访问密钥，请保留。Minecraft 的 Java 版本与服务端包一致，例如 1.20.1 Forge 通常使用 Java 17。

2. 在自己的 Windows x64 电脑上双击 `MinecraftUbuntuConsole.exe`。输入平时登录 Ubuntu 用的地址、用户名、SSH 端口，以及 SSH 密码或 OpenSSH 私钥。再填上安装时生成的代理访问密钥，代理端口默认 `8765`。程序会自动建立 SSH 转发，Windows 端无需安装 Python。

3. 首次连接时，程序会显示 SSH 主机指纹。若要核对，可在 Ubuntu 上运行 `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`，并按窗口显示的密钥类型选择对应的 `.pub` 文件。用户名、地址、端口、私钥路径和已信任的主机指纹保存在本机。密码和访问密钥仅用于当前程序会话。

Ubuntu 上的代理监听 `127.0.0.1:8765`。SSH 服务需要允许本地端口转发。Minecraft 玩家照常使用实例设置的游戏端口连接。

**让服务器在关闭客户端后继续运行**。安装脚本会尝试启用 systemd 用户驻留。如果 Ubuntu 要求管理员权限，请执行 `sudo loginctl enable-linger "$USER"`。启动检查页会显示驻留状态。用 `systemctl --user status mc-ubuntu-console` 查看代理状态，用 `journalctl --user -u mc-ubuntu-console -f` 查看日志。没有 systemd 用户会话的环境可前台运行 `python3 panel.py init` 和 `python3 panel.py serve --agent-only`，并保持该进程运行。

## 创建和管理服务端

- **上传服务端包**支持 ZIP、TAR、TAR.GZ、TGZ。每次上传创建独立实例。使用自己信任的专用服务端压缩包，包内的启动命令和安装脚本将在 Ubuntu 上运行。
- **注册已有目录**使用 Ubuntu 绝对路径。请用原启动方式正常停止实例，并给代理账号该目录的读写权限，再由方块控制台启动。多个实例请配置不同的游戏端口。
- **启动命令**会尝试从 `start.sh`、`run.sh`、`server.sh` 和常见的 JAR 自动识别，也可以手工填写，比如 `java -Xms2G -Xmx4G -jar server.jar nogui`。脚本应让游戏进程保持前台运行并继承标准输入输出。已有 `setup.sh` 的包可先点击「执行安装」。阅读并同意 Minecraft EULA 后，在「实例与图标」记录同意，再点击「启动」。
- **运行概览**显示主机 CPU、内存、磁盘和服务端 CPU、驻留内存，以及游戏报告的在线人数。**实时控制台**可以输入 `list`、`say`、`whitelist add 玩家名` 等指令，点击「停止」会发送 `stop` 让游戏正常存盘。
- **服务器设置**可调整标题、MOTD、64 × 64 PNG 图标、端口、人数、难度、白名单和视距。属性和图标需要停服后修改。常用 `gamerule` 可在游戏运行中查询和修改。
- **启动检查**会读取 Ubuntu、处理器架构、实际 Java 版本、启动入口、EULA 和后台驻留状态。对于 Forge 和 NeoForge 可从唯一一套 `unix_args.txt` 识别启动方式。仅有受支持的 Forge 安装器时可先执行安装，再重新检查，将新识别的命令填入设置并保存。Fabric、Quilt、Paper 和 Purpur 的明确启动核心会优先于同目录的原版 JAR。
- **日志排查**可搜索关键字、筛选警告和错误、导出当前显示的日志。小窗口中指令栏固定在日志底部。输入指令后会显示当前服务端返回的候选。用上下键选择、Tab 填入、Enter 发送、Esc 收起。收起后，上下键可回看当前实例的发送历史。
- **世界地图 → 实时地形与玩家**自动读取当前视野内已经写入 Anvil 存档的区块。进地图、拖动或缩放都会自动取图，游戏停服时也能浏览。实时与存档地表共用一份方块配色表和高度阴影规则。尚在生成的区块会在地表准备好后自动出现。下界展示最上层，常见为基岩顶。未生成区域保留空白。
- 桌面保留最近浏览的区块。移动视野沿用同一条实时连接，优先采样新进入观察范围的边缘。已保存的地形在可见范围内分批复查，常规视野约每 8 秒开始下一轮；存盘时间、视野大小和网络速度会影响实际延迟。
- 地图页通过同一条 SSH 数据流每游戏刻接收玩家位置。桌面目标每 10 ms 绘制一次，中间位置通过插值显示。在 20 TPS 下权威坐标通常每 50 ms 更新。每次最多采样一个已加载区块，单个 9 × 9 区块视口在 20 TPS 下约 4 秒一轮，多窗口共用采样预算。地图页关闭后停止订阅和存档轮询。
- **世界地图 → 存档区块分布**可查看离线存档、各维度区域和已保存区块，支持按区域坐标定位。上方同时保留出生区与 Chunky 预生成进度。
- **实时组件**随 Ubuntu 代理一起安装，由代理在启动游戏时通过 `JAVA_TOOL_OPTIONS` 加载。Minecraft 1.20.1 的原版、Forge、Fabric、Paper 已验；其他版本的实时功能取决于核心 API。客户端无需安装模组。

## 数据、升级和排障

Ubuntu 实例数据在 `~/.local/share/mc-ubuntu-console/`，其中 `backups/` 保存客户端修改之前的属性、图标和 EULA 文件副本。已有服保留原目录和世界。世界备份仍由服主安排。

升级代理时先在桌面客户端停服，再从新版解压目录运行 `bash install.sh`，最后运行 `systemctl --user restart mc-ubuntu-console`。需重置密钥时可从解压目录运行 `python3 panel.py init --rotate`，然后重启代理。已启用用户驻留时，关闭 Windows 程序后已启动的游戏继续运行。
