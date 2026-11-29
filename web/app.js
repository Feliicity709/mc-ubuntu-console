'use strict';

const $ = (id) => document.getElementById(id);
const phaseNames = {stopped: '已停止', starting: '正在启动', running: '运行中', stopping: '正在停止', installing: '正在安装', failed: '异常退出'};
const viewNames = {overview: '运行概览', console: '实时控制台', world: '世界地图', settings: '服务端设置'};
const state = {servers: [], id: '', view: 'overview', cursor: 0, logs: [], history: [], config: null,
  snap: null, map: null, dimension: '', region: null, picking: [], hover: null, mode: 'upload'};
const number = new Intl.NumberFormat('zh-CN');
const time = new Intl.DateTimeFormat('zh-CN', {hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false});

class RequestError extends Error {
  constructor(message, status) {
    super(message);
    this.status = status;
  }
}

async function api(path, body) {
  const response = await fetch(`/api/${path}`, body === undefined ? {} : {
    method: 'POST', headers: {'Content-Type': 'application/json', 'X-MC-Console': '1'}, body: JSON.stringify(body),
  });
  const result = await response.json();
  if (!response.ok) throw new RequestError(result.error || '请求失败。', response.status);
  return result;
}

function endpoint(action, id = state.id) {
  return `servers/${id}/${action}`;
}

function make(tag, text, cls) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  if (cls) element.className = cls;
  return element;
}

let notification;
function toast(message, error = false) {
  $('toast').textContent = message;
  $('toast').classList.toggle('error-toast', error);
  $('toast').hidden = false;
  clearTimeout(notification);
  notification = setTimeout(() => { $('toast').hidden = true; }, error ? 7000 : 3400);
}

function displayError(error) {
  if (error.status === 401) loggedOut();
  else toast(error.message || '连接面板失败，请检查 SSH 隧道。', true);
}

async function onClick(button, task) {
  if (button.dataset.busy) return;
  button.dataset.busy = '1';
  button.disabled = true;
  try {
    await task();
  } catch (error) {
    displayError(error);
  } finally {
    delete button.dataset.busy;
    button.disabled = false;
    updateActions();
  }
}

function loggedOut() {
  $('app').hidden = true;
  if ($('deployment').open) $('deployment').close();
  $('login').hidden = false;
  $('token').focus();
  state.id = '';
}

async function connect() {
  state.servers = (await api('servers')).servers;
  $('login').hidden = true;
  $('app').hidden = false;
  const saved = localStorage.getItem('mc-console-server');
  selectServer(state.servers.some((server) => server.id === saved) ? saved : state.servers[0]?.id || '');
}

function renderServers() {
  const options = state.servers.map((server) => new Option(server.title, server.id));
  $('server-select').replaceChildren(...(options.length ? options : [new Option('暂无服务端', '')]));
  $('server-select').disabled = !options.length;
  $('server-select').value = state.id;
  $('empty').hidden = Boolean(state.id);
  $('selected').hidden = !state.id;
  for (const button of $('nav').querySelectorAll('button')) button.disabled = !state.id;
}

function selectServer(id) {
  state.id = id;
  state.cursor = 0;
  state.logs = [];
  state.history = [];
  state.snap = null;
  state.config = null;
  state.map = null;
  state.region = null;
  state.dimension = '';
  state.hover = null;
  renderServers();
  openView('overview');
  $('instance-title').textContent = state.servers.find((server) => server.id === id)?.title || '';
  applyIcon(false);
  renderSnapshot();
  if (id) {
    localStorage.setItem('mc-console-server', id);
    loadConfig(id).catch(displayError);
    poll();
  }
}

function openView(view) {
  const previous = state.view;
  state.view = view;
  for (const key of Object.keys(viewNames)) $(`view-${key}`).hidden = view !== key;
  for (const button of $('nav').querySelectorAll('button')) {
    if (button.dataset.view === view) button.setAttribute('aria-current', 'page');
    else button.removeAttribute('aria-current');
  }
  $('breadcrumb').textContent = `服务端 / ${viewNames[view]}`;
  if (previous !== view) window.scrollTo(0, 0);
  if (!state.id) return;
  if (view === 'world') {
    drawMap();
    refreshMap();
  } else if (view === 'settings' && !state.config) {
    loadConfig(state.id).catch(displayError);
  }
  renderSnapshot();
}

function bytes(value) {
  if (value == null) return '—';
  if (value >= 1024 ** 3) return `${(value / 1024 ** 3).toFixed(1)} GiB`;
  return `${(value / 1024 ** 2).toFixed(0)} MiB`;
}

function percent(value) {
  return value == null ? '—' : `${value.toFixed(1)}%`;
}

function elapsed(value) {
  if (!value) return '—';
  const minutes = Math.max(0, Math.floor((Date.now() / 1000 - value) / 60));
  if (minutes >= 60) return `${Math.floor(minutes / 60)} 小时 ${minutes % 60} 分钟`;
  return minutes ? `${minutes} 分钟` : '不到 1 分钟';
}

function ratio(used, total) {
  return used == null || !total ? null : used / total * 100;
}

function meter(id, value, indeterminate = false) {
  if (indeterminate) $(id).removeAttribute('value');
  else $(id).value = value ?? 0;
}

function setDisabled(id, disabled) {
  $(id).disabled = disabled || Boolean($(id).dataset.busy);
}

function updateActions() {
  const current = state.snap;
  const active = Boolean(current?.pid);
  const running = current?.phase === 'running' || current?.phase === 'starting';
  $('setup-button').hidden = !state.config?.setup || current?.phase === 'installing';
  $('cancel-setup').hidden = current?.phase !== 'installing';
  setDisabled('setup-button', active);
  setDisabled('start', active || !state.config?.command);
  $('start').title = state.config?.command ? '' : '请在服务端设置中填写启动命令';
  setDisabled('stop', !running);
  for (const id of ['command', 'send-command', 'query-rule', 'set-rule']) setDisabled(id, !running);
  for (const id of ['save-properties', 'save-icon', 'save-eula']) setDisabled(id, active || !state.config);
  setDisabled('remove-icon', active || !state.config?.icon);
}

function renderSnapshot() {
  const s = state.snap;
  const r = s?.resources ?? {};
  const p = s?.players;
  const phase = s?.phase || 'stopped';
  $('instance-title').textContent = state.config?.title || s?.title || state.servers.find((server) => server.id === state.id)?.title || '';
  $('phase').dataset.phase = phase;
  $('phase').lastElementChild.textContent = s ? phaseNames[phase] : '读取状态';
  $('version').textContent = p?.version || '';
  $('cpu').textContent = percent(r.cpu);
  $('cpu-note').textContent = r.cores ? `${r.cores} 个逻辑核心` : '等待采样';
  $('memory').textContent = percent(ratio(r.memoryUsed, r.memoryTotal));
  $('memory-note').textContent = r.memoryTotal ? `${bytes(r.memoryUsed)} / ${bytes(r.memoryTotal)}` : '等待采样';
  $('disk').textContent = percent(ratio(r.diskUsed, r.diskTotal));
  $('disk-note').textContent = r.diskTotal ? `${bytes(r.diskUsed)} / ${bytes(r.diskTotal)}` : '等待采样';
  meter('disk-meter', ratio(r.diskUsed, r.diskTotal));
  $('players').textContent = p?.online == null ? '—' : `${p.online} / ${p.max ?? '—'}`;
  $('player-note').textContent = p ? '来自游戏服务器' : s?.pid ? '等待服务端状态响应' : '服务器已停止';
  meter('players-meter', ratio(p?.online, p?.max));
  $('process-cpu').textContent = percent(r.processCpu);
  $('process-ram').textContent = bytes(r.processRss);
  $('uptime').textContent = s?.pid ? elapsed(s.startedAt) : '—';
  $('list-source').textContent = p?.source === 'status' ? '游戏状态响应提供的样本' : '服务端提供的玩家名称';
  $('player-list').replaceChildren(...(p?.names?.length ? p.names.map((name) => make('span', name, 'player')) : [
    make('span', p?.online === 0 ? '当前无人在线' : '暂无可用的玩家名称', 'muted'),
  ]));
  const logs = state.logs.map(([_, timestamp, kind, line]) => `[${time.format(new Date(timestamp * 1000))}] ${kind === 'command' ? '› ' : kind === 'panel' ? '[面板] ' : ''}${line}`);
  $('recent').textContent = logs.slice(-12).join('\n') || '等待服务端日志。';
  const terminal = $('terminal');
  const scroll = terminal.scrollTop;
  const output = logs.join('\n') || '等待服务端日志。';
  if (terminal.textContent !== output) terminal.textContent = output;
  if (state.view === 'console') terminal.scrollTop = $('autoscroll').checked ? terminal.scrollHeight : scroll;
  const spawn = s?.spawn;
  $('spawn-text').textContent = spawn?.complete ? '服务端已完成出生区准备' : spawn?.dimension || '等待服务端输出加载进度';
  $('spawn-value').textContent = spawn?.complete ? '完成' : spawn?.percent != null ? `${spawn.percent}%` : '—';
  meter('spawn-meter', spawn?.complete ? 100 : spawn?.percent, phase === 'starting' && spawn?.percent == null);
  const pregen = s?.pregen ?? [];
  $('pregen').replaceChildren(...(pregen.length ? pregen.map((row) => {
    const item = make('div', undefined, 'pregen-row');
    const labels = {active: '生成中', finished: '已完成', paused: '已暂停', cancelled: '已取消'};
    const progress = make('progress');
    progress.max = 100;
    if (row.percent != null) progress.value = row.percent;
    item.append(make('span', row.dimension), make('strong', `${labels[row.state]}${row.percent == null ? '' : ` · ${row.percent}%`}`), progress);
    if (row.chunks != null) item.append(make('small', `${number.format(row.chunks)} 个已处理区块`));
    return item;
  }) : [make('span', '暂无预生成任务日志', 'muted')]));
  const rule = s?.rules?.[$('rule-name').value];
  $('rule-result').textContent = rule == null ? '' : `控制台返回 ${rule}`;
  updateActions();
  if (state.view === 'overview') drawTrends();
}

let polling = false;
let pollAgain = false;
let connectionLost = false;
async function poll() {
  if (!state.id) return;
  if (polling) {
    pollAgain = true;
    return;
  }
  const id = state.id;
  polling = true;
  try {
    const snap = await api(endpoint(`snapshot?after=${state.cursor}`, id));
    if (state.id !== id) return;
    if (snap.cursor < state.cursor) state.logs = [];
    state.snap = snap;
    state.cursor = snap.cursor;
    state.logs = [...state.logs, ...snap.logs].slice(-1000);
    state.history = [...state.history, snap.resources].slice(-45);
    renderSnapshot();
    if (connectionLost) toast('已恢复与面板的连接。');
    connectionLost = false;
  } catch (error) {
    if (state.id === id && (!connectionLost || error.status === 401)) displayError(error);
    connectionLost = true;
  } finally {
    polling = false;
    if (pollAgain) {
      pollAgain = false;
      poll();
    }
  }
}

function canvas(id) {
  const element = $(id);
  const {width, height} = element.getBoundingClientRect();
  if (!width || !height) return null;
  const dpr = Math.min(2, window.devicePixelRatio || 1);
  element.width = Math.floor(width * dpr);
  element.height = Math.floor(height * dpr);
  const ctx = element.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  return {ctx, width, height};
}

function drawTrends() {
  for (const [id, color, values] of [
    ['cpu-chart', '#217852', state.history.map((r) => r.cpu)],
    ['memory-chart', '#406cb4', state.history.map((r) => ratio(r.memoryUsed, r.memoryTotal))],
  ]) {
    const plot = canvas(id);
    if (!plot) continue;
    const {ctx, width, height} = plot;
    ctx.strokeStyle = '#e7ebe6';
    ctx.beginPath();
    ctx.moveTo(0, height - 1);
    ctx.lineTo(width, height - 1);
    ctx.stroke();
    ctx.beginPath();
    let started = false;
    for (const [index, value] of values.entries()) {
      if (value == null) {
        started = false;
        continue;
      }
      const x = width * (44 - (values.length - 1 - index)) / 44;
      const y = height - 3 - Math.max(0, Math.min(100, value)) / 100 * (height - 6);
      if (started) ctx.lineTo(x, y);
      else ctx.moveTo(Math.max(0, x - 1), y);
      ctx.lineTo(x, y);
      started = true;
    }
    ctx.lineWidth = 2;
    ctx.strokeStyle = color;
    ctx.stroke();
  }
}

const fields = [
  ['motd', '游戏列表标题（MOTD）', 'textarea'], ['server-port', '游戏端口', 'number', 1, 65535],
  ['max-players', '最大在线人数', 'number', 1, 10000], ['view-distance', '视距（区块）', 'number', 2, 32],
  ['simulation-distance', '模拟距离（区块）', 'number', 2, 32], ['spawn-protection', '出生点保护半径', 'number', 0, 100000],
  ['difficulty', '难度', 'select', {peaceful: '和平', easy: '简单', normal: '普通', hard: '困难'}],
  ['gamemode', '游戏模式', 'select', {survival: '生存', creative: '创造', adventure: '冒险', spectator: '旁观'}],
  ['online-mode', '正版验证', 'checkbox'], ['white-list', '启用白名单', 'checkbox'], ['pvp', '玩家对战', 'checkbox'],
  ['allow-flight', '允许飞行', 'checkbox'], ['hardcore', '极限模式', 'checkbox'],
  ['enable-command-block', '启用命令方块', 'checkbox'], ['enable-status', '公开状态查询', 'checkbox'],
];

const rules = {
  keepInventory: '死亡保留物品', doDaylightCycle: '昼夜循环', doWeatherCycle: '天气循环', doMobSpawning: '生物自然生成',
  mobGriefing: '生物修改方块', doFireTick: '火焰蔓延', doInsomnia: '幻翼生成', doImmediateRespawn: '立即重生',
  randomTickSpeed: '随机刻速度', playersSleepingPercentage: '跳过夜晚所需睡觉比例',
};

function applyIcon(visible) {
  for (const id of ['hero-icon', 'settings-icon']) {
    const element = $(id);
    element.hidden = !visible;
    if (visible) element.src = `/api/${endpoint('icon')}?updated=${Date.now()}`;
    else element.removeAttribute('src');
  }
}

async function loadConfig(id) {
  const config = await api(endpoint('settings', id));
  if (state.id !== id) return;
  state.config = config;
  applyIcon(config.icon);
  $('title').value = config.title;
  $('path').value = config.path;
  $('launch').value = config.command;
  $('setup').value = config.setup;
  $('eula-state').textContent = config.eula ? '已记录同意 Minecraft EULA。' : '启动前需要记录 EULA 同意。';
  $('eula-check').hidden = config.eula;
  $('save-eula').hidden = config.eula;
  $('eula-accepted').checked = false;
  $('eula-accepted').required = !config.eula;
  $('icon-file').value = '';
  $('properties').replaceChildren(...fields.map(([key, name, type, min, max]) => {
    const wrapper = make('label', name, type === 'textarea' ? 'full' : undefined);
    const input = make(type === 'textarea' || type === 'select' ? type : 'input');
    input.name = key;
    if (type === 'select') {
      for (const [value, label] of Object.entries(min)) input.add(new Option(label, value));
      if (!Object.hasOwn(min, config.properties[key])) input.add(new Option(config.properties[key], config.properties[key]));
    } else if (type === 'textarea') {
      input.rows = 2;
      input.maxLength = 500;
    } else {
      input.type = type;
      if (type === 'number') Object.assign(input, {min, max, required: true});
    }
    if (type === 'checkbox') {
      input.checked = config.properties[key];
      wrapper.className = 'check-field';
      wrapper.prepend(input);
    } else {
      input.value = config.properties[key];
      wrapper.append(input);
    }
    return wrapper;
  }));
  updateActions();
}

function syncRule() {
  const integer = ['randomTickSpeed', 'playersSleepingPercentage'].includes($('rule-name').value);
  $('rule-int').hidden = !integer;
  $('rule-int').required = integer;
  $('rule-bool').hidden = integer;
  renderSnapshot();
}

let mapRequest = 0;
let lastMap = 0;
async function refreshMap() {
  if (state.view !== 'world' || !state.id) return;
  const request = ++mapRequest;
  const id = state.id;
  lastMap = Date.now();
  const params = new URLSearchParams();
  if (state.dimension) params.set('dimension', state.dimension);
  if (state.region) {
    params.set('x', state.region.x);
    params.set('z', state.region.z);
  }
  try {
    const map = await api(endpoint(`map?${params}`, id));
    if (state.id !== id || request !== mapRequest) return;
    state.map = map;
    state.dimension = map.active || '';
    $('dimension').replaceChildren(...(map.dimensions.length ? map.dimensions.map((row) => new Option(row.label, row.id)) : [new Option('暂无维度', '')]));
    $('dimension').value = state.dimension;
    $('dimension').disabled = !state.dimension;
    const summary = [`世界 ${map.world}`];
    if (map.active) summary.push(`${number.format(map.chunkCount)} 个已保存区块`, `${number.format(map.regionCount)} 个区域`);
    else summary.push('暂无区块文件');
    if (map.unreadable) summary.push(`${number.format(map.unreadable)} 个区域无法读取`);
    if (map.truncated) summary.push('地图显示离原点最近的 12,000 个区域');
    $('map-summary').textContent = summary.join(' · ');
    drawMap();
  } catch (error) {
    if (state.id === id && request === mapRequest) displayError(error);
  }
}

function regionAt(x, z) {
  state.region = {x, z};
  $('region-x').value = x;
  $('region-z').value = z;
  state.hover = null;
  drawMap();
  refreshMap();
}

function drawMap() {
  const plot = canvas('map');
  if (!plot) return;
  const {ctx, width, height} = plot;
  const map = state.map;
  const border = 28;
  state.picking = [];
  $('map-back').hidden = !state.region;
  ctx.fillStyle = '#101d19';
  ctx.fillRect(0, 0, width, height);
  ctx.strokeStyle = '#20352a';
  ctx.lineWidth = 1;
  ctx.beginPath();
  for (let x = 12; x < width; x += 22) { ctx.moveTo(x, 0); ctx.lineTo(x, height); }
  for (let y = 12; y < height; y += 22) { ctx.moveTo(0, y); ctx.lineTo(width, y); }
  ctx.stroke();
  if (!map?.active) {
    ctx.font = '14px system-ui';
    ctx.textAlign = 'center';
    ctx.fillStyle = '#adc0b5';
    ctx.fillText(map ? '这个世界还没有可显示的区块' : '正在读取世界', width / 2, height / 2);
    return;
  }
  if (state.region) {
    const {x, z} = state.region;
    const data = map.chunks?.x === x && map.chunks?.z === z ? map.chunks.cells : null;
    const filled = new Set(data ?? []);
    const size = Math.max(1, Math.floor((Math.min(width, height) - border * 2) / 32));
    const left = (width - size * 32) / 2;
    const top = (height - size * 32) / 2;
    for (let index = 0; index < 1024; index++) {
      ctx.fillStyle = filled.has(index) ? '#55bc89' : '#2b4036';
      ctx.fillRect(left + (index % 32) * size, top + Math.floor(index / 32) * size, Math.max(1, size - 1), Math.max(1, size - 1));
    }
    $('map-hint').textContent = data ? `区域 (${x}, ${z}) · ${data.length} / 1024 个已保存区块。` : `读取区域 (${x}, ${z})…`;
    return;
  }
  $('map-hint').textContent = '区域越亮，已保存的区块越多。点击区域查看明细。';
  if (!map.regions.length) return;
  const xs = map.regions.map((region) => region[0]);
  const zs = map.regions.map((region) => region[1]);
  const minX = Math.min(...xs), maxX = Math.max(...xs), minZ = Math.min(...zs), maxZ = Math.max(...zs);
  const size = Math.min(32, (width - border * 2) / (maxX - minX + 1), (height - border * 2) / (maxZ - minZ + 1));
  const left = (width - size * (maxX - minX + 1)) / 2;
  const top = (height - size * (maxZ - minZ + 1)) / 2;
  for (const [x, z, count] of map.regions) {
    const px = left + (x - minX) * size, py = top + (z - minZ) * size;
    ctx.fillStyle = `hsl(151 44% ${26 + 46 * Math.sqrt(count / 1024)}%)`;
    ctx.fillRect(px, py, Math.max(1, size - Math.min(2, size / 6)), Math.max(1, size - Math.min(2, size / 6)));
    state.picking.push({x, z, count, px, py, size});
    if (state.hover?.x === x && state.hover?.z === z) {
      ctx.strokeStyle = '#f0da9d';
      ctx.strokeRect(px, py, size, size);
      $('map-hint').textContent = `区域 (${x}, ${z}) · ${count} 个已保存区块。`;
    }
  }
}

function hit(event) {
  const rect = $('map').getBoundingClientRect();
  const x = event.clientX - rect.left, y = event.clientY - rect.top;
  return state.picking.find((r) => x >= r.px && x < r.px + r.size && y >= r.py && y < r.py + r.size);
}

let uploadRequest;
function setMode(mode) {
  state.mode = mode;
  $('upload-field').hidden = mode !== 'upload';
  $('adopt-field').hidden = mode !== 'adopt';
  $('archive').required = mode === 'upload';
  $('adopt-path').required = mode === 'adopt';
  $('deploy-submit').textContent = mode === 'upload' ? '上传并创建' : '注册服务端';
  for (const button of $('deployment').querySelectorAll('[data-mode]')) button.setAttribute('aria-pressed', button.dataset.mode === mode);
  $('deploy-error').hidden = true;
}

function showDeployment(mode) {
  $('deploy-form').reset();
  $('upload-status').hidden = true;
  setMode(mode);
  $('deployment').showModal();
  $('deploy-title').focus();
}

function upload(file, title) {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    uploadRequest = request;
    request.open('POST', `/api/servers/upload?${new URLSearchParams({title})}`);
    request.setRequestHeader('Content-Type', 'application/octet-stream');
    request.setRequestHeader('X-MC-Console', '1');
    request.upload.addEventListener('progress', ({loaded, total}) => {
      const value = total ? Math.floor(loaded / total * 100) : 0;
      meter('upload-progress', value);
      $('upload-text').textContent = `正在上传 ${value}%`;
    });
    request.upload.addEventListener('load', () => {
      meter('upload-progress', null, true);
      $('upload-text').textContent = '正在解包并注册…';
      $('cancel-upload').hidden = true;
    });
    request.addEventListener('load', () => {
      try {
        const data = JSON.parse(request.responseText);
        if (request.status !== 201) throw new RequestError(data.error || '上传失败。', request.status);
        resolve(data);
      } catch (error) { reject(error); }
    });
    request.addEventListener('error', () => reject(new Error('上传连接中断。')));
    request.addEventListener('abort', () => reject(new Error('已取消上传。')));
    $('upload-status').hidden = false;
    $('cancel-upload').hidden = false;
    meter('upload-progress', 0);
    $('upload-text').textContent = '准备上传…';
    request.send(file);
  });
}

async function deploy() {
  const submit = $('deploy-submit');
  if (submit.disabled) return;
  const controls = [$('close-deployment'), ...$('deploy-form').querySelectorAll('input'), ...$('deployment').querySelectorAll('[data-mode]'), submit];
  controls.forEach((control) => { control.disabled = true; });
  $('deploy-error').hidden = true;
  try {
    const title = $('deploy-title').value;
    const server = state.mode === 'upload' ? await upload($('archive').files[0], title) : await api('servers/adopt', {title, path: $('adopt-path').value});
    state.servers.push(server);
    $('deployment').close();
    selectServer(server.id);
    openView('settings');
    toast('服务端已添加。');
  } catch (error) {
    if (error.status === 401) loggedOut();
    else {
      $('deploy-error').textContent = error.message;
      $('deploy-error').hidden = false;
    }
  } finally {
    uploadRequest = null;
    $('cancel-upload').hidden = true;
    $('upload-status').hidden = true;
    controls.forEach((control) => { control.disabled = false; });
  }
}

function form(id, handler) {
  $(id).addEventListener('submit', (event) => {
    event.preventDefault();
    onClick(event.submitter || event.target.querySelector('button'), handler);
  });
}

$('login-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const button = event.submitter;
  button.disabled = true;
  $('login-error').textContent = '';
  try {
    await api('login', {token: $('token').value});
    $('token').value = '';
    await connect();
  } catch (error) {
    $('login-error').textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

$('logout').addEventListener('click', (event) => onClick(event.currentTarget, async () => {
  await api('logout', {});
  loggedOut();
}));
$('server-select').addEventListener('change', () => selectServer($('server-select').value));
for (const button of $('nav').querySelectorAll('[data-view]')) button.addEventListener('click', () => openView(button.dataset.view));
for (const button of document.querySelectorAll('[data-go]')) button.addEventListener('click', () => openView(button.dataset.go));
for (const button of document.querySelectorAll('[data-open]')) button.addEventListener('click', () => showDeployment(button.dataset.open));
for (const button of document.querySelectorAll('[data-mode]')) button.addEventListener('click', () => setMode(button.dataset.mode));
for (const button of document.querySelectorAll('[data-action]')) button.addEventListener('click', () => onClick(button, async () => {
  await api(endpoint(button.dataset.action), {});
  await poll();
}));
$('close-deployment').addEventListener('click', () => $('deployment').close());
$('cancel-upload').addEventListener('click', () => uploadRequest?.abort());
$('deployment').addEventListener('cancel', (event) => { if ($('deploy-submit').disabled) event.preventDefault(); });
$('deploy-form').addEventListener('submit', (event) => { event.preventDefault(); deploy(); });
$('archive').addEventListener('change', () => {
  if (!$('deploy-title').value && $('archive').files[0]) $('deploy-title').value = $('archive').files[0].name.replace(/\.(tar\.gz|tgz|tar|zip)$/i, '').slice(0, 100);
});

form('command-form', async () => {
  const id = state.id;
  const command = $('command').value;
  await api(endpoint('command', id), {command});
  if (state.id === id && $('command').value === command) $('command').value = '';
  await poll();
});

form('profile-form', async () => {
  const id = state.id;
  const body = {title: $('title').value, command: $('launch').value, setup: $('setup').value};
  const saved = await api(endpoint('profile', id), body);
  state.servers = state.servers.map((item) => item.id === id ? saved : item);
  if (state.id === id) {
    Object.assign(state.config, {...body, title: saved.title});
    $('instance-title').textContent = saved.title;
    renderServers();
  }
  toast('实例信息已保存。');
});

form('properties-form', async () => {
  const id = state.id;
  const values = {};
  for (const [key, , type] of fields) {
    const input = $('properties-form').elements.namedItem(key);
    const value = type === 'checkbox' ? input.checked : type === 'number' ? Number(input.value) : input.value;
    if (value !== state.config.properties[key]) values[key] = value;
  }
  if (!Object.keys(values).length) return toast('服务器属性没有变化。');
  await api(endpoint('properties', id), {values});
  if (state.id === id) Object.assign(state.config.properties, values);
  toast('服务器属性已保存，下次启动时生效。');
});

form('eula-form', async () => {
  const id = state.id;
  await api(endpoint('eula', id), {accepted: $('eula-accepted').checked});
  await loadConfig(id);
  toast('已记录 Minecraft EULA 同意。');
});

for (const id of ['hero-icon', 'settings-icon']) $(id).addEventListener('error', () => { $(id).hidden = true; });
$('save-icon').addEventListener('click', (event) => onClick(event.currentTarget, async () => {
  const id = state.id;
  const file = $('icon-file').files[0];
  if (!file || file.size > 256 * 1024) throw new Error('请选择小于 256 KiB 的 64 × 64 PNG。');
  const bytes = new Uint8Array(await file.arrayBuffer());
  let raw = '';
  for (const value of bytes) raw += String.fromCharCode(value);
  await api(endpoint('icon', id), {data: btoa(raw)});
  await loadConfig(id);
  toast('图标已保存。');
}));
$('remove-icon').addEventListener('click', (event) => onClick(event.currentTarget, async () => {
  const id = state.id;
  await api(endpoint('icon', id), {remove: true});
  await loadConfig(id);
  toast('已清除图标。');
}));

$('rule-name').replaceChildren(...Object.entries(rules).map(([name, label]) => new Option(`${label} · ${name}`, name)));
$('rule-int').required = false;
$('rule-name').addEventListener('change', syncRule);
$('query-rule').addEventListener('click', (event) => onClick(event.currentTarget, async () => {
  await api(endpoint('rule'), {name: $('rule-name').value});
  toast('已发送规则查询。');
  await poll();
}));
form('rule-form', async () => {
  const value = $('rule-int').hidden ? $('rule-bool').value === 'true' : $('rule-int').valueAsNumber;
  await api(endpoint('rule'), {name: $('rule-name').value, value});
  toast('已发送规则修改。');
  await poll();
});

$('dimension').addEventListener('change', () => { state.dimension = $('dimension').value; state.region = null; state.hover = null; refreshMap(); });
$('map-refresh').addEventListener('click', refreshMap);
$('map-back').addEventListener('click', () => { state.region = null; state.hover = null; drawMap(); });
$('map-coords').addEventListener('submit', (event) => {
  event.preventDefault();
  if (state.dimension) regionAt($('region-x').valueAsNumber, $('region-z').valueAsNumber);
});
$('map').addEventListener('pointermove', (event) => {
  const next = hit(event);
  if (next?.x === state.hover?.x && next?.z === state.hover?.z) return;
  state.hover = next;
  $('map').classList.toggle('clickable', Boolean(next));
  drawMap();
});
$('map').addEventListener('pointerleave', () => { state.hover = null; $('map').classList.remove('clickable'); drawMap(); });
$('map').addEventListener('click', (event) => { const region = hit(event); if (region) regionAt(region.x, region.z); });
window.addEventListener('resize', () => { if (state.view === 'overview') drawTrends(); if (state.view === 'world') drawMap(); });
setInterval(poll, 2000);
setInterval(() => { if (Date.now() - lastMap > 14000) refreshMap(); }, 5000);
connect().catch((error) => { loggedOut(); if (error.status !== 401) $('login-error').textContent = error.message; });
