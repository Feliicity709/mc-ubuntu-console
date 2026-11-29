#!/usr/bin/env bash
set -euo pipefail
umask 077

source_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
target="$HOME/.local/share/mc-ubuntu-console-app"
unit_dir="$HOME/.config/systemd/user"

if (( EUID == 0 )); then
    printf '%s\n' '请使用运行 Minecraft 的普通 Ubuntu 账号执行此脚本。' >&2
    exit 1
fi

/usr/bin/python3 -c 'import sys; raise SystemExit(sys.version_info < (3, 10))' || {
    printf '%s\n' '请先安装 Python 3.10 或更新版本。' >&2
    exit 1
}

install -d -m 700 -- "$target" "$unit_dir"
if [[ "$source_dir" != "$target" ]]; then
    install -m 600 -- "$source_dir/"{panel.py,runtime.py,storage.py,saved_terrain.py,terrain-colors.tsv,live_bridge.py,live-agent.jar,live-hook.jar} "$target"
fi

cat > "$unit_dir/mc-ubuntu-console.service" <<'EOF'
[Unit]
Description=Minecraft Java administration panel

[Service]
Type=simple
Environment=PYTHONUTF8=1
ExecStart=/usr/bin/python3 %h/.local/share/mc-ubuntu-console-app/panel.py serve --agent-only
Restart=on-failure
RestartSec=3
KillMode=mixed
TimeoutStopSec=60
UMask=0077

[Install]
WantedBy=default.target
EOF

/usr/bin/python3 "$target/panel.py" init
if ! systemctl --user daemon-reload; then
    printf '\n%s\n' 'systemd 用户会话不可用，可前台启动面板：'
    printf '%s\n' 'python3 "$HOME/.local/share/mc-ubuntu-console-app/panel.py" serve --agent-only'
    exit 1
fi
systemctl --user enable --now mc-ubuntu-console.service
if [[ $(loginctl show-user "$(id -un)" --property=Linger --value 2>/dev/null || true) != yes ]]; then
    if ! loginctl enable-linger "$(id -un)" 2>/dev/null; then
        printf '\n%s\n' '当前账号退出最后一个 SSH 会话后，Ubuntu 可能关闭游戏进程。请管理员执行一次以下命令，使服务持续运行：'
        printf 'sudo loginctl enable-linger %q\n' "$(id -un)"
    fi
fi
printf '\n%s\n' '代理已启动。请在方块控制台 Windows 客户端内填写 SSH 连接信息，代理端口为 8765。'
