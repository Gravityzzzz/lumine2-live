/* =========================================================================
   Lumine2 Live — 覆盖层前端
   零构建、零依赖、纯原生 JS。
   - 1920x1080 逻辑画布，按窗口 transform: scale() 缩放居中
   - ws://<location.host>/ws 接收 hello / frame / step / ledger / stats
   - file:// 或 ?mock=1 时走内置假数据（含程序化生成的画面帧）
   - 未知 type 静默忽略；所有字段做类型防御
   ========================================================================= */

'use strict';

(function () {
  /* ------------------------------------------------------------ 常量 */

  const CANVAS_W = 1920;
  const CANVAS_H = 1080;
  const MAX_LOG_LINES = 200;      // 推理日志 DOM 行数上限
  const LEDGER_MAX_ROWS = 16;     // 表格按设计固定 16 行，避免撑破版面
  const SPARK_POINTS = 64;        // 延迟走势图点数
  const FRAME_MIN_INTERVAL = 50;  // 画面最多 20 fps 上屏
  const RECONNECT_DELAY = 1000;   // 断线 1 s 退避

  const $ = (id) => document.getElementById(id);

  /* ------------------------------------------------------------ 工具 */

  const isNum = (v) => typeof v === 'number' && Number.isFinite(v);
  const numOf = (v, fallback) => (isNum(v) ? v : fallback === undefined ? null : fallback);
  const strOf = (v) => (typeof v === 'string' ? v.trim() : '');
  const pad2 = (n) => (n < 10 ? '0' + String(n) : String(n));
  const setText = (el, s) => { if (el && el.textContent !== s) el.textContent = s; };
  const fmtInt = (v) => (isNum(v) ? String(Math.round(v)) : '—');
  const fmt1 = (v) => (isNum(v) ? v.toFixed(1) : '—');

  function median(list) {
    if (!Array.isArray(list) || list.length === 0) return null;
    const a = list.slice().sort((x, y) => x - y);
    const mid = a.length >> 1;
    return a.length % 2 ? a[mid] : (a[mid - 1] + a[mid]) / 2;
  }

  function clockText(tUnix) {
    let d = new Date();
    if (isNum(tUnix)) {
      const ms = tUnix > 1e12 ? tUnix : tUnix * 1000; // 兼容秒 / 毫秒
      const parsed = new Date(ms);
      if (!Number.isNaN(parsed.getTime())) d = parsed;
    }
    return pad2(d.getHours()) + ':' + pad2(d.getMinutes()) + ':' + pad2(d.getSeconds());
  }

  function durationText(sec) {
    if (!isNum(sec) || sec < 0) return '—';
    const total = Math.floor(sec);
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const s = total % 60;
    return h > 0 ? h + ':' + pad2(m) + ':' + pad2(s) : pad2(m) + ':' + pad2(s);
  }

  function safeText(v, fallback) {
    if (typeof v === 'string') return v;
    if (isNum(v)) return String(v);
    return fallback === undefined ? '—' : fallback;
  }

  /* ------------------------------------------------------- 画布自适应 */

  const stageEl = $('stage');

  function fitStage() {
    const vw = window.innerWidth || CANVAS_W;
    const vh = window.innerHeight || CANVAS_H;
    const scale = Math.min(vw / CANVAS_W, vh / CANVAS_H) || 1;
    const x = Math.round((vw - CANVAS_W * scale) / 2);
    const y = Math.round((vh - CANVAS_H * scale) / 2);
    stageEl.style.transform = 'translate(' + x + 'px,' + y + 'px) scale(' + scale + ')';
  }

  /* ------------------------------------------------------------ 状态 */

  const state = {
    spark: [],
    totals: [],
    p50Step: null,
    p50Base: null,
    totalNow: null,
    totalBase: null,
    steps: null,
    tokS: null,
    fpsObs: null,
    p95: null,
    vram: null,
    uptime: null,
    lat: null
  };

  /* ------------------------------------------------------- 右上延迟指标 */

  function renderMetrics() {
    setText($('m1Prev'), fmtInt(state.p50Base));
    setText($('m1Now'), fmtInt(state.p50Step));
    setText($('m2Prev'), fmtInt(state.totalBase));
    setText($('m2Now'), fmtInt(state.totalNow));
  }

  function renderLatencyBadge() {
    setText($('latVal'), fmtInt(state.lat));
  }

  /* --------------------------------------------------------- 运行指标 */

  function renderTelemetry() {
    setText($('tSteps'), isNum(state.steps) ? String(Math.round(state.steps)) : '—');
    setText($('tUptime'), durationText(state.uptime));
    setText($('kTok'), fmt1(state.tokS));
    setText($('kFps'), fmt1(state.fpsObs));
    setText($('kP95'), fmtInt(state.p95));
    setText($('kVram'), fmt1(state.vram));
  }

  const sparkLine = $('sparkLine');
  const sparkArea = $('sparkArea');
  const sparkDot = $('sparkDot');
  const sparkBaseLine = $('sparkBase');

  function drawSpark() {
    const pts = state.spark;
    if (pts.length < 2) {
      sparkLine.setAttribute('d', '');
      sparkArea.setAttribute('d', '');
      sparkDot.setAttribute('cx', '-10');
      sparkDot.setAttribute('cy', '-10');
      return;
    }

    const VW = 600;
    const VH = 110;
    const padTop = 10;
    const padBottom = 8;
    const actualMin = Math.min.apply(null, pts);
    const actualMax = Math.max.apply(null, pts);
    const base = isNum(state.p50Base) ? state.p50Base : null;

    // 纵向量程包含基线，并用最小量程避免 3~5 ms 的小波动被拉成陡坡
    const MIN_SPAN = 28;
    let lo = base === null ? actualMin : Math.min(actualMin, base);
    let hi = base === null ? actualMax : Math.max(actualMax, base);
    let min = lo;
    let max = hi;
    const rawSpan = hi - lo;
    if (rawSpan < MIN_SPAN) {
      const mid = (lo + hi) / 2;
      min = mid - MIN_SPAN / 2;
      max = mid + MIN_SPAN / 2;
    } else {
      min = lo - rawSpan * 0.1;
      max = hi + rawSpan * 0.1;
    }
    const span = max - min;
    const xAt = (i) => (i / (pts.length - 1)) * VW;
    const yAt = (v) => VH - padBottom - ((v - min) / span) * (VH - padTop - padBottom);

    let line = '';
    for (let i = 0; i < pts.length; i++) {
      line += (i === 0 ? 'M' : ' L') + xAt(i).toFixed(1) + ',' + yAt(pts[i]).toFixed(1);
    }
    sparkLine.setAttribute('d', line);

    const area = line + ' L' + VW.toFixed(1) + ',' + VH + ' L0,' + VH + ' Z';
    sparkArea.setAttribute('d', area);

    sparkDot.setAttribute('cx', xAt(pts.length - 1).toFixed(1));
    sparkDot.setAttribute('cy', yAt(pts[pts.length - 1]).toFixed(1));

    if (base !== null) {
      const y = yAt(base).toFixed(1);
      sparkBaseLine.setAttribute('y1', y);
      sparkBaseLine.setAttribute('y2', y);
      sparkBaseLine.removeAttribute('visibility');
    } else {
      sparkBaseLine.setAttribute('visibility', 'hidden');
    }

    setText($('sparkBaseVal'), fmtInt(base));
    setText($('sparkNow'), fmtInt(pts[pts.length - 1]));
  }

  /* ------------------------------------------------------- 优化路径表 */

  const ledgerRowsEl = $('ledgerRows');

  function makeLedgerRow() {
    const li = document.createElement('li');
    li.className = 'ledger-row';
    li.dataset.status = 'todo';
    ['r-id', 'r-name', 'r-before', 'r-arrow', 'r-after', 'r-delta'].forEach((cls, i) => {
      const span = document.createElement('span');
      span.className = cls + (i === 2 || i === 4 || i === 5 ? ' num' : '');
      if (cls === 'r-arrow') span.textContent = '→';
      li.appendChild(span);
    });
    return li;
  }

  function updateLedgerRow(li, row, index) {
    const idRaw = row.id;
    const id = typeof idRaw === 'string' ? idRaw : isNum(idRaw) ? pad2(idRaw) : pad2(index + 1);
    const status = row.status === 'done' || row.status === 'n/a' || row.status === 'todo' ? row.status : 'todo';
    const todo = status === 'todo';

    const cells = li.children;
    setText(cells[0], id);
    setText(cells[1], safeText(row.name, ''));
    setText(cells[2], safeText(row.before, '—'));
    setText(cells[4], todo ? '—' : safeText(row.after, '—'));

    const delta = todo ? '—' : safeText(row.delta, '—');
    setText(cells[5], delta);
    cells[5].classList.toggle('neg', delta.charAt(0) === '-');
    li.dataset.status = status;
    li.title = strOf(row.name);
  }

  function renderLedger(rows) {
    const list = (Array.isArray(rows) ? rows : [])
      .filter((r) => r && typeof r === 'object')
      .slice(0, LEDGER_MAX_ROWS);

    while (ledgerRowsEl.children.length > list.length) {
      ledgerRowsEl.removeChild(ledgerRowsEl.lastElementChild);
    }
    while (ledgerRowsEl.children.length < list.length) {
      ledgerRowsEl.appendChild(makeLedgerRow());
    }
    for (let i = 0; i < list.length; i++) {
      updateLedgerRow(ledgerRowsEl.children[i], list[i], i);
    }

    const done = list.filter((r) => r && r.status === 'done').length;
    setText($('ledgerDone'), String(done));
    setText($('ledgerTotal'), String(list.length));

    const empty = $('ledgerEmpty');
    if (empty) empty.hidden = list.length > 0;

    // 表格行数变化会改变日志面板高度，重新贴底
    pinLogToBottom();
  }

  /* ----------------------------------------------------------- 推理日志 */

  const logBody = $('logBody');

  // 自动贴底：日志追加、面板被表格挤压、窗口重排后都要重新贴底
  function pinLogToBottom() {
    logBody.scrollTop = logBody.scrollHeight;
  }

  if (typeof window.ResizeObserver === 'function') {
    // 优化路径表从 2 行长到 16 行时会把日志面板压矮，这里补一次贴底
    new ResizeObserver(pinLogToBottom).observe(logBody);
  }

  function appendLogEntry(step) {
    const thought = strOf(step.thought);
    const action = strOf(step.action);
    const mouse = Array.isArray(step.mouse) ? step.mouse.filter(isNum) : [];
    const stepNo = isNum(step.step) ? step.step : isNum(step.steps) ? step.steps : null;
    const err = strOf(step.error);

    let body = thought;
    if (!body && action) body = '按键 ' + action;
    else if (!body && mouse.length >= 2) body = '鼠标 ' + Math.round(mouse[0]) + ',' + Math.round(mouse[1]);
    else if (!body) body = '（本步无输出）';

    const line = document.createElement('div');
    line.className = 'log-line';

    const timeEl = document.createElement('span');
    timeEl.className = 'log-time num';
    timeEl.textContent = clockText(step.t_unix);

    const stepEl = document.createElement('span');
    stepEl.className = 'log-step num';
    stepEl.textContent = stepNo === null ? 'step —' : 'step ' + stepNo;

    const textEl = document.createElement('span');
    textEl.className = 'log-text';

    if (err) {
      const errEl = document.createElement('span');
      errEl.className = 'log-warn';
      errEl.textContent = '错误：' + err;
      textEl.appendChild(errEl);
    } else {
      textEl.appendChild(document.createTextNode(body));
      if (thought && action) {
        const actEl = document.createElement('span');
        actEl.className = 'log-act';
        actEl.textContent = '  · ' + (action.length > 28 ? action.slice(0, 28) + '…' : action);
        textEl.appendChild(actEl);
      }
      if (isNum(step.infer_ms)) {
        const meta = document.createElement('span');
        meta.className = 'log-meta';
        meta.textContent = Math.round(step.infer_ms) + ' ms';
        textEl.appendChild(meta);
      }
    }

    line.appendChild(timeEl);
    line.appendChild(stepEl);
    line.appendChild(textEl);

    const emptyEl = $('logEmpty');
    if (emptyEl && emptyEl.parentNode === logBody) logBody.removeChild(emptyEl);

    logBody.appendChild(line);

    // DOM 上限：只保留最近 200 行
    while (logBody.children.length > MAX_LOG_LINES) {
      logBody.removeChild(logBody.firstElementChild);
    }

    line.classList.add('is-new');
    window.setTimeout(() => line.classList.remove('is-new'), 700);

    pinLogToBottom();
    if (stepNo !== null) setText($('logStep'), String(stepNo));
  }

  /* ------------------------------------------------------- 帧渲染管线 */

  const stageFrame = $('stageFrame');
  const frameLayers = [$('frameA'), $('frameB')];
  const pendingFrame = { data: null, seq: null };
  let liveLayer = 0;
  let frameRaf = 0;
  let frameLoading = false;
  let lastPaintAt = 0;
  let lastPaintedSeq = null;

  function dataUrlFor(b64) {
    // 真实后端发 JPEG；mock_server 用标准库只能生成 PNG，这里按魔数自适配
    let mime = 'image/jpeg';
    if (b64.indexOf('iVBORw0KGgo') === 0) mime = 'image/png';
    else if (b64.indexOf('R0lGOD') === 0) mime = 'image/gif';
    else if (b64.indexOf('UklGR') === 0) mime = 'image/webp';
    return 'data:' + mime + ';base64,' + b64;
  }

  function schedulePaint() {
    if (frameRaf) return;
    frameRaf = window.requestAnimationFrame(paintFrame);
  }

  function setLiveLayer(index) {
    for (let i = 0; i < frameLayers.length; i++) {
      frameLayers[i].classList.toggle('is-live', i === index);
    }
    liveLayer = index;
  }

  function paintFrame(ts) {
    frameRaf = 0;
    if (!pendingFrame.data || frameLoading) return;

    // 节流到 ≤20 fps：没到间隔就等下一帧，不排队、不重建 DOM
    if (ts - lastPaintAt < FRAME_MIN_INTERVAL) {
      schedulePaint();
      return;
    }

    const data = pendingFrame.data;
    const seq = pendingFrame.seq;
    pendingFrame.data = null;
    pendingFrame.seq = null;
    if (seq !== null && seq === lastPaintedSeq) {
      schedulePaint();
      return;
    }

    const next = liveLayer === 0 ? 1 : 0;
    const layer = frameLayers[next];
    lastPaintAt = ts;
    frameLoading = true;

    const done = (ok) => {
      frameLoading = false;
      if (ok) {
        lastPaintedSeq = seq;
        setLiveLayer(next); // 只在解码完成后切层，屏幕上永远有上一帧
        stageFrame.classList.add('has-frame');
      }
      schedulePaint();
    };

    layer.src = dataUrlFor(data);
    if (typeof layer.decode === 'function') {
      // decode() 完成即像素就绪，切层不会出现空白
      layer.decode().then(() => done(true), () => done(false));
    } else {
      const onLoad = () => {
        layer.removeEventListener('load', onLoad);
        done(true);
      };
      layer.addEventListener('load', onLoad);
      layer.addEventListener('error', () => done(false), { once: true });
    }
  }

  function onFrameMessage(msg) {
    const b64 = typeof msg.jpeg === 'string' ? msg.jpeg : '';
    if (!b64) return;
    const seq = isNum(msg.seq) ? msg.seq : null;
    if (seq !== null && seq === lastPaintedSeq && pendingFrame.data === null) return;
    pendingFrame.data = b64;
    pendingFrame.seq = seq;
    schedulePaint();
  }

  frameLayers.forEach((layer) => {
    layer.addEventListener('error', () => {
      // 单帧解码失败时保持上一帧，不清屏、不重建 DOM
    });
  });

  /* ----------------------------------------------------------- 状态角标 */

  function setConnection(kind) {
    const chip = $('connChip');
    chip.dataset.state = kind;
    setText($('connText'),
      kind === 'lost' ? 'RECONNECTING'
        : kind === 'connecting' ? 'CONNECTING'
          : kind === 'mock' ? 'MOCK'
            : 'LIVE');
    stageFrame.dataset.lost = kind === 'lost' ? '1' : '0';
  }

  /* ------------------------------------------------------------- 消息 */

  function onHello(msg) {
    const title = strOf(msg.title);
    if (title) {
      setText($('headline'), title);
      document.title = title;
      $('headline').title = title;
    }
    const game = strOf(msg.game) || '原神';
    const model = strOf(msg.model);
    setText($('eyebrowText'), model ? '实时推理引擎 · ' + game + ' · ' + model : '实时推理引擎 · ' + game);

    const res = Array.isArray(msg.resolution) && msg.resolution.length >= 2
      && isNum(msg.resolution[0]) && isNum(msg.resolution[1])
      ? msg.resolution[0] + '×' + msg.resolution[1]
      : '1920×1080';
    const fps = isNum(msg.fps) ? msg.fps : null;
    setText($('frameTag'), '采集预览 · ' + res + (fps !== null ? ' · ' + fps + ' fps' : ''));
  }

  function applyStep(msg) {
    const p50 = numOf(msg.p50_step_ms, numOf(msg.p50_infer_ms, null));
    if (isNum(p50)) {
      state.p50Step = p50;
      if (state.p50Base === null) state.p50Base = p50;
      state.spark.push(p50);
      if (state.spark.length > SPARK_POINTS) state.spark.shift();
      drawSpark();
    } else if (state.spark.length > 1) {
      drawSpark();
    }

    const total = numOf(msg.total_ms, null);
    if (isNum(total)) {
      state.totals.push(total);
      if (state.totals.length > 32) state.totals.shift();
      const med = median(state.totals);
      if (isNum(med)) {
        state.totalNow = med;
        if (state.totalBase === null) state.totalBase = med;
      }
    }

    state.steps = numOf(msg.steps, numOf(msg.step, state.steps));
    state.tokS = numOf(msg.tok_s, state.tokS);
    state.fpsObs = numOf(msg.fps_obs, state.fpsObs);
    state.p95 = numOf(msg.p95_step_ms, state.p95);
    state.vram = numOf(msg.vram_gb, state.vram);
    state.uptime = numOf(msg.uptime_s, state.uptime);

    const latParts = [msg.capture_ms, msg.encode_ms, msg.queue_ms].filter(isNum);
    if (latParts.length) {
      state.lat = latParts.reduce((a, b) => a + b, 0);
    }

    renderMetrics();
    renderLatencyBadge();
    renderTelemetry();
    appendLogEntry(msg);
  }

  function applyStats(msg) {
    state.steps = numOf(msg.steps, state.steps);
    state.tokS = numOf(msg.tok_s, state.tokS);
    state.fpsObs = numOf(msg.fps_obs, state.fpsObs);
    state.vram = numOf(msg.vram_gb, state.vram);
    state.uptime = numOf(msg.uptime_s, state.uptime);

    const p50 = numOf(msg.p50_step_ms, numOf(msg.p50_infer_ms, null));
    if (isNum(p50)) {
      state.p50Step = p50;
      if (state.p50Base === null) state.p50Base = p50;
    }
    renderMetrics();
    renderTelemetry();
  }

  function handleMessage(msg) {
    if (!msg || typeof msg !== 'object') return;
    switch (msg.type) {
      case 'hello': onHello(msg); break;
      case 'frame': onFrameMessage(msg); break;
      case 'step': applyStep(msg); break;
      case 'ledger':
        if (Array.isArray(msg.rows)) renderLedger(msg.rows);
        break;
      case 'stats': applyStats(msg); break;
      default: break; // 未知 type 静默忽略
    }
  }

  /* --------------------------------------------------------- WebSocket */

  let socket = null;
  let reconnectTimer = 0;
  let usingMock = false;

  function wsUrl() {
    const proto = window.location.protocol === 'https:' ? 'wss://' : 'ws://';
    return proto + window.location.host + '/ws';
  }

  function scheduleReconnect() {
    if (reconnectTimer) return;
    reconnectTimer = window.setTimeout(() => {
      reconnectTimer = 0;
      connect();
    }, RECONNECT_DELAY);
  }

  function connect() {
    if (usingMock) return;
    if (socket && (socket.readyState === 0 || socket.readyState === 1)) return;

    let url;
    try {
      url = wsUrl();
    } catch (e) {
      startMock(); // 无法推导地址（例如 file://）时退回内置假数据
      return;
    }

    setConnection('connecting');

    let sock;
    try {
      sock = new WebSocket(url);
    } catch (e) {
      setConnection('lost');
      scheduleReconnect();
      return;
    }
    socket = sock;

    sock.onopen = () => {
      if (socket !== sock) return;
      setConnection('live');
    };

    sock.onmessage = (ev) => {
      if (socket !== sock) return;
      if (typeof ev.data !== 'string') return;
      let msg;
      try {
        msg = JSON.parse(ev.data);
      } catch (e) {
        return;
      }
      handleMessage(msg);
    };

    sock.onerror = () => {
      // 具体处理交给 onclose，避免重复排重连
    };

    sock.onclose = () => {
      if (socket !== sock) return;
      socket = null;
      setConnection('lost');
      scheduleReconnect();
    };
  }

  /* ------------------------------------------------------------- Mock */

  const MOCK_THOUGHTS = [
    '前方是丘丘人营地，先别拉仇恨，从右侧岩壁后面绕过去，顺便记住火把的位置。',
    '血条已经掉到四成以下，先退回风场外侧，用甜甜花酿鸡回血，不然下一波容易翻车。',
    '地上有可拾取的晶蝶，先按 F 捡起来，再沿溪水往北走，目标点还在 120 米开外。',
    '镜头被树挡住了，先按住右键转一下视角，确认背后没有遗迹守卫再往前走。',
    '体力条只剩三分之一，冲刺过去会掉进水里，还是走桥面稳妥。',
    '传送锚点就在左前方，先标记一下，等会儿如果打不过可以直接回来。',
    '屏幕上弹出了「获得成就」，先点掉，避免挡住后续的血条读取。',
    '怪物的护盾还没破，用火元素打反应会快一点，先切香菱开大招。',
    '当前帧里有三个可交互物，最近的是右下角的宝箱，先过去看看。',
    '前方水面反光太强，画面识别置信度只有 0.61，放慢脚步重新对齐一次视角。',
    '这个方向已经走过了，掉头从台阶上二楼，地图上还有一块没探索的楔形区域。',
    '夜兰能量满了，先开元素爆发跑图，能省下大概 6 秒。'
  ];
  const MOCK_ACTIONS = ['W W W W', 'Space', 'LMB LMB LMB', 'Q', 'E E', 'Shift + W', 'F', ''];

  const mock = {
    started: 0,
    step: 320,
    seq: 0,
    last: null
  };

  const mockCanvas = document.createElement('canvas');
  mockCanvas.width = 640;
  mockCanvas.height = 360;
  const mctx = mockCanvas.getContext('2d');

  function drawRidge(g, baseY, amp, color, phase) {
    g.beginPath();
    g.moveTo(0, 360);
    g.lineTo(0, baseY);
    for (let x = 0; x <= 640; x += 8) {
      const y = baseY
        - amp * (0.55 + 0.45 * Math.sin(x * 0.011 + phase))
        - amp * 0.4 * Math.sin(x * 0.0031 + phase * 2.1);
      g.lineTo(x, y);
    }
    g.lineTo(640, 360);
    g.closePath();
    g.fillStyle = color;
    g.fill();
  }

  function drawMockScene(t, stepNo) {
    const g = mctx;
    const W = 640;
    const H = 360;
    const horizon = H * 0.6;

    g.clearRect(0, 0, W, H);

    const sky = g.createLinearGradient(0, 0, 0, horizon);
    sky.addColorStop(0, '#08111f');
    sky.addColorStop(0.55, '#1b2135');
    sky.addColorStop(1, '#4a382a');
    g.fillStyle = sky;
    g.fillRect(0, 0, W, horizon);

    const sunX = W * 0.7 + Math.sin(t * 0.15) * 5;
    const sunY = horizon - 30;
    const glow = g.createRadialGradient(sunX, sunY, 0, sunX, sunY, 150);
    glow.addColorStop(0, 'rgba(255, 208, 140, 0.5)');
    glow.addColorStop(0.35, 'rgba(255, 176, 112, 0.16)');
    glow.addColorStop(1, 'rgba(255, 176, 112, 0)');
    g.fillStyle = glow;
    g.fillRect(sunX - 150, sunY - 150, 300, 300);
    g.fillStyle = 'rgba(255, 226, 176, 0.9)';
    g.beginPath();
    g.arc(sunX, sunY, 12, 0, Math.PI * 2);
    g.fill();

    drawRidge(g, horizon + 2, 32, '#0e1a28', 0.6);
    drawRidge(g, horizon + 12, 22, '#0b1420', 2.4);

    const ground = g.createLinearGradient(0, horizon, 0, H);
    ground.addColorStop(0, '#1b2b31');
    ground.addColorStop(0.5, '#142024');
    ground.addColorStop(1, '#0b1216');
    g.fillStyle = ground;
    g.fillRect(0, horizon, W, H - horizon);

    // 远处水面反光
    g.fillStyle = 'rgba(122, 217, 255, 0.05)';
    g.beginPath();
    g.moveTo(W * 0.42, horizon);
    g.lineTo(W * 0.95, horizon);
    g.lineTo(W * 0.86, horizon + 54);
    g.lineTo(W * 0.3, horizon + 54);
    g.closePath();
    g.fill();

    // 石板路
    g.fillStyle = 'rgba(150, 170, 180, 0.07)';
    g.beginPath();
    g.moveTo(W * 0.34, H);
    g.lineTo(W * 0.44, horizon + 24);
    g.lineTo(W * 0.58, horizon + 24);
    g.lineTo(W * 0.74, H);
    g.closePath();
    g.fill();

    // 两侧草丛/树影
    g.fillStyle = 'rgba(12, 26, 26, 0.75)';
    for (let i = 0; i < 7; i++) {
      const x = 30 + i * 92 + Math.sin(i * 1.7) * 20;
      const h = 40 + ((i * 37) % 46);
      g.beginPath();
      g.moveTo(x, horizon + 70);
      g.lineTo(x + 16, horizon + 70 - h);
      g.lineTo(x + 34, horizon + 70);
      g.closePath();
      g.fill();
    }

    // 角色
    const bob = Math.abs(Math.sin(t * 5.2)) * 3;
    const cx = W * 0.5 + Math.sin(t * 0.9) * 46;
    const baseY = 300 - bob;
    g.save();
    g.translate(cx, baseY);
    g.fillStyle = 'rgba(0, 0, 0, 0.45)';
    g.beginPath();
    g.ellipse(0, 10, 26, 7, 0, 0, Math.PI * 2);
    g.fill();
    g.fillStyle = '#dbe7f2';
    g.beginPath();
    g.moveTo(-4, -46);
    g.lineTo(16, 6);
    g.lineTo(-18, 6);
    g.closePath();
    g.fill();
    g.fillStyle = 'rgba(122, 217, 255, 0.5)';
    g.beginPath();
    g.moveTo(-4, -40);
    g.lineTo(12, 2);
    g.lineTo(6, 2);
    g.lineTo(-2, -30);
    g.closePath();
    g.fill();
    g.fillStyle = '#eef4fa';
    g.fillRect(-8, -60, 16, 20);
    g.fillStyle = '#f7e0c8';
    g.beginPath();
    g.arc(0, -67, 8, 0, Math.PI * 2);
    g.fill();
    g.fillStyle = '#e9c279';
    g.beginPath();
    g.arc(0, -69, 9, Math.PI, Math.PI * 2);
    g.fill();
    g.fillRect(-10, -68, 4, 18);
    g.fillRect(6, -68, 4, 18);
    g.restore();

    // HUD：小地图
    g.strokeStyle = 'rgba(230, 244, 252, 0.45)';
    g.lineWidth = 1.4;
    g.beginPath();
    g.arc(56, 56, 26, 0, Math.PI * 2);
    g.stroke();
    g.strokeStyle = 'rgba(122, 217, 255, 0.35)';
    g.beginPath();
    g.arc(56, 56, 20, 0, Math.PI * 2);
    g.stroke();
    g.fillStyle = '#ffd479';
    g.beginPath();
    g.arc(62, 48, 2.4, 0, Math.PI * 2);
    g.fill();

    // HUD：队伍
    for (let i = 0; i < 4; i++) {
      const x = W - 30;
      const y = 44 + i * 40;
      g.strokeStyle = 'rgba(230, 244, 252, 0.28)';
      g.lineWidth = 1;
      g.beginPath();
      g.arc(x, y, 15, 0, Math.PI * 2);
      g.stroke();
      g.fillStyle = ['#7ad9ff', '#9fe0c4', '#ffd479', '#f0a2c8'][i];
      g.globalAlpha = 0.55;
      g.beginPath();
      g.arc(x, y, 5, 0, Math.PI * 2);
      g.fill();
      g.globalAlpha = 1;
    }

    // HUD：血条（放底部中央，避开左下角的覆盖层标签）
    const hx = W / 2 - 72;
    g.fillStyle = 'rgba(4, 8, 12, 0.7)';
    g.fillRect(hx, H - 26, 144, 8);
    const hp = 0.55 + Math.sin(t * 0.6) * 0.12;
    g.fillStyle = '#d7f5cf';
    g.fillRect(hx + 2, H - 24, 140 * hp, 4);
    g.fillStyle = 'rgba(255, 255, 255, 0.25)';
    for (let i = 1; i < 6; i++) g.fillRect(hx + 2 + i * 24, H - 25, 1, 6);

    // HUD：技能点
    for (let i = 0; i < 3; i++) {
      g.strokeStyle = 'rgba(230, 244, 252, 0.22)';
      g.beginPath();
      g.arc(W - 150 + i * 42, H - 28, 11, 0, Math.PI * 2);
      g.stroke();
    }

    // 粒子
    for (let i = 0; i < 12; i++) {
      const px = (i * 131 + t * 22) % W;
      const py = H - 46 - ((i * 53 + t * 30) % 120);
      g.fillStyle = 'rgba(255, 226, 150, ' + (0.25 + 0.5 * Math.abs(Math.sin(t + i))) + ')';
      g.fillRect(px, py, 2, 2);
    }

    // 暗角
    const vig = g.createRadialGradient(W / 2, H * 0.45, H * 0.2, W / 2, H * 0.45, W * 0.68);
    vig.addColorStop(0, 'rgba(0, 0, 0, 0)');
    vig.addColorStop(1, 'rgba(0, 0, 0, 0.55)');
    g.fillStyle = vig;
    g.fillRect(0, 0, W, H);

    g.fillStyle = 'rgba(140, 190, 210, 0.55)';
    g.font = '11px Consolas, monospace';
    g.fillText('LUMINE2 · MOCK FEED', 96, 34);
    g.fillStyle = 'rgba(255, 212, 121, 0.75)';
    g.fillText('step ' + stepNo, 96, 50);
  }

  function mockP50(stepNo) {
    // 缓慢收敛：752 → 约 736，叠加轻微抖动
    const drift = Math.exp(-(stepNo - 320) / 220);
    return 736 + 16 * drift + Math.sin(stepNo / 6.5) * 4.5;
  }

  function mockStepMessage() {
    mock.step += 1;
    const p50 = mockP50(mock.step);
    const infer = p50 - 8 + (Math.random() - 0.5) * 12;
    const capture = 3.6 + Math.random() * 1.3;
    const encode = 5.4 + Math.random() * 1.8;
    const queue = Math.random() < 0.25 ? 0 : 0.4 + Math.random() * 1.1;
    const tokens = 26 + Math.round(Math.random() * 20);
    const prefill = mock.step % 4 === 0 ? null : 380 + Math.random() * 70;
    const decode = prefill === null ? null : 280 + Math.random() * 60;
    const tokS = tokens / (infer / 1000);
    const thought = MOCK_THOUGHTS[mock.step % MOCK_THOUGHTS.length];
    const action = MOCK_ACTIONS[mock.step % MOCK_ACTIONS.length];
    const total = capture + encode + queue + infer;

    const msg = {
      type: 'step',
      step: mock.step,
      t_unix: Date.now() / 1000,
      mode: tokens > 36 ? 'thinking' : 'instant',
      thought: mock.step % 7 === 0 ? '' : thought,
      action: action,
      mouse: [Math.round((Math.random() - 0.5) * 60), Math.round((Math.random() - 0.5) * 30), 0],
      capture_ms: capture,
      encode_ms: encode,
      queue_ms: queue,
      infer_ms: infer,
      prefill_ms: prefill,
      decode_ms: decode,
      tokens: tokens,
      tok_s: tokS,
      total_ms: total,
      p50_step_ms: p50,
      p50_infer_ms: p50 - 9,
      p95_step_ms: p50 + 120 + Math.random() * 90,
      steps: mock.step,
      uptime_s: 412 + (Date.now() - mock.started) / 1000,
      fps_obs: 5.9 + (Math.random() - 0.5) * 0.3,
      vram_gb: 19.2 + Math.random() * 0.5,
      error: null
    };
    mock.last = msg;
    return msg;
  }

  function mockStatsMessage() {
    const last = mock.last;
    if (!last) return null;
    return {
      type: 'stats',
      steps: last.steps,
      tok_s: last.tok_s,
      p50_step_ms: last.p50_step_ms,
      p50_infer_ms: last.p50_infer_ms,
      fps_obs: last.fps_obs,
      vram_gb: last.vram_gb,
      uptime_s: last.uptime_s
    };
  }

  const MOCK_LEDGER = [
    { id: '01', name: '抓屏后端 BitBlt → DXGI', before: '6.8 ms', after: '2.1 ms', delta: '-4.7 ms', status: 'done' },
    { id: '02', name: '原生 FP8 张量核注意力', before: '3.9 ms', after: '1.2 ms', delta: '-2.7 ms', status: 'done' },
    { id: '03', name: 'FP8 快速累加输出', before: '2.1 ms', after: '1.4 ms', delta: '-0.7 ms', status: 'done' },
    { id: '04', name: '显存预填充', before: '1200 ms', after: '1080 ms', delta: '-120 ms', status: 'done' },
    { id: '05', name: '注意力内核调优', before: '38.4 ms', after: '26.1 ms', delta: '-12.3 ms', status: 'done' },
    { id: '06', name: '两行开头 / 首个回复', before: '1.4 ms', after: '0.6 ms', delta: '-0.8 ms', status: 'done' },
    { id: '07', name: '主干整图 · CUDA Graph', before: '6.5 ms', after: '4.0 ms', delta: '-2.5 ms', status: 'done' },
    { id: '08', name: 'gate/up 融合', before: '9.2 ms', after: '6.8 ms', delta: '-2.4 ms', status: 'done' },
    { id: '09', name: '长草稿解码', before: '24.0 ms', after: '17.0 ms', delta: '-7.0 ms', status: 'done' },
    { id: '10', name: '宽越录 CUDA Graph', before: '86.0 ms', after: '62.0 ms', delta: '-24.0 ms', status: 'done' },
    { id: '11', name: '宽越注意力', before: '4.2 ms', after: '3.1 ms', delta: '-1.1 ms', status: 'done' },
    { id: '12', name: '按键 + 鼠标合并', before: '0.5 ms', after: '0.2 ms', delta: '-0.3 ms', status: 'done' },
    { id: '13', name: '帧传输 · 零拷贝', before: '1.6 ms', after: '—', delta: '—', status: 'todo' },
    { id: '14', name: 'NVDEC 独立上下文', before: '8.7 ms', after: '3.2 ms', delta: '-5.5 ms', status: 'done' },
    { id: '15', name: '解码帧直接回放', before: '7.1 ms', after: '2.9 ms', delta: '-4.2 ms', status: 'done' },
    { id: '16', name: '客户端采集 · 6 fps', before: '44.0 ms', after: '—', delta: '—', status: 'todo' }
  ];

  function startMock() {
    if (usingMock) return;
    usingMock = true;
    mock.started = Date.now();
    setConnection('mock');

    handleMessage({
      type: 'hello',
      title: '也许是全网首发 · RTX4080 实时推理 Lumine2 实机演示',
      game: '原神',
      resolution: [1920, 1080],
      model: 'Lumine2 f16',
      fps: 6
    });
    handleMessage({ type: 'ledger', updated: new Date().toISOString(), rows: MOCK_LEDGER });

    window.setInterval(() => {
      mock.seq += 1;
      drawMockScene(Date.now() / 1000 - mock.started / 1000, mock.step);
      const url = mockCanvas.toDataURL('image/jpeg', 0.72);
      const comma = url.indexOf(',');
      if (comma > 0) handleMessage({ type: 'frame', jpeg: url.slice(comma + 1), seq: mock.seq });
    }, 1000 / 6);

    window.setInterval(() => {
      handleMessage(mockStepMessage());
    }, 1200);

    window.setInterval(() => {
      const s = mockStatsMessage();
      if (s) handleMessage(s);
    }, 2000);

    window.setTimeout(() => handleMessage(mockStepMessage()), 120);
    window.setTimeout(() => {
      const s = mockStatsMessage();
      if (s) handleMessage(s);
    }, 600);
  }

  /* ------------------------------------------------------------- 启动 */

  fitStage();
  window.addEventListener('resize', fitStage);
  window.addEventListener('orientationchange', fitStage);

  const params = new URLSearchParams(window.location.search);
  const wantsMock = params.get('mock') === '1';

  if (wantsMock || window.location.protocol === 'file:') {
    // file:// 无法推导 WS 主机地址，直接走内置假数据
    startMock();
  } else {
    renderMetrics();
    renderTelemetry();
    setConnection('connecting');
    connect();
  }
})();
