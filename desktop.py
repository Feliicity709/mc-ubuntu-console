import argparse
import base64
from collections import deque
from datetime import datetime
import json
import os
from pathlib import Path
import queue
import re
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from urllib.parse import urlencode

from desktop_live import Completion, LiveMap
from desktop_transport import Remote, RemoteError


DATA = Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'MinecraftUbuntuConsole'
APP_ICON = Path(__file__).with_name('console.ico')
PHASE = {'stopped': '已停止', 'starting': '正在启动', 'running': '运行中', 'stopping': '正在停止',
         'installing': '正在安装', 'failed': '异常退出'}
FIELDS = [
    ('motd', '游戏列表标题（MOTD）', str), ('server-port', '游戏端口', int),
    ('max-players', '最大在线人数', int), ('view-distance', '视距', int),
    ('simulation-distance', '模拟距离', int), ('spawn-protection', '出生点保护', int),
    ('difficulty', '难度', ('peaceful', 'easy', 'normal', 'hard')),
    ('gamemode', '游戏模式', ('survival', 'creative', 'adventure', 'spectator')),
    ('online-mode', '正版验证', bool), ('white-list', '启用白名单', bool),
    ('pvp', '玩家对战', bool), ('allow-flight', '允许飞行', bool), ('hardcore', '极限模式', bool),
    ('enable-command-block', '启用命令方块', bool), ('enable-status', '公开游戏状态', bool),
]
RULES = ('keepInventory', 'doDaylightCycle', 'doWeatherCycle', 'doMobSpawning', 'mobGriefing',
         'doFireTick', 'doInsomnia', 'doImmediateRespawn', 'randomTickSpeed', 'playersSleepingPercentage')
BG, WHITE, INK, MUTED, GREEN, DARK = '#f2f5f3', '#ffffff', '#182f28', '#526b61', '#14674e', '#132c25'


def brand(parent, size, background):
    canvas = tk.Canvas(parent, width=size, height=size, bg=background, highlightthickness=0)
    def face(points, color):
        canvas.create_polygon(*[v * size for v in points], fill=color, outline='')
    face((.07,.28,.50,.05,.93,.28,.5,.51), '#78d8a3')
    face((.07,.33,.47,.55,.47,.94,.07,.72), '#39a67d')
    face((.53,.55,.93,.33,.93,.72,.53,.94), '#1c8565')
    return canvas


def capacity(value):
    if value is None:
        return '—'
    return f'{value / 1024 ** 3:.1f} GiB' if value >= 1024 ** 3 else f'{value / 1024 ** 2:.0f} MiB'


def proportion(value, total):
    return 100 * value / total if value is not None and total else None


def percent(value):
    return '—' if value is None else f'{value:.1f}%'


def button(parent, title, command, accent=False):
    return ttk.Button(parent, text=title, command=command, style='Accent.TButton' if accent else 'TButton')


def entry_row(parent, row, title, variable, show='', readonly=False):
    ttk.Label(parent, text=title).grid(row=row, column=0, sticky='w', padx=(0, 11), pady=5)
    entry = ttk.Entry(parent, textvariable=variable, show=show, state='readonly' if readonly else 'normal')
    entry.grid(row=row, column=1, sticky='ew', pady=5)
    parent.columnconfigure(1, weight=1)
    return entry


class Desktop:
    def __init__(self, root, local_port):
        self.root = root
        self.local_port = local_port
        self.events = queue.SimpleQueue()
        self.remote = None
        self.closed = threading.Event()
        self.servers = []
        self.server = ''
        self.config = {}
        self.config_loading = False
        self.state = {}
        self.cursor = 0
        self.history = []
        self.log_rows = deque(maxlen=1200)
        self.command_history = []
        self.history_index = 0
        self.stale = False
        self.host_title = 'Ubuntu 工作区'
        self.generation = 0
        self.region = None
        self.map_data = {}
        self.map_request = 0
        self.map_pending = False
        self.dimension_ids = []
        self.region_hits = []
        self.current_busy = False
        self.polling = False
        self.connection_dialog = None
        self.action_buttons = {}
        self.status = tk.StringVar(value='尚未连接 Ubuntu')
        root.title('方块控制台 · Minecraft Ubuntu')
        if os.name == 'nt' and APP_ICON.is_file():
            root.iconbitmap(default=str(APP_ICON))
        root.geometry(f'{min(1260, root.winfo_screenwidth()-40)}x{min(810, root.winfo_screenheight()-85)}')
        root.minsize(890, 600)
        root.configure(bg=BG)
        root.protocol('WM_DELETE_WINDOW', self.close)
        self.styles()
        self.layout()
        root.after(60, self.dispatch)
        root.after(2000, self.poll_tick)
        root.after(12000, self.map_tick)

    def styles(self):
        style = ttk.Style(self.root)
        style.theme_use('clam')
        self.root.option_add('*Font', ('Microsoft YaHei UI', 10))
        style.configure('.', background=BG, foreground=INK, font=('Microsoft YaHei UI', 10))
        style.configure('TEntry', padding=5, fieldbackground=WHITE)
        style.configure('TCombobox', padding=5, fieldbackground=WHITE)
        style.configure('TButton', padding=(11, 7), background=WHITE, bordercolor='#d7e3d8', relief='flat')
        style.map('TButton', background=[('active', '#e0ebe0'), ('disabled', '#e8ede7')])
        style.configure('Accent.TButton', background=GREEN, foreground=WHITE, bordercolor=GREEN)
        style.map('Accent.TButton', background=[('active', '#194e35'), ('disabled', '#dce9df')],
                  foreground=[('disabled', MUTED), ('!disabled', WHITE)])
        style.configure('TNotebook', borderwidth=0, tabmargins=(0, 3, 0, 1))
        style.configure('TNotebook.Tab', padding=(17, 8), background='#e1ebe1')
        style.map('TNotebook.Tab', background=[('selected', WHITE), ('active', '#eaf0e9')])
        style.configure('TLabelframe', padding=10, bordercolor='#dbe5db', background=BG)
        style.configure('TLabelframe.Label', background=BG, foreground=GREEN, font=('Microsoft YaHei UI', 10, 'bold'))
        style.configure('Horizontal.TProgressbar', background='#60aa7e', troughcolor='#dce9df', borderwidth=0)
        style.layout('Pages.TNotebook.Tab', [])
        style.configure('Pages.TNotebook', borderwidth=0, tabmargins=0, padding=0)

    def layout(self):
        self.rail = tk.Frame(self.root, bg=DARK, width=max(182, int(self.root.winfo_fpixels('1i') * 1.78)))
        self.rail.pack(side='left', fill='y')
        self.rail.pack_propagate(False)
        mark = tk.Frame(self.rail, bg=DARK)
        mark.pack(fill='x', padx=12, pady=(22, 0))
        brand(mark, 28, DARK).pack(side='left')
        tk.Label(mark, text='方块控制台', bg=DARK, fg=WHITE, font=('Microsoft YaHei UI', 12, 'bold')).pack(side='left', padx=5)
        tk.Label(self.rail, text='Minecraft Java Edition', bg=DARK, fg='#9eb9aa', font=('Segoe UI', 9)).pack(anchor='w', padx=16, pady=(2, 24))
        self.nav = tk.Frame(self.rail, bg=DARK)
        self.nav.pack(fill='x', padx=8)
        self.host_badge = tk.Label(self.rail, text='●  尚未连接', anchor='w', wraplength=145, justify='left', bg=DARK, fg='#b8cfc2')
        self.disconnect_button = button(self.rail, '断开连接', self.disconnect)
        button(self.rail, '连接 Ubuntu', self.connect_dialog, True).pack(side='bottom', fill='x', padx=13, pady=(5, 15))
        self.host_badge.pack(side='bottom', fill='x', padx=14, pady=8)
        content = ttk.Frame(self.root, padding=(18, 15, 18, 4))
        content.pack(fill='both', expand=True)
        toolbar = ttk.Frame(content)
        toolbar.pack(fill='x', pady=(0, 8))
        ttk.Label(toolbar, text='服务端').pack(side='left', padx=(0, 8))
        self.selector = ttk.Combobox(toolbar, state='readonly', width=19)
        self.selector.pack(side='left')
        self.selector.bind('<<ComboboxSelected>>', lambda _: self.select(self.servers[self.selector.current()]['id']))
        self.action_buttons['refresh'] = button(toolbar, '刷新列表', self.refresh_servers)
        self.action_buttons['refresh'].pack(side='left', padx=6)
        self.action_buttons['adopt'] = button(toolbar, '注册已有目录', lambda: self.add_dialog(False))
        self.action_buttons['adopt'].pack(side='right')
        self.action_buttons['upload'] = button(toolbar, '上传服务端包', lambda: self.add_dialog(True), True)
        self.action_buttons['upload'].pack(side='right', padx=6)

        self.work = ttk.Frame(content)
        self.work.pack(fill='both', expand=True)
        controls = ttk.Frame(self.work, padding=(0, 7, 0, 8))
        controls.pack(fill='x')
        self.icon_view = tk.Label(controls, text='▦', bg=BG, fg=GREEN, font=('Microsoft YaHei UI', 20, 'bold'))
        self.icon_view.pack(side='left', padx=(0, 8))
        self.detail = tk.StringVar(value='请选择服务端')
        self.headline = ttk.Label(controls, textvariable=self.detail, font=('Microsoft YaHei UI', 13, 'bold'))
        for action, label in [('start', '启动'), ('stop', '停止'), ('setup', '执行安装'), ('cancel-setup', '取消安装')]:
            control = button(controls, label, lambda key=action: self.server_action(key, {}), action == 'start')
            control.pack(side='right', padx=(7, 0))
            self.action_buttons[action] = control
        self.headline.pack(side='left', fill='x', expand=True)

        self.tabs = ttk.Notebook(self.work, style='Pages.TNotebook')
        self.tabs.pack(fill='both', expand=True)
        self.overview = ttk.Frame(self.tabs, padding=12)
        self.console = ttk.Frame(self.tabs, padding=12)
        self.world = ttk.Frame(self.tabs, padding=12)
        self.settings = ttk.Frame(self.tabs, padding=12)
        self.diagnostic = ttk.Frame(self.tabs, padding=12)
        self.nav_buttons = {}
        for frame, title, icon in [(self.overview, '运行概览', '▥'), (self.console, '实时控制台', '›_'),
                             (self.world, '世界地图', '▦'), (self.settings, '服务器设置', '⚙'), (self.diagnostic, '启动检查', '✓')]:
            self.tabs.add(frame, text=title)
            nav = tk.Button(self.nav, text=f'{icon}    {title}', anchor='w', relief='flat', bd=0, padx=13, pady=9,
                            fg='#bed2c6', bg=DARK, activebackground='#315747', activeforeground=WHITE,
                            command=lambda page=frame: self.tabs.select(page))
            nav.pack(fill='x', pady=2)
            self.nav_buttons[str(frame)] = nav
        self.tabs.bind('<<NotebookTabChanged>>', self.tab_changed)
        self.overview_ui()
        self.console_ui()
        self.world_ui()
        self.settings_ui()
        self.diagnostics_ui()
        self.empty = tk.Frame(content, bg=WHITE, highlightthickness=1, highlightbackground='#d6e4db')
        middle = tk.Frame(self.empty, bg=WHITE, padx=16, pady=14)
        middle.place(relx=.5, rely=.47, anchor='center')
        brand(middle, 62, WHITE).pack(pady=(0, 16))
        self.empty_title = tk.Label(middle, bg=WHITE, fg=INK, font=('Microsoft YaHei UI', 19, 'bold'))
        self.empty_title.pack()
        self.empty_text = tk.Label(middle, bg=WHITE, fg=MUTED, wraplength=400)
        self.empty_text.pack(pady=(9, 18))
        self.empty_button = button(middle, '连接 Ubuntu', self.connect_dialog, True)
        self.empty_button.pack()
        self.footer = ttk.Label(content, padding=(0, 6), textvariable=self.status, foreground=MUTED)
        self.footer.pack(side='bottom', fill='x')
        self.workspace_visibility()
        self.action_states()

    def workspace_visibility(self):
        self.work.pack_forget()
        self.empty.pack_forget()
        if self.server:
            self.work.pack(fill='both', expand=True, before=self.footer)
        else:
            self.empty.pack(fill='both', expand=True, before=self.footer)
            self.empty_title.configure(text='添加第一个服务端' if self.remote else '连接你的 Ubuntu 主机')
            self.empty_text.configure(text='上传专用服务端包，或使用工具栏注册已有目录。' if self.remote else '使用 SSH 连接，然后在这里查看运行状态、发送游戏指令和管理世界。')
            self.empty_button.configure(text='上传服务端包' if self.remote else '连接 Ubuntu', command=(lambda: self.add_dialog(True)) if self.remote else self.connect_dialog)
        self.host_badge.configure(text=f'●  {self.host_title}' if self.remote else '○  尚未连接', fg='#86d8a7' if self.remote else '#b8cfc2')
        if self.remote:
            self.disconnect_button.pack(side='bottom', fill='x', padx=13, before=self.host_badge)
        else:
            self.disconnect_button.pack_forget()
        self.highlight_nav()

    def highlight_nav(self):
        for page, nav in self.nav_buttons.items():
            selected = self.server and page == self.tabs.select()
            nav.configure(bg='#2a513e' if selected else DARK, fg=WHITE if selected else '#bed2c6',
                          state='normal' if self.server else 'disabled', disabledforeground='#81998b')

    def overview_ui(self):
        row = ttk.Frame(self.overview)
        row.pack(fill='x')
        self.metrics = {}
        for index, (key, label) in enumerate([('cpu', '主机 CPU'), ('memory', '主机内存'),
                                               ('disk', '磁盘'), ('players', '在线人数')]):
            box = tk.Frame(row, bg=WHITE, highlightbackground='#dce7dd', highlightthickness=1, padx=13, pady=10)
            box.grid(row=0, column=index, sticky='nsew', padx=(0 if index == 0 else 8, 0))
            row.columnconfigure(index, weight=1, uniform='metric')
            headline, sub = tk.StringVar(value='—'), tk.StringVar(value='等待采样')
            tk.Label(box, text=label, anchor='w', fg=MUTED, bg=WHITE).pack(fill='x')
            tk.Label(box, textvariable=headline, anchor='w', fg=INK, bg=WHITE, font=('Consolas', 21, 'bold')).pack(fill='x')
            tk.Label(box, textvariable=sub, anchor='w', fg=MUTED, bg=WHITE).pack(fill='x')
            self.metrics[key] = (headline, sub)
        graph = ttk.LabelFrame(self.overview, text='主机使用趋势')
        graph.pack(fill='both', expand=True, pady=13)
        ttk.Label(graph, text='绿线 CPU    蓝线内存    最近 90 秒').pack(anchor='w')
        self.graph = tk.Canvas(graph, bg=WHITE, highlightthickness=0, height=135)
        self.graph.pack(fill='both', expand=True, pady=(5, 0))
        self.graph.bind('<Configure>', lambda _: self.draw_graph())
        info = ttk.LabelFrame(self.overview, text='服务端进程与玩家')
        info.pack(fill='x')
        self.process_info = tk.StringVar(value='等待服务端启动')
        self.player_names = tk.StringVar(value='暂无玩家数据')
        ttk.Label(info, textvariable=self.process_info).pack(anchor='w')
        ttk.Label(info, textvariable=self.player_names, wraplength=760).pack(anchor='w', pady=(7, 0))

    def console_ui(self):
        filter_row = ttk.Frame(self.console)
        self.console.columnconfigure(0, weight=1)
        self.console.rowconfigure(1, weight=1)
        filter_row.grid(row=0, column=0, sticky='ew', pady=(0, 8))
        ttk.Label(filter_row, text='日志筛选').pack(side='left')
        self.severity = tk.StringVar(value='全部')
        ttk.Combobox(filter_row, textvariable=self.severity, state='readonly', values=('全部', '警告与错误', '管理与指令'), width=12).pack(side='left', padx=7)
        ttk.Label(filter_row, text='搜索').pack(side='left', padx=(4, 4))
        self.find_log = tk.StringVar()
        ttk.Entry(filter_row, textvariable=self.find_log, width=22).pack(side='left', fill='x', expand=True)
        button(filter_row, '导出当前日志', self.export_logs).pack(side='right', padx=(7, 0))
        area = ttk.Frame(self.console)
        area.grid(row=1, column=0, sticky='nsew')
        self.log = tk.Text(area, bg=DARK, fg='#c6e8cf', font=('Consolas', 10), relief='flat', wrap='char',
                           padx=10, pady=9, state='disabled', height=1, width=1)
        scrollbar = ttk.Scrollbar(area, orient='vertical', command=self.log.yview)
        self.log.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side='right', fill='y')
        self.log.pack(side='left', fill='both', expand=True)
        self.log.tag_configure('command', foreground='#f0cf83')
        self.log.tag_configure('panel', foreground='#96b9ab')
        self.log.tag_configure('warn', foreground='#f2cd7f')
        self.log.tag_configure('error', foreground='#ffac9f')
        for var in (self.find_log, self.severity):
            var.trace_add('write', lambda *_: self.rebuild_logs())
        input_row = ttk.Frame(self.console)
        input_row.grid(row=2, column=0, sticky='ew', pady=(8, 0))
        self.command = tk.StringVar()
        self.command_entry = ttk.Entry(input_row, textvariable=self.command)
        self.command_entry.pack(side='left', fill='x', expand=True)
        self.command_entry.bind('<Return>', lambda _: self.send_command())
        self.command_entry.bind('<Up>', lambda _: self.recall_command(-1))
        self.command_entry.bind('<Down>', lambda _: self.recall_command(1))
        self.action_buttons['command'] = button(input_row, '发送指令', self.send_command, True)
        self.action_buttons['command'].pack(side='left', padx=6)
        self.completion = Completion(self)
        self.autoscroll = tk.BooleanVar(value=True)
        ttk.Checkbutton(input_row, text='自动滚动', variable=self.autoscroll).pack(side='right')

    def world_ui(self):
        self.spawn_label = tk.StringVar(value='出生区：等待服务端日志')
        self.chunky_label = tk.StringVar(value='预生成：暂无 Chunky 任务日志')
        ttk.Label(self.world, textvariable=self.spawn_label).pack(anchor='w')
        self.spawn_bar = ttk.Progressbar(self.world, maximum=100)
        self.spawn_bar.pack(fill='x', pady=(4, 5))
        ttk.Label(self.world, textvariable=self.chunky_label, wraplength=760).pack(anchor='w', pady=(0, 7))
        modes = ttk.Frame(self.world)
        modes.pack(fill='x')
        self.map_mode = tk.StringVar(value='live')
        for key, title in [('live', '实时地形与玩家'), ('saved', '存档区块分布')]:
            ttk.Radiobutton(modes, text=title, value=key, variable=self.map_mode, command=self.map_mode_changed).pack(side='left', padx=(0,8))
        self.live = LiveMap(self, self.world)
        self.saved = ttk.Frame(self.world)
        self.live.frame.pack(fill='both', expand=True)
        bar = ttk.Frame(self.saved)
        bar.pack(fill='x')
        self.dimensions = ttk.Combobox(bar, state='readonly', width=22)
        self.dimensions.pack(side='left')
        self.dimensions.bind('<<ComboboxSelected>>', self.dimension_changed)
        button(bar, '刷新地图', self.refresh_map).pack(side='left', padx=6)
        button(bar, '返回区域分布', self.back_to_regions).pack(side='left')
        self.map_summary = tk.StringVar(value='请选择服务端')
        ttk.Label(self.saved, textvariable=self.map_summary).pack(anchor='w', pady=7)
        self.map_canvas = tk.Canvas(self.saved, bg=DARK, highlightthickness=0, height=240)
        self.map_canvas.pack(fill='both', expand=True)
        self.map_canvas.bind('<Configure>', lambda _: self.draw_map())
        self.map_canvas.bind('<Button-1>', self.region_clicked)
        self.map_canvas.bind('<Motion>', self.region_hover)
        self.map_canvas.bind('<Leave>', lambda _: self.map_hint.set(self.map_caption()))
        coords = ttk.Frame(self.saved)
        coords.pack(fill='x', pady=(6, 0))
        self.map_hint = tk.StringVar(value='点击区域查看已保存的区块')
        ttk.Label(coords, textvariable=self.map_hint).pack(side='left')
        self.x = tk.StringVar(value='0')
        self.z = tk.StringVar(value='0')
        button(coords, '查看区块', self.go_to_region).pack(side='right')
        for variable, name in [(self.z, 'Z'), (self.x, 'X')]:
            ttk.Entry(coords, textvariable=variable, width=7).pack(side='right', padx=4)
            ttk.Label(coords, text=name).pack(side='right')

    def settings_ui(self):
        settings_tabs = ttk.Notebook(self.settings)
        self.settings_tabs = settings_tabs
        settings_tabs.pack(fill='both', expand=True)
        profile = ttk.Frame(settings_tabs, padding=10)
        attr_page = ttk.Frame(settings_tabs)
        game_rules = ttk.Frame(settings_tabs, padding=10)
        settings_tabs.add(profile, text='实例与图标')
        settings_tabs.add(attr_page, text='服务器属性')
        settings_tabs.add(game_rules, text='游戏规则')
        attr_bar = ttk.Frame(attr_page, padding=(10, 5))
        attr_bar.pack(side='bottom', fill='x')
        viewport = tk.Canvas(attr_page, bg=BG, highlightthickness=0, width=1, height=1)
        scroll = ttk.Scrollbar(attr_page, command=viewport.yview)
        scroll.pack(side='right', fill='y')
        viewport.configure(yscrollcommand=scroll.set)
        viewport.pack(fill='both', expand=True)
        attributes = ttk.Frame(viewport, padding=10)
        body_id = viewport.create_window(0, 0, anchor='nw', window=attributes)
        attributes.bind('<Configure>', lambda _: viewport.configure(scrollregion=viewport.bbox('all')))
        viewport.bind('<Configure>', lambda event: viewport.itemconfigure(body_id, width=event.width))

        def scroll_properties(event):
            if str(event.widget).startswith(str(attributes)) or event.widget == viewport:
                viewport.yview_scroll(-1 if event.delta > 0 else 1, 'units')

        self.root.bind('<MouseWheel>', scroll_properties, add='+')

        self.profile = {key: tk.StringVar() for key in ('title', 'path', 'command', 'setup')}
        for i, (key, label) in enumerate([('title', '面板标题'), ('path', 'Ubuntu 目录'), ('command', '启动命令'), ('setup', '安装命令')]):
            entry_row(profile, i, label, self.profile[key], readonly=key == 'path')
        self.action_buttons['profile'] = button(profile, '保存实例信息', self.save_profile, True)
        self.action_buttons['profile'].grid(row=4, column=1, sticky='w', pady=(5, 12))
        ttk.Label(profile, text='游戏列表图标 · 64 × 64 PNG').grid(row=5, column=0, columnspan=2, sticky='w', pady=4)
        icons = ttk.Frame(profile)
        icons.grid(row=6, column=1, sticky='w', pady=5)
        for key, label, callback in [('icon', '选择并保存 PNG', self.icon), ('remove-icon', '清除图标', self.remove_icon)]:
            self.action_buttons[key] = button(icons, label, callback)
            self.action_buttons[key].pack(side='left', padx=(0, 7))
        self.eula_state = tk.StringVar(value='请选择服务端')
        ttk.Label(profile, textvariable=self.eula_state).grid(row=7, column=0, columnspan=2, sticky='w', pady=(12, 6))
        self.action_buttons['eula'] = button(profile, '记录 EULA 同意', self.eula)
        self.action_buttons['eula'].grid(row=8, column=1, sticky='w')
        ttk.Label(profile, text='条款地址  https://aka.ms/MinecraftEULA', foreground=MUTED).grid(row=9, column=1, sticky='w', pady=5)
        ttk.Label(attributes, text='停服后可写入设置，下次启动时生效。').pack(anchor='w', pady=(0, 8))
        ttk.Label(attributes, text='游戏列表标题（MOTD）').pack(anchor='w')
        self.motd = tk.Text(attributes, height=2, bg=WHITE, fg=INK, relief='flat', padx=6, pady=5)
        self.motd.pack(fill='x', pady=(3, 8))
        form = ttk.Frame(attributes)
        form.pack(fill='x')
        self.fields = {}
        for index, (key, label, kind) in enumerate(FIELDS[1:]):
            row, col = divmod(index, 2)
            col *= 2
            if kind is bool:
                value = tk.BooleanVar()
                ttk.Checkbutton(form, text=label, variable=value).grid(row=row, column=col, columnspan=2, sticky='w', pady=4)
            else:
                value = tk.StringVar()
                ttk.Label(form, text=label).grid(row=row, column=col, sticky='w', padx=(0, 8), pady=3)
                widget = ttk.Entry(form, textvariable=value) if kind is int else ttk.Combobox(form, textvariable=value, values=kind, state='readonly')
                widget.grid(row=row, column=col + 1, sticky='ew', padx=(0, 15), pady=3)
                form.columnconfigure(col + 1, weight=1)
            self.fields[key] = (kind, value)
        self.action_buttons['properties'] = button(attr_bar, '保存服务器属性', self.save_properties, True)
        self.action_buttons['properties'].pack(anchor='w', pady=8)
        ttk.Label(game_rules, text='运行中可查询或修改常用 gamerule，其他规则可在控制台输入。').pack(anchor='w', pady=(0, 10))
        opts = ttk.Frame(game_rules)
        opts.pack(fill='x')
        self.rule = tk.StringVar(value=RULES[0])
        self.rule_value = tk.StringVar(value='true')
        rule_menu = ttk.Combobox(opts, textvariable=self.rule, values=RULES, state='readonly', width=30)
        rule_menu.grid(row=0, column=0, padx=(0, 7))
        rule_menu.bind('<<ComboboxSelected>>', lambda _: self.rule_changed())
        self.rule_entry = ttk.Combobox(opts, textvariable=self.rule_value, values=('true', 'false'), state='readonly', width=10)
        self.rule_entry.grid(row=0, column=1, padx=(0, 7))
        for col, (key, label, callback) in enumerate([('query', '查询当前值', lambda: self.apply_rule(False)),
                                                        ('rule', '应用规则', lambda: self.apply_rule(True))], 2):
            self.action_buttons[key] = button(opts, label, callback, key == 'rule')
            self.action_buttons[key].grid(row=0, column=col, padx=(0, 7))
        self.rule_result = tk.StringVar()
        ttk.Label(game_rules, textvariable=self.rule_result, foreground=GREEN).pack(anchor='w', pady=10)

    def diagnostics_ui(self):
        header = ttk.Frame(self.diagnostic)
        header.pack(fill='x', pady=(0, 8))
        ttk.Label(header, text='启动环境检查', font=('Microsoft YaHei UI', 14, 'bold')).pack(side='left')
        button(header, '重新检查', self.run_checks, True).pack(side='right')
        self.check_summary = tk.StringVar(value='选择服务端后检查 Ubuntu 运行环境。')
        ttk.Label(self.diagnostic, textvariable=self.check_summary, wraplength=620).pack(anchor='w', pady=(0, 9))
        self.check_text = tk.Text(self.diagnostic, bg=WHITE, fg=INK, padx=14, pady=12, relief='flat', wrap='word', state='disabled')
        self.check_text.pack(fill='both', expand=True)
        self.check_text.tag_configure('pass', foreground=GREEN)
        self.check_text.tag_configure('fail', foreground='#a14c31')
        self.suggest_command = button(self.diagnostic, '将识别出的命令填入实例设置', self.use_suggestion)
        self.suggest_command.pack(anchor='w', pady=8)
        self.suggest_command.state(['disabled'])
        self.suggestion = None
        self.check_busy = False

    def run_checks(self):
        if self.check_busy or not self.remote or not self.server:
            return
        remote, generation = self.remote, self.generation
        path = self.endpoint('diagnostics')
        self.check_busy = True
        self.check_summary.set('正在读取 Ubuntu、Java 和启动文件…')

        def finish(result):
            if generation != self.generation:
                return
            self.check_busy = False
            self.suggestion = result
            self.check_summary.set(f'{result["system"]}  ·  {result["arch"]}  ·  Python {result["python"]}  ·  {result["core"]}')
            self.check_text.configure(state='normal')
            self.check_text.delete('1.0', 'end')
            for check in result['checks']:
                ok = check['ok']
                mark = '通过' if ok else '待处理' if ok is False else '信息'
                self.check_text.insert('end', f'{mark}   {check["name"]}\n', 'fail' if ok is False else 'pass')
                self.check_text.insert('end', f'{check["detail"]}\n\n')
            self.check_text.configure(state='disabled')
            if result['command'] or result['setup']:
                self.suggest_command.state(['!disabled'])

        def failed(error):
            if generation == self.generation:
                self.check_busy = False
                self.check_summary.set('请更新 Ubuntu 代理以使用启动检查。' if getattr(error, 'status', None) == 404 else str(error))

        self.background(lambda: remote.call(path), finish, failed)

    def use_suggestion(self):
        if not self.suggestion or not self.config:
            return
        for field in ('command', 'setup'):
            if self.suggestion[field]:
                self.profile[field].set(self.suggestion[field])
        self.tabs.select(self.settings)
        self.settings_tabs.select(0)
        self.status.set('已填入识别结果，核对后点击「保存实例信息」。')

    def background(self, action, on_ok, on_error=None):
        def worker():
            try:
                result = action()
            except Exception as exc:
                self.events.put((on_error or self.error, (exc,)))
            else:
                self.events.put((on_ok, (result,)))
        threading.Thread(target=worker, daemon=True).start()

    def dispatch(self):
        for _ in range(140):
            try:
                callback, args = self.events.get_nowait()
            except queue.Empty:
                break
            try:
                callback(*args)
            except Exception as exc:
                self.root.report_callback_exception(type(exc), exc, exc.__traceback__)
        self.root.after(60, self.dispatch)

    def error(self, issue):
        self.status.set(str(issue))
        messagebox.showerror('方块控制台', str(issue), parent=self.root)

    def connect_dialog(self):
        if self.connection_dialog is not None and self.connection_dialog.winfo_exists():
            self.connection_dialog.lift()
            return
        dialog = tk.Toplevel(self.root)
        self.connection_dialog = dialog
        dialog.title('连接 Ubuntu 服务端代理')
        dialog.transient(self.root)
        dialog.configure(bg=BG)
        dialog.resizable(False, False)
        form = ttk.Frame(dialog, padding=20)
        form.pack(fill='both', expand=True)
        ttk.Label(form, text='连接 Ubuntu', font=('Microsoft YaHei UI', 15, 'bold')).grid(row=0, columnspan=2, sticky='w', pady=(0, 8))
        defaults = {}
        try:
            defaults = json.loads((DATA / 'connection.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            pass
        labels = [('host', 'Ubuntu 地址', ''), ('ssh_port', 'SSH 端口', '22'), ('user', 'Ubuntu 用户名', ''),
                  ('password', 'SSH 密码 / 私钥口令', ''), ('key', 'SSH 私钥（选填）', ''),
                  ('agent_port', 'Ubuntu 代理端口', str(self.local_port or 8765)), ('token', '访问密钥', '')]
        values = {key: tk.StringVar(value=defaults.get(key, fallback) if key not in ('token', 'password') else '') for key, _, fallback in labels}
        if self.local_port:
            values['agent_port'].set(self.local_port)
        advanced = ttk.LabelFrame(form, text='SSH 与代理端口', padding=8)
        advanced.grid(row=10, column=0, columnspan=3, sticky='ew', pady=7)
        for row, (key, title, _) in enumerate(labels, 1):
            if self.local_port and key not in ('agent_port', 'token'):
                continue
            group = advanced if key in ('ssh_port', 'key', 'agent_port') and not self.local_port else form
            entry = entry_row(group, row, title, values[key], '●' if key in ('token', 'password') else '')
            entry.configure(width=32)
            if key == 'host' or self.local_port and key == 'token':
                entry.focus_set()
            if key == 'key':
                def pick_key():
                    selected = filedialog.askopenfilename(parent=dialog, title='选择 OpenSSH 私钥')
                    if selected:
                        values['key'].set(selected)
                button(group, '选择…', pick_key).grid(row=row, column=2, padx=(6, 0))
        advanced.grid_remove()
        if not self.local_port:
            def toggle_advanced():
                if advanced.winfo_manager():
                    advanced.grid_remove()
                    advanced_button.configure(text='私钥与端口 ▸')
                else:
                    advanced.grid()
                    advanced_button.configure(text='收起私钥与端口 ▴')
            advanced_button = button(form, '私钥与端口 ▸', toggle_advanced)
            advanced_button.grid(row=8, column=0, columnspan=2, sticky='w', pady=(6, 2))
        hint = ('使用已建立的本机转发。' if self.local_port else
                '客户端自动建立 SSH 连接。首次连接时请核对主机指纹。\n访问密钥由 Ubuntu 上的 install.sh 生成。')
        feedback = tk.StringVar(value=hint)
        ttk.Label(form, textvariable=feedback, foreground=MUTED, wraplength=410).grid(row=11, columnspan=3, sticky='w', pady=(10, 9))
        alive = threading.Event()
        alive.set()

        def leave():
            alive.clear()
            dialog.destroy()

        def trust(hostname, kind, fingerprint):
            ready = threading.Event()
            approved = [False]

            def ask():
                try:
                    if alive.is_set():
                        approved[0] = messagebox.askyesno('验证 SSH 主机指纹', f'{hostname}\n{kind}\n{fingerprint}\n\n与 Ubuntu 上确认的指纹一致吗？', parent=dialog)
                finally:
                    ready.set()

            self.events.put((ask, ()))
            while alive.is_set() and not self.closed.is_set():
                if ready.wait(.2):
                    return approved[0]
            return False

        def submit():
            if connect_button.instate(['disabled']):
                return
            fields = {key: value.get().strip() for key, value in values.items()}
            try:
                port = int(fields['agent_port'])
                ssh_port = 22 if self.local_port else int(fields['ssh_port'])
                if not (0 < port <= 65535 and 0 < ssh_port <= 65535 and fields['token'] and
                        (self.local_port or fields['host'] and fields['user'])):
                    raise ValueError
            except ValueError:
                feedback.set('请填写地址、用户名、有效端口和访问密钥。')
                return
            fields['password'] = values['password'].get()
            connect_button.state(['disabled'])
            feedback.set('正在连接 Ubuntu…')

            def connect():
                result = Remote(port) if self.local_port else Remote.connect(
                    fields['host'], ssh_port, fields['user'], fields['password'], fields['key'], port, DATA / 'known_hosts', trust)
                try:
                    result.login(fields['token'])
                    servers = result.call('servers')['servers']
                    if not alive.is_set() or self.closed.is_set():
                        raise RemoteError('连接已取消。')
                except Exception:
                    result.close()
                    raise
                return result, servers

            def success(result):
                remote, servers = result
                if not alive.is_set():
                    remote.close()
                    return
                if self.remote:
                    self.remote.close()
                self.remote = remote
                self.host_title = fields['host'] if not self.local_port else '本机 SSH 转发'
                if not self.local_port:
                    try:
                        DATA.mkdir(parents=True, exist_ok=True)
                        saved = {key: fields[key] for key in ('host', 'ssh_port', 'user', 'key', 'agent_port')}
                        (DATA / 'connection.json').write_text(json.dumps(saved, ensure_ascii=False), encoding='utf-8')
                    except OSError:
                        pass
                self.status.set('已连接 · ' + (fields['host'] if not self.local_port else '本机转发'))
                self.set_servers(servers, reset=True)
                leave()

            def failure(issue):
                if alive.is_set():
                    feedback.set(f'连接失败 · {issue}')
                    connect_button.state(['!disabled'])

            self.background(connect, success, failure)

        connect_button = button(form, '连接', submit, True)
        connect_button.grid(row=12, column=0, sticky='w')
        button(form, '关闭', leave).grid(row=12, column=1, sticky='w')
        dialog.bind('<Return>', lambda _: submit())
        dialog.protocol('WM_DELETE_WINDOW', leave)
        dialog.update_idletasks()
        dialog.geometry(f'+{max(0, self.root.winfo_rootx() + (self.root.winfo_width()-dialog.winfo_reqwidth())//2)}+{max(0, self.root.winfo_rooty() + 60)}')

    def close(self):
        self.live.show(False)
        self.closed.set()
        if self.remote:
            self.remote.close()
        self.root.destroy()

    def disconnect(self):
        if self.remote:
            self.remote.close()
        self.remote = None
        self.status.set('已断开 Ubuntu 连接，服务器继续运行。')
        self.set_servers([], reset=True)

    def set_servers(self, servers, selected=None, reset=False):
        self.servers = servers
        self.selector.configure(values=[f'{server["title"]} · {server["id"][:6]}' for server in servers])
        choice = selected or (self.server if not reset else '')
        index = next((i for i, server in enumerate(servers) if server['id'] == choice), 0)
        if servers:
            self.selector.current(index)
            new_id = servers[index]['id']
        else:
            self.selector.set('')
            new_id = ''
        if reset or new_id != self.server:
            self.select(new_id)
        self.action_states()

    def refresh_servers(self):
        remote = self.remote
        if remote:
            self.background(lambda: remote.call('servers')['servers'],
                            lambda servers: self.set_servers(servers) if self.remote is remote else None)

    def select(self, identity):
        self.server = identity
        self.generation += 1
        self.stale = False
        self.check_busy = False
        self.suggestion = None
        self.suggest_command.state(['disabled'])
        self.check_text.configure(state='normal')
        self.check_text.delete('1.0', 'end')
        self.check_text.configure(state='disabled')
        self.check_summary.set('选择服务端后检查 Ubuntu 运行环境。')
        self.command.set('')
        self.command_history.clear()
        self.history_index = 0
        self.log_rows.clear()
        self.find_log.set('')
        self.severity.set('全部')
        self.workspace_visibility()
        self.cursor = 0
        self.config = {}
        self.config_loading = False
        self.state = {}
        self.history.clear()
        self.region = None
        self.map_data = {}
        self.map_request += 1
        self.map_pending = False
        self.polling = False
        self.current_busy = False
        self.dimension_ids = []
        self.dimensions.configure(values=[])
        self.dimensions.set('')
        self.map_summary.set('读取区块分布…' if identity else '请选择服务端')
        if not identity:
            self.live.show(False)
        self.log.configure(state='normal')
        self.log.delete('1.0', tk.END)
        self.log.configure(state='disabled')
        self.motd.delete('1.0', tk.END)
        for item in self.profile.values():
            item.set('')
        for kind, item in self.fields.values():
            item.set(False if kind is bool else '')
        self.icon_view.configure(image='', text='▦')
        self.icon_view.image = None
        self.eula_state.set('读取协议状态…' if identity else '请选择服务端')
        self.render_state()
        self.live.reset()
        self.draw_map()
        if identity:
            self.refresh_config()
            self.poll()
            if self.tabs.select() == str(self.world):
                self.map_mode_changed()
            elif self.tabs.select() == str(self.diagnostic):
                self.run_checks()

    def endpoint(self, action, identity=None):
        return f'servers/{identity or self.server}/{action}'

    def refresh_config(self, populate=True):
        remote, identity = self.remote, self.server
        generation = self.generation
        if not remote or not identity or self.config_loading:
            return
        self.config_loading = True

        def fetch():
            config = remote.call(self.endpoint('settings', identity))
            icon = None
            if config['icon']:
                try:
                    icon = remote.call(self.endpoint('icon', identity), binary=True)
                except RemoteError:
                    pass
            return config, icon

        def receive(result):
            if self.generation != generation:
                return
            self.config_loading = False
            config, raw = result
            self.config = config
            if populate:
                for key, variable in self.profile.items():
                    variable.set(config[key])
                for key, (_, variable) in self.fields.items():
                    variable.set(config['properties'].get(key, ''))
                self.motd.delete('1.0', tk.END)
                self.motd.insert('1.0', config['properties']['motd'])
            self.eula_state.set('已记录同意 Minecraft EULA。' if config['eula'] else '启动前需阅读并同意 Minecraft EULA。')
            icon = None
            if raw:
                try:
                    icon = tk.PhotoImage(data=base64.b64encode(raw)).subsample(2, 2)
                except tk.TclError:
                    pass
            self.icon_view.configure(image=icon if icon else '', text='' if icon else '▦')
            self.icon_view.image = icon
            self.render_state()

        def failed(issue):
            if self.generation == generation:
                self.config_loading = False
                self.error(issue)

        self.background(fetch, receive, failed)

    def action_states(self):
        phase = self.state.get('phase')
        live = bool(self.state.get('pid'))
        ready = bool(self.remote and self.server and not self.current_busy and not self.stale and self.state)
        config = bool(self.config)
        status = {
            'start': ready and config and not live and bool(self.config.get('command')),
            'stop': ready and phase in ('running', 'starting'),
            'setup': ready and not live and bool(self.config.get('setup')),
            'cancel-setup': ready and phase == 'installing',
            'command': ready and phase in ('running', 'starting'),
            'profile': ready and config,
            'properties': ready and config and not live,
            'icon': ready and config and not live,
            'remove-icon': ready and not live and bool(self.config.get('icon')),
            'eula': ready and config and not live and not self.config.get('eula'),
            'rule': ready and phase == 'running', 'query': ready and phase == 'running',
            'refresh': bool(self.remote), 'adopt': bool(self.remote), 'upload': bool(self.remote),
        }
        for key, control in self.action_buttons.items():
            control.state(['!disabled' if status[key] else 'disabled'])
        for key, visible in [('setup', bool(self.config.get('setup')) and phase != 'installing'), ('cancel-setup', phase == 'installing')]:
            control = self.action_buttons[key]
            if visible and not control.winfo_manager():
                control.pack(side='right', padx=(7, 0), before=self.headline)
            elif not visible:
                control.pack_forget()


    def poll_tick(self):
        self.poll()
        self.root.after(2000, self.poll_tick)

    def poll(self):
        remote, identity = self.remote, self.server
        generation = self.generation
        if self.polling or not remote or not identity:
            return
        self.polling = True
        path = self.endpoint(f'snapshot?pages=1&after={self.cursor}', identity)

        def receive(state):
            if self.generation != generation:
                return
            self.polling = False
            if state['cursor'] < self.cursor:
                self.cursor = 0
                self.log_rows.clear()
                self.log.configure(state='normal')
                self.log.delete('1.0', tk.END)
                self.log.configure(state='disabled')
            else:
                self.cursor = state['cursor']
            self.state = state
            if self.stale:
                self.status.set('连接已恢复，已刷新服务端状态。')
            self.stale = False
            self.history = [*self.history, state['resources']][-45:]
            self.append_logs(state['logs'])
            self.render_state()
            if state.get('hasMoreLogs'):
                self.root.after_idle(self.poll)

        def failed(issue):
            if self.generation == generation:
                self.polling = False
                self.stale = True
                self.detail.set('连接中断 · 正在重试')
                self.action_states()
                self.status.set(f'读取状态失败 · {issue}')

        self.background(lambda: remote.call(path), receive, failed)

    def append_logs(self, records):
        if not records:
            return
        self.log_rows.extend(records)
        self.write_logs(records)

    def filtered_logs(self, records):
        query, selection = self.find_log.get().casefold(), self.severity.get()
        for _, stamp, source, line in records:
            tag = source
            if source == 'server':
                if re.search(r'\b(ERROR|FATAL|SEVERE)\b', line, re.I):
                    tag = 'error'
                elif re.search(r'\bWARN(?:ING)?\b', line, re.I):
                    tag = 'warn'
            if selection == '警告与错误' and tag not in ('warn', 'error'):
                continue
            if selection == '管理与指令' and source not in ('panel', 'command'):
                continue
            if query and query not in line.casefold():
                continue
            parsed = datetime.fromtimestamp(stamp).strftime('%H:%M:%S')
            prefix = '› ' if source == 'command' else '[管理] ' if source == 'panel' else ''
            yield f'{parsed} {prefix}{line}\n', tag

    def rebuild_logs(self):
        self.log.configure(state='normal')
        self.log.delete('1.0', 'end')
        self.write_logs(self.log_rows)

    def export_logs(self):
        text = self.log.get('1.0', 'end-1c')
        if not text.strip():
            return self.status.set('当前筛选没有可导出的日志。')
        path = filedialog.asksaveasfilename(parent=self.root, defaultextension='.log', initialfile='minecraft-console.log')
        if path:
            try:
                Path(path).write_text(text, encoding='utf-8')
                self.status.set(f'日志已保存到 {path}')
            except OSError as exc:
                self.error(exc)

    def write_logs(self, records):
        self.log.configure(state='normal')
        for line, tag in self.filtered_logs(records):
            self.log.insert(tk.END, line, tag)
        rows = int(self.log.index('end-1c').split('.')[0])
        if rows > 1200:
            self.log.delete('1.0', f'{rows - 1150}.0')
        self.log.configure(state='disabled')
        if self.autoscroll.get():
            self.log.see(tk.END)

    def render_state(self):
        state = self.state
        title = self.config.get('title') or state.get('title') or next((s['title'] for s in self.servers if s['id'] == self.server), '')
        name = PHASE.get(state.get('phase'), '读取状态')
        resources = state.get('resources', {})
        players = state.get('players') or {}
        version = players.get('version') or ''
        self.detail.set('  ·  '.join(filter(None, (title, name, version))) if title else '请选择服务端')
        mem, disk = resources.get('memoryUsed'), resources.get('diskUsed')
        mt, dt = resources.get('memoryTotal'), resources.get('diskTotal')
        online = players.get('online')
        displays = {'cpu': (percent(resources.get('cpu')), f'{resources.get("cores")} 个逻辑核心' if resources.get('cores') else '等待采样'),
                    'memory': (percent(proportion(mem, mt)), f'{capacity(mem)} / {capacity(mt)}'),
                    'disk': (percent(proportion(disk, dt)), f'{capacity(disk)} / {capacity(dt)}'),
                    'players': (f'{online} / {players.get("max", "—")}' if online is not None else '—', '来自游戏状态' if players else '暂无在线数据')}
        for key, (headline, caption) in displays.items():
            self.metrics[key][0].set(headline)
            self.metrics[key][1].set(caption)
        uptime = ''
        if state.get('pid') and state.get('startedAt'):
            minutes = max(0, int((time.time() - state['startedAt']) / 60))
            uptime = f'     在线时长  {minutes // 60} 小时 {minutes % 60} 分钟'
        self.process_info.set(f'进程 CPU  {percent(resources.get("processCpu"))}     驻留内存  {capacity(resources.get("processRss"))}     PID  {state.get("pid") or "—"}{uptime}')
        self.player_names.set('、'.join(players.get('names', [])) or ('当前无人在线' if online == 0 else '暂无玩家名称'))
        spawn = state.get('spawn') or {}
        completed = spawn.get('complete')
        self.spawn_bar['value'] = 100 if completed else spawn.get('percent') or 0
        progress = '加载完成' if completed else f'{spawn["percent"]}%' if spawn.get('percent') is not None else '等待服务端日志'
        self.spawn_label.set(f'出生区  ·  {progress}' + (f'  ·  {spawn["dimension"]}' if spawn.get('dimension') else ''))
        states = {'active': '生成中', 'finished': '已完成', 'paused': '已暂停', 'cancelled': '已取消'}
        tasks = []
        for task in state.get('pregen', []):
            suffix = f' {task["percent"]}%' if task.get('percent') is not None else ''
            tasks.append(f'{task["dimension"]}  {states.get(task["state"], task["state"])}{suffix}')
        self.chunky_label.set('区块预生成  ·  ' + (' / '.join(tasks) if tasks else '暂无 Chunky 任务日志'))
        value = state.get('rules', {}).get(self.rule.get())
        self.rule_result.set(f'服务端返回  {value}' if value is not None else '')
        self.draw_graph()
        self.action_states()

    def draw_graph(self):
        graph = self.graph
        width, height = graph.winfo_width(), graph.winfo_height()
        graph.delete('all')
        for tick in (0, 25, 50, 75, 100):
            y = 10 + (100 - tick) / 100 * max(5, height - 20)
            graph.create_line(36, y, width - 8, y, fill='#e0eae2')
            graph.create_text(28, y, anchor='e', text=f'{tick}%', fill=MUTED, font=('Consolas', 8))
        lines = [('#2b8b5c', [row.get('cpu') for row in self.history]),
                 ('#4778bd', [proportion(row.get('memoryUsed'), row.get('memoryTotal')) for row in self.history])]
        end = self.history[-1]['time'] if self.history else 0
        for color, values in lines:
            previous = None
            for index, value in enumerate(values):
                if value is None:
                    previous = None
                    continue
                age = end - self.history[index]['time']
                if age > 90:
                    previous = None
                    continue
                x = 36 + (1 - max(0, age) / 90) * max(10, width - 46)
                y = 10 + (100 - min(100, max(0, value))) / 100 * max(5, height - 20)
                if previous:
                    graph.create_line(*previous, x, y, fill=color, width=2)
                else:
                    graph.create_oval(x-1, y-1, x+1, y+1, fill=color, outline=color)
                previous = (x, y)

    def server_action(self, action, payload, complete=None):
        remote, identity = self.remote, self.server
        generation = self.generation
        if not remote or not identity or self.current_busy:
            return
        self.current_busy = True
        self.action_states()

        def received(result):
            if self.generation == generation:
                self.current_busy = False
                self.action_states()
                if complete:
                    complete(result)
                self.poll()

        def failed(issue):
            if self.generation == generation:
                self.current_busy = False
                self.action_states()
                self.error(issue)

        self.background(lambda: remote.call(self.endpoint(action, identity), payload), received, failed)

    def send_command(self):
        line = self.command.get().strip()
        if line and not self.action_buttons['command'].instate(['disabled']):
            def done(_):
                if not self.command_history or self.command_history[-1] != line:
                    self.command_history = [*self.command_history, line][-50:]
                self.history_index = len(self.command_history)
                if self.command.get().strip() == line:
                    self.command.set('')
                self.command_entry.focus_set()
            self.server_action('command', {'command': line}, done)

    def recall_command(self, direction):
        self.history_index = max(0, min(len(self.command_history), self.history_index + direction))
        self.command.set(self.command_history[self.history_index] if self.history_index < len(self.command_history) else '')
        self.command_entry.icursor('end')
        return 'break'

    def save_profile(self):
        values = {key: self.profile[key].get().strip() for key in ('title', 'command', 'setup')}

        def done(result):
            self.config.update(values)
            self.servers = [result if row['id'] == result['id'] else row for row in self.servers]
            self.set_servers(self.servers)
            self.status.set('实例信息已保存。')
            self.render_state()

        self.server_action('profile', values, done)

    def save_properties(self):
        values = {'motd': self.motd.get('1.0', 'end-1c')}
        try:
            for key, (kind, value) in self.fields.items():
                values[key] = int(value.get()) if kind is int else value.get()
        except ValueError:
            return self.error('端口、人数和距离需要输入整数。')
        values = {key: value for key, value in values.items() if value != self.config['properties'].get(key)}
        if not values:
            return self.status.set('服务器属性没有变化。')

        def done(_):
            self.config['properties'].update(values)
            self.status.set('服务器属性已保存，下次启动时生效。')

        self.server_action('properties', {'values': values}, done)

    def eula(self):
        if messagebox.askyesno('Minecraft EULA', '你已阅读并同意 https://aka.ms/MinecraftEULA 上的条款吗？', parent=self.root):
            self.server_action('eula', {'accepted': True}, lambda _: self.refresh_config(populate=False))

    def icon(self):
        path = filedialog.askopenfilename(title='选择 64 × 64 PNG 图标', filetypes=[('PNG 图像', '*.png')], parent=self.root)
        if path:
            try:
                with open(path, 'rb') as file:
                    data = file.read(256 * 1024 + 1)
                if len(data) > 256 * 1024:
                    raise RemoteError('图标必须小于 256 KiB。')
            except (OSError, RemoteError) as exc:
                return self.error(exc)
            self.server_action('icon', {'data': base64.b64encode(data).decode()}, lambda _: self.refresh_config(populate=False))

    def remove_icon(self):
        self.server_action('icon', {'remove': True}, lambda _: self.refresh_config(populate=False))

    def rule_changed(self):
        integer = self.rule.get() in RULES[-2:]
        self.rule_entry.configure(state='normal' if integer else 'readonly')
        self.rule_value.set('0' if integer else 'true')
        self.render_state()

    def apply_rule(self, modify):
        body = {'name': self.rule.get()}
        if modify:
            try:
                body['value'] = int(self.rule_value.get()) if body['name'] in RULES[-2:] else self.rule_value.get() == 'true'
            except ValueError:
                return self.error('这条规则需要整数。')
        self.server_action('rule', body, lambda _: self.rule_result.set('已发送，等待服务端返回。'))

    def map_mode_changed(self):
        live = self.map_mode.get() == 'live'
        self.live.frame.pack_forget()
        self.saved.pack_forget()
        (self.live.frame if live else self.saved).pack(fill='both', expand=True)
        self.live.show(live and bool(self.server) and self.tabs.select() == str(self.world))
        if not live:
            self.refresh_map()

    def tab_changed(self, _):
        self.completion.hide()
        self.live.show(self.map_mode.get() == 'live' and bool(self.server) and self.tabs.select() == str(self.world))
        if self.tabs.select() == str(self.console):
            self.command_entry.focus_set()
        self.highlight_nav()
        if self.tabs.select() == str(self.world) and self.map_mode.get() == 'saved':
            self.refresh_map()
        elif self.tabs.select() == str(self.diagnostic):
            self.run_checks()

    def map_tick(self):
        if self.tabs.select() == str(self.world) and self.map_mode.get() == 'saved' and not self.map_pending:
            self.refresh_map()
        self.root.after(15000, self.map_tick)

    def refresh_map(self):
        remote, identity = self.remote, self.server
        if not remote or not identity:
            return
        self.map_request += 1
        request = self.map_request
        self.map_pending = True
        index = self.dimensions.current()
        params = {}
        if 0 <= index < len(self.dimension_ids):
            params['dimension'] = self.dimension_ids[index]
        if self.region:
            params['x'], params['z'] = self.region

        def receive(data):
            if request != self.map_request:
                return
            self.map_pending = False
            self.map_data = data
            self.dimension_ids = [row['id'] for row in data['dimensions']]
            self.dimensions.configure(values=[row['label'] for row in data['dimensions']])
            if data['active'] in self.dimension_ids:
                self.dimensions.current(self.dimension_ids.index(data['active']))
            else:
                self.dimensions.set('')
            info = f'世界 {data["world"]} · '
            info += f'{data["chunkCount"]:,} 个已保存区块 / {data["regionCount"]:,} 个区域' if data.get('active') else '暂无区块文件'
            if data.get('truncated'):
                info += ' · 显示最近 12,000 个区域'
            if data.get('unreadable'):
                info += f' · {data["unreadable"]} 个区域暂不可读'
            self.map_summary.set(info)
            self.draw_map()

        def failed(issue):
            if request == self.map_request:
                self.map_pending = False
                self.map_summary.set(f'地图读取失败 · {issue}')

        self.background(lambda: remote.call(self.endpoint('map?' + urlencode(params), identity)), receive, failed)

    def dimension_changed(self, _):
        self.region = None
        self.refresh_map()

    def back_to_regions(self):
        self.region = None
        self.draw_map()

    def go_to_region(self):
        try:
            self.set_region(int(self.x.get()), int(self.z.get()))
        except ValueError:
            self.error('请输入有效的区域坐标。')

    def set_region(self, x, z):
        if self.dimension_ids:
            self.region = (x, z)
            self.x.set(x)
            self.z.set(z)
            self.refresh_map()

    def map_caption(self):
        if not self.region:
            return '点击区域查看已保存的区块。区域越亮，已保存区块越多。'
        row = self.map_data.get('chunks') or {}
        if (row.get('x'), row.get('z')) != self.region:
            return f'正在读取区域 {self.region}'
        return f'区域 {self.region} · {len(row["cells"])} / 1024 个区块'

    def region_clicked(self, event):
        coords = self.hit_region(event)
        if coords:
            self.set_region(*coords[:2])

    def region_hover(self, event):
        coords = self.hit_region(event)
        self.map_canvas.configure(cursor='hand2' if coords else '')
        self.map_hint.set(f'区域 ({coords[0]}, {coords[1]}) · {coords[2]} 个区块' if coords else self.map_caption())

    def hit_region(self, event):
        return next(((x, z, count) for x, z, count, px, py, size in self.region_hits
                     if px <= event.x < px + size and py <= event.y < py + size), None)

    def draw_map(self):
        canvas = self.map_canvas
        width, height = canvas.winfo_width(), canvas.winfo_height()
        canvas.delete('all')
        self.region_hits.clear()
        self.map_hint.set(self.map_caption())
        if min(width, height) < 40:
            return
        for x in range(12, width, 22):
            canvas.create_line(x, 0, x, height, fill='#21372c')
        for y in range(12, height, 22):
            canvas.create_line(0, y, width, y, fill='#21372c')
        data = self.map_data
        if not data.get('active'):
            canvas.create_text(width / 2, height / 2, text='暂无可显示的世界区块', fill='#b9d0c0')
            return
        if self.region:
            row = data.get('chunks') or {}
            if (row.get('x'), row.get('z')) != self.region:
                canvas.create_text(width / 2, height / 2, text='读取区块…', fill=WHITE)
                return
            cells = set(row['cells'])
            step = max(1, (min(width, height) - 30) // 32)
            left, top = (width - 32 * step) / 2, (height - 32 * step) / 2
            for index in range(1024):
                x, z = left + index % 32 * step, top + index // 32 * step
                canvas.create_rectangle(x, z, x + step - 1, z + step - 1, outline='', fill='#65c78d' if index in cells else '#314d3e')
            return
        regions = data['regions']
        if not regions:
            return
        min_x, max_x = min(row[0] for row in regions), max(row[0] for row in regions)
        min_z, max_z = min(row[1] for row in regions), max(row[1] for row in regions)
        step = min(34, (width - 45) / (max_x - min_x + 1), (height - 34) / (max_z - min_z + 1))
        left = (width - step * (max_x - min_x + 1)) / 2
        top = (height - step * (max_z - min_z + 1)) / 2
        for x, z, count in regions:
            px, py = left + (x - min_x) * step, top + (z - min_z) * step
            tint = (count / 1024) ** .5
            color = f'#{int(34+68*tint):02x}{int(83+124*tint):02x}{int(56+84*tint):02x}'
            size = max(1, step - min(2, step / 6))
            canvas.create_rectangle(px, py, px + size, py + size, outline='', fill=color)
            self.region_hits.append((x, z, count, px, py, step))

    def add_dialog(self, upload):
        remote = self.remote
        if not remote:
            return
        dialog = tk.Toplevel(self.root)
        dialog.title('上传服务端包' if upload else '注册已有服务端')
        dialog.transient(self.root)
        dialog.configure(bg=BG)
        dialog.grab_set()
        form = ttk.Frame(dialog, padding=17)
        form.pack(fill='both', expand=True)
        title, source = tk.StringVar(), tk.StringVar()
        entry_row(form, 0, '面板标题', title).configure(width=38)
        entry_row(form, 1, '服务端压缩包' if upload else 'Ubuntu 绝对目录', source).configure(width=38)
        if upload:
            def pick():
                file = filedialog.askopenfilename(parent=dialog, filetypes=[('服务端压缩包', '*.zip *.tar *.tar.gz *.tgz'), ('所有文件', '*')])
                if file:
                    source.set(file)
                    if not title.get():
                        title.set(Path(file).name.removesuffix('.gz').rsplit('.', 1)[0][:100])
            button(form, '选择文件…', pick).grid(row=1, column=2, padx=(6, 0))
        info = tk.StringVar(value='支持 ZIP、TAR、TAR.GZ、TGZ。' if upload else '请先用原启动方式正常关闭该服务端。')
        ttk.Label(form, textvariable=info, wraplength=460).grid(row=2, columnspan=3, sticky='w', pady=5)
        bar = ttk.Progressbar(form, maximum=100)
        bar.grid(row=3, columnspan=3, sticky='ew', pady=(3, 8))
        cancel = threading.Event()
        running = False
        finishing = False

        def close_dialog():
            if finishing:
                return
            if running:
                cancel.set()
                info.set('正在取消上传…')
            else:
                dialog.destroy()

        def progress(value):
            nonlocal finishing
            if not dialog.winfo_exists() or cancel.is_set():
                return
            bar['value'] = value
            finishing = value == 100
            info.set('Ubuntu 正在解包并创建实例…' if finishing else f'正在上传 {value}%')
            if finishing:
                close_button.state(['disabled'])

        def submit():
            nonlocal running, finishing
            label, item = title.get().strip(), source.get().strip()
            if not label or not item:
                info.set('请填写面板标题并选择文件或填写目录。')
                return
            running = True
            finishing = not upload
            cancel.clear()
            submit_button.state(['disabled'])
            if finishing:
                close_button.state(['disabled'])
            info.set('正在准备上传…' if upload else '正在注册实例…')

            def task():
                if upload:
                    return remote.upload(Path(item), label, cancel, lambda value: self.events.put((progress, (value,))))
                return remote.call('servers/adopt', {'title': label, 'path': item})

            def done(result):
                if dialog.winfo_exists():
                    dialog.destroy()
                if self.remote is remote:
                    existing = [row for row in self.servers if row['id'] != result['id']]
                    self.set_servers([*existing, result], result['id'])
                    self.status.set('服务端已添加。可检查启动方式和 EULA 状态。')
                    self.tabs.select(self.settings)

            def failed(issue):
                nonlocal running, finishing
                if dialog.winfo_exists():
                    running = finishing = False
                    info.set(str(issue))
                    submit_button.state(['!disabled'])
                    close_button.state(['!disabled'])

            self.background(task, done, failed)

        submit_button = button(form, '上传并创建' if upload else '注册服务端', submit, True)
        submit_button.grid(row=4, column=0, sticky='w')
        close_button = button(form, '关闭 / 取消', close_dialog)
        close_button.grid(row=4, column=1, sticky='w', padx=7)
        dialog.protocol('WM_DELETE_WINDOW', close_dialog)


def main():
    parser = argparse.ArgumentParser(description='方块控制台 Windows 客户端')
    parser.add_argument('--local-port', type=int, help='使用已建立的 127.0.0.1 SSH 转发端口')
    args = parser.parse_args()
    if os.name == 'nt':
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            ctypes.windll.user32.SetProcessDPIAware()
    root = tk.Tk()
    Desktop(root, args.local_port)
    root.mainloop()


if __name__ == '__main__':
    main()
