/* Local Codex renderer only. The host supplies sanitized usage facts; this
   script never reads chat text, opens a network connection or starts a turn. */
(() => {
  if (location.protocol !== 'app:' || location.hostname !== '-' || location.pathname !== '/index.html') return;
  const KEY = '__codexUsagePanelV1';
  if (window[KEY]) return;

  const UUID = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i;
  const activePage = '[data-app-shell-active-page="true"]';
  const composer = '[data-thread-find-composer]';
  const response = '[data-response-update-thread][data-response-update-host]';
  const activeRow = '[data-app-action-sidebar-thread-active="true"][data-app-action-sidebar-thread-id]';
  const signals = new AbortController();
  const options = { signal: signals.signal };
  const digits = new Intl.NumberFormat('zh-CN');
  const decimal = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 1, maximumFractionDigits: 1 });
  const dateTime = new Intl.DateTimeFormat('zh-CN', { month:'2-digit', day:'2-digit', hour:'2-digit', minute:'2-digit', hourCycle:'h23' });
  const eventDateTime = new Intl.DateTimeFormat('zh-CN', {
    year:'numeric', month:'2-digit', day:'2-digit', hour:'2-digit', minute:'2-digit',
    second:'2-digit', hourCycle:'h23'
  });
  const compact = new Intl.NumberFormat('en-US', { notation:'compact', maximumFractionDigits: 2 });
  const metricNames = { tokens: 'Token', requests: '请求', cost: '费用' };
  const unavailable = '—';
  let selection = { page:null, composer:null, thread:null };
  let data = {};
  let mode = 'closed';
  let selectedWindow = null;
  let refresh = 0;
  let metric = 'tokens';
  let eventScope = 'session';
  let eventModel = '';
  let eventThread = '';
  let eventSearch = '';
  let eventPage = 1;
  let eventOpen = null;
  let eventNotice = '';
  let eventComposing = false;
  let captureChange = null;
  let captureSerial = 0;
  let frame = 0;
  let lastRender = '';
  let disposed = false;

  function node(tag, cls, value) {
    const item = document.createElement(tag);
    if (cls) item.className = 'cu-' + cls.replaceAll(' ', ' cu-');
    if (value !== undefined) item.textContent = value;
    return item;
  }
  function mark(el, name) { el.setAttribute('data-codex-usage-' + name, ''); return el; }
  function button(name, text, handler, cls='button') {
    const el = mark(node('button', cls, text), name);
    el.type = 'button';
    el.addEventListener('click', handler);
    return el;
  }
  const finite = n => typeof n === 'number' && Number.isFinite(n);
  const num = n => finite(n) ? digits.format(n) : unavailable;
  const date = n => finite(n) && n > 0 ? dateTime.format(n * 1000) : unavailable;
  const rate = n => finite(n) && n > 0 ? decimal.format(n) + ' tok/s' : unavailable;
  const pct = n => finite(n) ? decimal.format(n) + '%' : unavailable;
  const delay = ms => finite(ms) && ms >= 0 ? (ms / 1000).toFixed(3) + ' s' : unavailable;
  const dollars = n => finite(n) ? '$' + n.toFixed(n > 0 && n < 0.01 ? 4 : 2) : unavailable;
  const ratio = (n,d) => finite(n) && finite(d) && d > 0 ? n * 100 / d : null;
  function duration(s) {
    if (!finite(s) || s < 0) return unavailable;
    if (s < 60) return decimal.format(s) + ' 秒';
    const whole = Math.floor(s);
    const h = Math.floor(whole / 3600);
    const m = Math.floor(whole / 60) % 60;
    return (h ? h + ' 小时 ' : '') + m + ' 分 ' + (whole % 60) + ' 秒';
  }

  const root = mark(node('div'), 'root');
  const css = node('style');
  css.textContent = `
    [data-codex-usage-root] {
      --cu-text:#20283a; --cu-muted:#515f73; --cu-panel:#fbfcff; --cu-card:#eff3f9;
      --cu-line:#cdd6e4; --cu-accent:#2359c0; --cu-blue:#3e70d5; --cu-good:#236947;
      --cu-warn:#8d4222; --cu-shadow:#111a3350;
      color:var(--cu-text); font:13px/1.45 system-ui,"Microsoft YaHei",sans-serif;
      font-variant-numeric:tabular-nums; letter-spacing:0;
    }
    html.dark [data-codex-usage-root], html[data-theme="dark"] [data-codex-usage-root],
    body.dark [data-codex-usage-root], html[class~="theme-dark"] [data-codex-usage-root] {
      --cu-text:#edf1fb; --cu-muted:#abb9d1; --cu-panel:#141c2b; --cu-card:#1b2638;
      --cu-line:#34435b; --cu-accent:#a6c6ff; --cu-blue:#80a9fc; --cu-good:#90d8af;
      --cu-warn:#f0b181; --cu-shadow:#080e1c80;
    }
    [data-codex-usage-root] :is(button,select) { font:inherit; letter-spacing:inherit; }
    [data-codex-usage-root] [hidden] { display:none !important; }
    [data-codex-usage-root] :is(.cu-chip,.cu-button,.cu-close,.cu-segment,.cu-picker) {
      appearance:none; color:var(--cu-text); background:var(--cu-card); border:1px solid var(--cu-line);
      border-radius:8px; cursor:pointer; padding:5px 9px; white-space:nowrap;
    }
    [data-codex-usage-root] :is(button,select):hover:not(:disabled) { border-color:var(--cu-blue); }
    [data-codex-usage-root] :is(button,select):focus-visible { outline:2px solid var(--cu-blue); outline-offset:2px; }
    [data-codex-usage-root] button:disabled { opacity:.68; cursor:default; }
    [data-codex-usage-root] .cu-chip {
      position:fixed; z-index:120; display:flex; align-items:center; gap:6px; border-radius:999px;
      background:var(--cu-panel); color:var(--cu-muted); padding:3px 9px; font-size:12px;
      box-shadow:0 1px 5px var(--cu-shadow); white-space:nowrap;
    }
    [data-codex-usage-root] .cu-chip[data-ready="true"] { color:var(--cu-good); }
    [data-codex-usage-root] .cu-chip svg { width:14px; height:14px; flex:none; }
    [data-codex-usage-root] .cu-popover, [data-codex-usage-root] .cu-overview {
      box-sizing:border-box; color:var(--cu-text); background:var(--cu-panel); border:1px solid var(--cu-line);
      border-radius:15px; box-shadow:0 12px 44px var(--cu-shadow); margin:0;
    }
    [data-codex-usage-root] .cu-popover { position:fixed; z-index:121; width:min(368px,calc(100vw - 24px)); overflow:auto; overscroll-behavior:contain; }
    [data-codex-usage-root] .cu-overview {
      position:fixed; inset:0; margin:auto; width:min(970px,calc(100vw - 28px));
      max-height:calc(100dvh - 34px); overflow:auto; overscroll-behavior:contain; padding:0;
    }
    [data-codex-usage-root] .cu-overview::backdrop { background:#050a15a8; backdrop-filter:blur(2px); }
    [data-codex-usage-root] .cu-title, [data-codex-usage-root] .cu-subtitle { margin:0; line-height:1.3; font-weight:650; }
    [data-codex-usage-root] .cu-title { font-size:16px; }
    [data-codex-usage-root] .cu-overview .cu-title { font-size:22px; }
    [data-codex-usage-root] .cu-subtitle { font-size:14px; }
    [data-codex-usage-root] .cu-row { display:flex; justify-content:space-between; align-items:center; gap:12px; }
    [data-codex-usage-root] .cu-pad { padding:13px 15px; }
    [data-codex-usage-root] .cu-overview .cu-pad { padding:18px 22px; }
    [data-codex-usage-root] .cu-close { padding:1px 7px; font-size:17px; line-height:1.3; flex:none; }
    [data-codex-usage-root] :is(.cu-hint,.cu-detail,.cu-caption) { color:var(--cu-muted); margin:0; overflow-wrap:anywhere; }
    [data-codex-usage-root] .cu-hint { font-size:12px; }
    [data-codex-usage-root] .cu-alert { color:var(--cu-warn); margin:7px 0 0; overflow-wrap:anywhere; }
    [data-codex-usage-root] .cu-kv { display:grid; grid-template-columns:1fr auto; gap:7px 16px; margin:0; }
    [data-codex-usage-root] .cu-kv dt { color:var(--cu-muted); }
    [data-codex-usage-root] .cu-kv dd { margin:0; text-align:right; white-space:nowrap; }
    [data-codex-usage-root] .cu-divider { border-top:1px solid var(--cu-line); }
    [data-codex-usage-root] .cu-primary { color:var(--cu-accent); }
    [data-codex-usage-root] .cu-bar { display:flex; flex-wrap:wrap; align-items:center; gap:8px; }
    [data-codex-usage-root] .cu-quota-grid {
      display:grid; grid-template-columns:repeat(auto-fit,minmax(min(100%,190px),1fr)); gap:8px; margin:10px 0;
    }
    [data-codex-usage-root] .cu-quota { border:1px solid var(--cu-line); border-radius:9px; padding:10px 12px; }
    [data-codex-usage-root] .cu-quota[data-chosen="true"] { background:var(--cu-card); border-color:var(--cu-blue); }
    [data-codex-usage-root] .cu-quota-estimate { margin:0 0 7px; display:grid; gap:3px; }
    [data-codex-usage-root] .cu-quota-estimate strong { font-weight:620; }
    [data-codex-usage-root] .cu-meter { display:block; width:100%; height:5px; margin:8px 0; accent-color:var(--cu-blue); appearance:none; overflow:hidden; border:0; border-radius:99px; }
    [data-codex-usage-root] .cu-meter::-webkit-progress-bar { background:var(--cu-line); }
    [data-codex-usage-root] .cu-meter::-webkit-progress-value { background:var(--cu-blue); }
    [data-codex-usage-root] .cu-grid {
      display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:10px; margin:12px 0;
    }
    [data-codex-usage-root] .cu-card { min-width:0; padding:13px 15px; border-radius:11px; border:1px solid var(--cu-line); background:var(--cu-card); }
    [data-codex-usage-root] .cu-value { margin:4px 0 5px; line-height:1.15; font-size:clamp(19px,3.8vw,29px); font-weight:665; }
    [data-codex-usage-root] .cu-caption { font-size:12px; margin:1px 0 0; }
    [data-codex-usage-root] .cu-chart { margin:12px 0 0; }
    [data-codex-usage-root] .cu-segment { border-radius:6px; padding:3px 7px; font-size:12px; }
    [data-codex-usage-root] .cu-segment[aria-pressed="true"] { border-color:var(--cu-blue); color:var(--cu-accent); }
    [data-codex-usage-root] .cu-heat { display:grid; gap:3px; align-items:center; margin:12px 0 5px; }
    [data-codex-usage-root] .cu-cell { background:color-mix(in srgb,var(--cu-blue),var(--cu-card) var(--cu-dim)); border-radius:3px; height:12px; }
    [data-codex-usage-root] .cu-cell[data-unknown="true"] { background:transparent; border:1px dashed var(--cu-line); }
    [data-codex-usage-root] .cu-distribution { display:grid; gap:7px; margin:10px 0 0; }
    [data-codex-usage-root] .cu-model { display:grid; gap:8px; grid-template-columns:minmax(0,1.1fr) minmax(24px,1.35fr) auto; align-items:center; }
    [data-codex-usage-root] .cu-model-name { min-width:0; overflow-wrap:anywhere; }
    [data-codex-usage-root] .cu-model .cu-meter { margin:0; }
    [data-codex-usage-root] .cu-overview[data-view="events"] { width:min(1100px,calc(100vw - 24px)); }
    [data-codex-usage-root] .cu-event-toolbar { display:flex; flex-wrap:wrap; gap:8px; align-items:center; }
    [data-codex-usage-root] .cu-event-search {
      min-width:min(170px,100%); flex:1; padding:6px 10px; color:inherit; background:var(--cu-card);
      border:1px solid var(--cu-line); border-radius:7px; font:inherit;
    }
    [data-codex-usage-root] .cu-event-search:focus-visible { outline:2px solid var(--cu-blue); outline-offset:2px; }
    [data-codex-usage-root] .cu-event-toolbar .cu-picker { max-width:220px; text-overflow:ellipsis; }
    [data-codex-usage-root] .cu-capture-bar { flex-wrap:wrap; margin-bottom:12px; gap:6px 10px; }
    [data-codex-usage-root] .cu-capture-toggle { margin-left:auto; }
    [data-codex-usage-root] .cu-capture-toggle[aria-checked="true"] { border-color:var(--cu-blue); color:var(--cu-accent); }
    [data-codex-usage-root] .cu-event-tally { padding:8px 0 0; text-align:left; }
    [data-codex-usage-root] .cu-event-scroll { overflow:auto; }
    [data-codex-usage-root] .cu-event-table { border-collapse:collapse; min-width:873px; width:100%; font-variant-numeric:tabular-nums; }
    [data-codex-usage-root] .cu-event-table :is(th,td) { text-align:right; padding:8px 10px; border-bottom:1px solid var(--cu-line); }
    [data-codex-usage-root] .cu-event-table th { color:var(--cu-muted); font-size:12px; font-weight:600; white-space:nowrap; }
    [data-codex-usage-root] .cu-event-table :is(th,td):nth-child(-n+2) { text-align:left; }
    [data-codex-usage-root] .cu-event-table td:nth-child(1) { white-space:nowrap; }
    [data-codex-usage-root] .cu-event-table tr:nth-child(even) { background:var(--cu-card); }
    [data-codex-usage-root] .cu-event-table tr:hover { background:var(--cu-card); }
    [data-codex-usage-root] .cu-event-chat { display:block; margin-top:3px; max-width:175px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
    [data-codex-usage-root] .cu-event-link { padding:0; color:var(--cu-accent); border:0; background:none; cursor:pointer; white-space:nowrap; }
    [data-codex-usage-root] .cu-event-extra { display:flex; flex-wrap:wrap; align-items:center; gap:8px 14px; text-align:left; overflow-wrap:anywhere; }
    [data-codex-usage-root] [data-codex-usage-event-timing][tabindex] { cursor:help; }
    [data-codex-usage-root] [data-codex-usage-event-timing]:focus-visible {
      outline:2px solid var(--cu-blue); outline-offset:-3px; border-radius:5px;
    }
    [data-codex-usage-root] .cu-timing-tooltip {
      position:fixed; z-index:2; box-sizing:border-box; width:min(310px, calc(100vw - 24px));
      padding:11px 13px; font-size:13px; border:1px solid var(--cu-line);
      border-radius:10px; background:var(--cu-panel); color:var(--cu-text);
      box-shadow:0 6px 22px var(--cu-shadow); font-variant-numeric:tabular-nums;
    }
    [data-codex-usage-root] .cu-timing-tooltip .cu-kv { gap:5px 10px; }
    [data-codex-usage-root] .cu-timing-tooltip .cu-caption { margin-top:7px; }
    [data-codex-usage-root] .cu-event-footer { padding:10px 0 3px; }
    @media (max-width:550px) {
      [data-codex-usage-root] .cu-overview .cu-pad { padding:13px; }
      [data-codex-usage-root] .cu-grid { grid-template-columns:1fr; }
      [data-codex-usage-root] .cu-card { padding:9px 11px; }
    }
  `;
  const chip = button('speed', '', () => open(mode === 'session' ? 'closed' : 'session'), 'chip');
  chip.title = 'GPT PowerTool';
  chip.setAttribute('aria-haspopup', 'dialog');
  chip.setAttribute('aria-expanded', 'false');
  chip.setAttribute('aria-controls', 'codex-usage-session');
  chip.hidden = true;
  const icon = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  icon.setAttribute('viewBox', '0 0 20 20');
  icon.setAttribute('aria-hidden', 'true');
  const stroke = document.createElementNS('http://www.w3.org/2000/svg', 'path');
  stroke.setAttribute('d', 'M3 14a7 7 0 1 1 14 0M10 11l3.5-3.5M6 15h8');
  stroke.setAttribute('fill', 'none');
  stroke.setAttribute('stroke', 'currentColor');
  stroke.setAttribute('stroke-width', '1.6');
  stroke.setAttribute('stroke-linecap', 'round');
  icon.append(stroke);
  const speedText = node('span');
  chip.append(icon, speedText);
  const popover = mark(node('div', 'popover'), 'session');
  popover.id = 'codex-usage-session';
  popover.setAttribute('role','dialog');
  popover.setAttribute('aria-labelledby','codex-usage-session-title');
  popover.hidden = true;
  const dialog = mark(node('dialog', 'overview'), 'overview');
  dialog.setAttribute('aria-labelledby','codex-usage-overview-title');
  const timingTip = mark(node('div','timing-tooltip'),'timing-tooltip');
  timingTip.id = 'codex-usage-request-timing-tip';
  timingTip.setAttribute('role','tooltip');
  let timingAnchor = null;
  let timingHideTimer;
  dialog.addEventListener('keydown',e => {
    if (e.key === 'Escape' && timingAnchor) {
      e.preventDefault();
      e.stopPropagation();
      hideTimingTip();
    }
  }, options);
  dialog.addEventListener('scroll',() => {
    if (timingAnchor && document.activeElement === timingAnchor) positionTimingTip(timingAnchor);
    else hideTimingTip();
  },{...options,capture:true});
  timingTip.addEventListener('pointerenter',()=>clearTimeout(timingHideTimer),options);
  timingTip.addEventListener('pointerleave',()=>scheduleTimingHide(timingAnchor),options);
  dialog.addEventListener('cancel', e => { e.preventDefault(); open(mode === 'events' ? 'overview' : 'session'); }, options);
  dialog.addEventListener('click', e => {
    const r = dialog.getBoundingClientRect();
    if (e.target === dialog && (e.clientX<r.left || e.clientX>r.right || e.clientY<r.top || e.clientY>r.bottom)) open('session');
  }, options);
  // The desktop's CSP may reject a newly appended style element. Use the
  // same constructed stylesheet approach as the existing desktop theme.
  const sheet = new CSSStyleSheet();
  sheet.replaceSync(css.textContent);
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
  root.append(chip, popover, dialog);
  document.body.append(root);

  function nativeSelection() {
    const pages = [...document.querySelectorAll(activePage)];
    const locations = pages.flatMap(page => {
      const fields = [...page.querySelectorAll(composer)].filter(el => el.closest(activePage) === page && el.getClientRects().length);
      return fields.length === 1 ? [{ page, composer:fields[0] }] : [];
    });
    if (locations.length !== 1) return { page:null, composer:null, thread:null };
    const loc = locations[0];
    const identities = [...new Set([...loc.page.querySelectorAll(response)]
      .filter(el => el.closest(activePage) === loc.page && el.getClientRects().length)
      .map(el => [el.dataset.responseUpdateHost, el.dataset.responseUpdateThread].join(':')))];
    const rows = [...document.querySelectorAll(activeRow)]
      .map(el => [el.getAttribute('data-app-action-sidebar-thread-id'), el.getAttribute('data-app-action-sidebar-thread-host-id')]);
    const bindings = new Set(rows.map(([bound, host]) => host && host !== 'local' ? 'other' : bound));
    const empty = { page:null, composer:null, thread:null };
    if (identities.some(key => !key.startsWith('local:')) || identities.length > 1 || bindings.size > 1) return empty;
    const id = identities[0]?.slice(6);
    const bound = [...bindings][0];
    if (bound && !bound.startsWith('local:')) return empty;
    const draft = bound?.startsWith('local:client-new-thread:');
    if (bound && !draft && id && bound !== identities[0]) return empty;
    const thread = id || (draft ? null : bound?.slice(6));
    if (thread && !UUID.test(thread)) return empty;
    // A local Codex sidebar binding or native local response proves the surface.
    // For an empty route without either marker, require Codex's history shell.
    const nativeHistory = loc.page.matches('[data-codex-history-swipe-page]') ||
      loc.page.querySelector('[data-codex-history-swipe-page]') || loc.page.closest('[data-codex-history-swipe-page]');
    return bound || id || nativeHistory ? { ...loc, thread:thread || null } : empty;
  }

  const geometry = new ResizeObserver(schedule);
  function sync() {
    const before = selection;
    selection = nativeSelection();
    if (selection.composer !== before.composer) {
      geometry.disconnect();
      if (selection.composer) geometry.observe(selection.composer);
    }
    if (before.thread !== selection.thread && mode === 'session') lastRender = '';
    if (before.thread !== selection.thread && mode === 'events' && eventScope === 'session') {
      eventComposing = false;
      resetEvents(true);
      if (!selection.thread) eventScope = 'window';
    }
    if (!selection.composer && mode !== 'closed') open('closed', false);
    paint();
    position();
  }
  function schedule() {
    if (disposed || frame) return;
    frame = requestAnimationFrame(() => { frame = 0; sync(); });
  }
  function position() {
    const field = selection.composer;
    if (!field) { chip.hidden = true; return; }
    const target = (field.closest('[data-thread-composer-backdrop]') || field).getBoundingClientRect();
    chip.hidden = !(target.height > 0 && target.width > 0 && target.top < innerHeight && target.bottom > 0);
    if (chip.hidden) return;
    const chipWidth = chip.getBoundingClientRect().width;
    const x = Math.max(10, Math.min(target.right - 11 - chipWidth, innerWidth - chipWidth - 10));
    const y = Math.max(6, target.top - chip.offsetHeight - 5);
    chip.style.left = x + 'px';
    chip.style.top = y + 'px';
    if (mode === 'session') {
      const width = Math.min(368, innerWidth - 24);
      popover.style.left = Math.max(12, Math.min(x + chipWidth - width, innerWidth - width - 12)) + 'px';
      popover.style.bottom = Math.max(10, innerHeight - y + 6) + 'px';
      popover.style.maxHeight = Math.max(80, y - 18) + 'px';
    }
  }

  function head(title, close, titleId) {
    const heading = node('h2','title',title);
    heading.id = titleId;
    const dismiss = button(close, '×', () => open(close === 'back' ? 'session'
      : close === 'back-overview' ? 'overview' : 'closed'), 'close');
    dismiss.setAttribute('aria-label', close === 'back' ? '返回会话统计' : close === 'back-overview' ? '返回额度概览' : '关闭会话统计');
    const header = node('div','row');
    header.append(heading,dismiss);
    return header;
  }
  function kv(pairs) {
    const list = node('dl','kv');
    for (const [label,value] of pairs) list.append(node('dt',null,label),node('dd',null,value));
    return list;
  }
  function section(target, cls='pad') {
    const panel = node('section',cls);
    target.append(panel);
    return panel;
  }
  function hint(target, text, cls='hint') {
    if (text) target.append(node('p',cls,text));
  }
  function listSession(session) {
    const header = section(popover);
    header.append(head('会话统计','close-session','codex-usage-session-title'));
    const info = mark(section(popover,'pad divider'),'session-metrics');
    if (session) {
      const coverage = session.pricedRequests !== session.requests && finite(session.cost)
        ? `${dollars(session.cost)}（${num(session.pricedRequests)} 次有价）` : dollars(session.cost);
      const requestTiming = session.samples > 0;
      const answerTiming = !requestTiming && session.textSamples > 0;
      info.append(kv([
        ['用户轮次',num(session.turns)], ['模型请求数',num(session.requests)],
        ['工具调用数',num(session.toolCalls)], ['累计 Token',num(session.tokens)],
        ['缓存命中率',pct(ratio(session.cached,session.input))], ['API 参考费用',coverage]
      ]));
      if (finite(session.measuredTurns) && session.measuredTurns < session.turns)
        hint(info,`已核实 ${num(session.measuredTurns)} / ${num(session.turns)} 轮的 Token 与请求数。`);
      const timing = mark(section(popover,'pad divider'),'timing-metrics');
      timing.append(kv([
        ['最近请求速度',rate(session.latestRate)], ['平均请求速度',rate(session.avgRate)],
        ['最快单次请求',rate(session.fastestRate)], ['可测速请求采样用时',duration(session.sampledSeconds)]
      ]));
      if (session.textSamples > 0) timing.append(kv([
        ['最近答复流速',rate(session.textLatestRate)], ['平均答复流速',rate(session.textAvgRate)],
        ['最快单次答复',rate(session.textFastestRate)], ['可测速答复用时',duration(session.textSeconds)]
      ]));
      timing.append(kv([['工具用时',duration(session.toolSeconds)],
        ['整轮首 Token 延迟',duration(session.ttftSeconds)]]));
      const foot = section(popover,'pad divider');
      hint(foot,requestTiming ? `${num(session.samples)} 次请求有生成测速。平均速度按总输出 Token 除以总采样与流式耗时计算。`
        : answerTiming ? '暂无请求测速，输入框显示最近答复流速。' : '暂无测速样本。');
      hint(foot,session.timingNote);
    } else {
      hint(info, data.error || (selection.thread ? '正在读取本地会话用量…' : '这场聊天尚无本地会话记录。'));
    }
    const footer = section(popover,'pad divider');
    footer.append(button('more','更多统计 ›',() => open('overview'),'button primary'));
  }

  function progress(value, max, text) {
    const bar = node('progress','meter');
    bar.max = max > 0 ? max : 1;
    if (finite(value)) bar.value = value;
    bar.setAttribute('aria-label', text);
    return bar;
  }
  function card(container, kind, label, value, lines) {
    const item = mark(node('article','card'),kind);
    item.append(node('h3','subtitle',label),node('p','value',value));
    for (const line of lines) hint(item,line,'caption');
    container.append(item);
  }
  function fmtMetric(n, abbreviated=false) {
    if (!finite(n)) return unavailable;
    if (metric === 'cost') return dollars(n);
    return abbreviated ? compact.format(n) : num(n);
  }

  function charts(usage) {
    const host = section(dialog,'pad divider');
    const title = node('div','row');
    title.append(node('h3','subtitle','本机用量热力图'));
    const tabs = mark(node('div','bar'),'heatmap-tabs');
    tabs.setAttribute('role','group');
    tabs.setAttribute('aria-label','热力图统计指标');
    for (const [key,name] of Object.entries(metricNames)) {
      const switcher = button('metric-'+key,name,() => { metric=key; paint(); },'segment');
      switcher.setAttribute('aria-pressed',String(metric === key));
      tabs.append(switcher);
    }
    title.append(tabs);
    host.append(title);
    const buckets = usage.buckets || [];
    if (buckets.length) {
      const heat = mark(node('div','heat'),'heatmap');
      heat.setAttribute('role','img');
      heat.setAttribute('aria-label',`${metricNames[metric]}分布；共 ${buckets.length} 个时间段，合计 ${fmtMetric(usage[metric])}`);
      const perRow = Math.min(buckets.length, Number.isInteger(86400/usage.bucketSeconds)
        ? Math.min(24,86400/usage.bucketSeconds) : 24);
      heat.style.gridTemplateColumns = `minmax(48px,auto) repeat(${perRow},minmax(0,1fr))`;
      const max = buckets.reduce((m,b) => Math.max(m,b[metric] ?? 0),0);
      buckets.forEach((bucket,i) => {
        if (i % perRow === 0) heat.append(node('span','caption',date(bucket.at).split(' ')[0]));
        const cell = mark(node('span','cell'),'bucket');
        const n = bucket[metric];
        cell.style.setProperty('--cu-dim', `${n > 0 && max > 0 ? 77 - Math.sqrt(n/max)*72 : 100}%`);
        if (!finite(n) && bucket.requests > 0) cell.dataset.unknown='true';
        const end = Math.min(bucket.at + usage.bucketSeconds, usage.endAt);
        cell.title = `${date(bucket.at)} – ${date(end)} · ${fmtMetric(n ?? (bucket.requests === 0 ? 0 : null))} ${metricNames[metric]}`;
        if (finite(n)) cell.dataset.value = n;
        heat.append(cell);
      });
      host.append(heat);
      const minutes = usage.bucketSeconds/60;
      hint(host,minutes%60===0 ? `每格 ${minutes/60} 小时，时间按本机时区显示。` : `每格 ${minutes} 分钟，时间按本机时区显示。`,'caption');
    } else hint(host,'此窗口没有可绘制的本机记录。');
    const models = section(dialog,'pad divider');
    models.append(node('h3','subtitle',`按模型分布 · ${metricNames[metric]}`));
    const list = mark(node('div','distribution'),'model-distribution');
    const modelRows = [...(usage.byModel || [])].sort((a,b)=>(b[metric] ?? -1)-(a[metric] ?? -1));
    const max = modelRows.reduce((m,r)=>Math.max(m,r[metric] ?? 0),0);
    for (const entry of modelRows) {
      const row = node('div','model');
      const model = entry.model || '模型未知';
      row.append(node('span','model-name',model),
        progress(entry[metric] ?? 0,max,`${model} ${metricNames[metric]}`),
        node('span',null,fmtMetric(entry[metric],true)));
      list.append(row);
    }
    if (modelRows.length) models.append(list);
    else hint(models,'此窗口没有可归属到模型的记录。');
  }
  function quotaCapacity(box, win) {
    if (win.expired) return;
    const cap = win.capacity;
    const block = mark(node('div','quota-estimate'),'quota-capacity');
    if (cap?.status !== 'estimated') {
      hint(block,cap?.status === 'insufficient'
        ? (finite(cap.span) ? '有效样本 '+num(cap.span)+' 个百分点，暂不估算' : '样本不足，暂不估算')
        : '暂无本窗口容量估算','caption');
      box.append(block);
      return;
    }
    const quantities = (tokens, usd) => [
      finite(tokens) && `${compact.format(tokens)} Token`,
      finite(usd) && `${dollars(usd)} API 等效`,
    ].filter(Boolean).join(' · ');
    const remaining = quantities(cap.remainingTokens, cap.remainingUsd);
    if (remaining) {
      const line = node('div',null);
      line.append(node('span','caption','预计剩余 '),node('strong',null,remaining));
      block.append(line);
    }
    hint(block,`预计满额 ${quantities(cap.fullTokens, cap.fullUsd)}`,'caption');
    if (win.id === '7d') hint(block,'按本机用量对应的有效额度变化校准。','caption');
    block.title = `按本机可核对的 ${num(cap.span)} 个百分点校准` +
      (finite(cap.observedAt) ? ` · 校准截至 ${date(cap.observedAt)}` : '') +
      (cap.tokenUnavailable === 'workspace_credits' ? ' · 因使用工作区点数，暂不估算 Token' : '');
    box.append(block);
  }

  function listOverview(account) {
    const header = section(dialog);
    header.append(head('GPT PowerTool','back','codex-usage-overview-title'));
    header.firstElementChild.insertBefore(button('events','请求事件 ›',() => {
      eventScope = selection.thread ? 'session' : 'window';
      resetEvents(true);
      open('events');
    },'button primary'),header.firstElementChild.lastElementChild);
    const quota = section(dialog,'pad divider');
    const toolbar = node('div','row');
    toolbar.append(node('h3','subtitle',data.alias ? `实例 ${data.alias} 额度` : '当前账号额度'));
    const controls = node('div','bar');
    const windows = account?.windows || [];
    if (windows.length) {
      const picker = mark(node('select','picker'),'window');
      picker.setAttribute('aria-label','本机统计额度窗口');
      for (const win of windows) {
        const option = node('option',null,win.label);
        option.value=win.id;
        picker.append(option);
      }
      picker.value = selectedWindow || account.selected || windows[0].id;
      picker.addEventListener('change',()=>{ selectedWindow=picker.value; paint(); });
      controls.append(picker);
    }
    const load = button('refresh',data.busy ? '正在刷新…' : '刷新额度',() => {
      if (!data.busy) { refresh += 1; data = {...data, busy:true}; paint(); }
    });
    load.disabled = !!data.busy;
    controls.append(load);
    toolbar.append(controls);
    quota.append(toolbar);
    if (windows.length) {
      const grid = node('div','quota-grid');
      for (const win of windows) {
        const box = mark(node('div','quota'),'quota');
        box.dataset.chosen = String(win.id === (selectedWindow || account.selected));
        const line = node('div','row');
        line.append(node('strong',null,win.label),node('strong',null,'剩余 '+pct(win.remaining)));
        box.append(line);
        if (finite(win.remaining)) box.append(progress(win.remaining,100,win.label+'剩余额度'));
        quotaCapacity(box,win);
        hint(box,(win.expired ? '读数窗口已结束 · ' : '')+'重置 '+date(win.resetAt),'caption');
        grid.append(box);
      }
      quota.append(grid);
    } else hint(quota,data.busy ? '正在向服务查询当前账号…' : '还没有可显示的额度读数。');
    const status = mark(node('p','caption'),'quota-status');
    status.setAttribute('role','status');
    status.textContent = finite(account?.refreshedAt)
      ? `${account.cached ? '上次缓存' : account.refreshKind === 'auto' ? '聊天结束后自动刷新' : '已向服务刷新'} · ${date(account.refreshedAt)}`
      : '账号级服务端读数';
    quota.append(status);
    if (windows.some(win => !win.expired))
      hint(quota,'聊天结束后自动更新 5 小时和每周额度及估算，也可手动刷新。');
    hint(quota,data.autoRefreshError);
    hint(quota,account?.capacityWarning);
    hint(quota,account?.error || data.error,'alert');
    hint(quota,account?.warning);
    const body = section(dialog,'pad divider');
    body.append(node('h3','subtitle','此窗口的本机用量'));
    const usage = account?.usage;
    const loadingWindow = !!selectedWindow && selectedWindow !== account?.selected;
    if (!usage || loadingWindow) {
      hint(body,loadingWindow || !account ? '正在读取本机统计…' : '当前没有可确认的统计窗口。');
      return;
    }
    hint(body,`${date(usage.startAt)} — ${date(usage.endAt)} · 其他设备的用量不会计入下方统计。`,'caption');
    const grid = node('div','grid');
    card(grid,'requests','模型请求',num(usage.requests),['本机有原生用量记录的响应']);
    card(grid,'tokens','累计 Token',num(usage.tokens),[
      `输入 ${num(usage.input)} · 输出 ${num(usage.output)}`,
      `缓存命中 ${pct(ratio(usage.cached,usage.input))}（${num(usage.cached)} Token）`
    ]);
    card(grid,'cost','API 参考费用',dollars(usage.cost),[
      finite(usage.cost) && usage.pricedRequests > 0 ? `有价请求均值 ${dollars(usage.cost/usage.pricedRequests)}` : '暂无可用定价',
      usage.pricedRequests !== usage.requests ? `${num(usage.pricedRequests)} / ${num(usage.requests)} 次有价，非实际扣费` : '非订阅实际扣费'
    ]);
    body.append(grid);
    hint(body,usage.note);
    charts(usage);
  }

  function resetEvents(clear) {
    eventPage = 1;
    eventOpen = null;
    eventNotice = '';
    if (clear) eventModel = eventThread = eventSearch = '';
  }

  function eventCriteria() {
    return [eventScope,selection.thread,selectedWindow,eventSearch,eventModel,eventThread,eventPage];
  }

  function picker(name, label, choices, value, change) {
    const control = mark(node('select','picker'),name);
    control.setAttribute('aria-label',label);
    for (const [id, text] of choices) {
      const option = node('option',null,text); option.value=id; control.append(option);
    }
    control.value = value;
    control.addEventListener('change',() => { change(control.value); resetEvents(false); paint(); });
    return control;
  }

  function findReply(row) {
    if (selection.thread !== row.thread || !row.message) return null;
    const anchor = [...selection.page.querySelectorAll(response)].find(n =>
      n.dataset.responseUpdateHost === 'local' && n.dataset.responseUpdateThread === row.thread &&
      n.dataset.responseUpdateTurn === row.turn && n.dataset.responseUpdateItem === row.message);
    return anchor?.closest('[data-turn-response="answer"]') ?? null;
  }

  function openReply(row) {
    const here = findReply(row);
    if (here) {
      open('closed',false);
      here.scrollIntoView({block:'center',behavior:'instant'});
      return;
    }
    const sidebar = [...document.querySelectorAll('[data-app-action-sidebar-thread-id]')].find(n =>
      n.getAttribute('data-app-action-sidebar-thread-id') === 'local:' + row.thread);
    const trigger = sidebar?.querySelector('[data-thread-title-trigger]');
    if (trigger && selection.thread !== row.thread) {
      open('closed',false);
      trigger.click();
      const deadline = performance.now() + 4000;
      function locate() {
        if (disposed) return;
        sync();
        const target = findReply(row);
        if (target) target.scrollIntoView({block:'center',behavior:'instant'});
        else if (row.message && performance.now() < deadline) setTimeout(locate,150);
      }
      setTimeout(locate,150);
    } else {
      eventNotice = selection.thread === row.thread
        ? '这条回复不在当前加载范围；请在原聊天中向上滚动查找。'
        : '该聊天当前不在侧栏，可按表中会话名查找。';
      paint();
    }
  }

  function listEvents() {
    const header = section(dialog);
    header.append(head('请求事件','back-overview','codex-usage-overview-title'));
    const controls = section(dialog,'pad divider');
    const bar = node('div','row capture-bar');
    const capture = data.capture;
    const alias = "专用 Codex 窗口";
    const status = mark(node('span','caption'),'capture-status');
    status.setAttribute('role','status');
    const captureMessages = {
      waiting:'等待新请求。', collecting:'已经在采集，仅在本机保留 ID、计时和 Token。',
      writeFailed:'采集写入失败；聊天不受影响，后续请求会自动重试写入。',
      legacy:`当前测速组件无法报告写入状态，请重开专用 Codex 窗口。`,
      restart:`退出专用 Codex 窗口后，从 GPT PowerTool 重开即可开始采样。`,
      off:'已停止持续采样，已有计时会保留。'
    };
    status.textContent = captureChange ? '正在保存…' : capture?.error ||
      captureMessages[capture?.phase] || '正在读取持续计时状态…';
    const toggle = button('capture-toggle', '持续计时：' +
      (capture?.enabled ? capture.active ? '开启' : `待重开窗口` : '关闭'), () => {
      captureChange = {id: ++captureSerial, enabled: !data.capture.enabled};
      paint();
    },'button capture-toggle');
    toggle.setAttribute('role','switch');
    toggle.setAttribute('aria-label',`${alias} 持续计时`);
    toggle.setAttribute('aria-checked',String(!!capture?.enabled));
    toggle.disabled = !capture || !!captureChange;
    bar.append(status,toggle);
    controls.append(bar);
    const filters = node('div','event-toolbar');
    const search = mark(node('input','event-search'),'event-search');
    search.type = 'search';
    search.maxLength = 120;
    search.placeholder = '搜索会话、模型、时间或请求 ID';
    search.setAttribute('aria-label','搜索请求事件');
    search.value = eventSearch;
    search.addEventListener('compositionstart',() => { eventComposing = true; });
    search.addEventListener('compositionend',() => { eventComposing = false; });
    search.addEventListener('input',() => {
      eventSearch = search.value;
      resetEvents(false);
      // The host polls the criteria; leave the field in place while typing.
    });
    const records = data.events && JSON.stringify(data.events.query) === JSON.stringify(eventCriteria()) ? data.events : null;
    const previous = data.events?.query;
    const options = previous && previous[0] === eventScope && previous[1] === selection.thread &&
      previous[2] === selectedWindow ? data.events : null;
    const models = options?.models || (eventModel ? [eventModel] : []);
    filters.append(search,picker('event-scope','请求范围',[
      ...(selection.thread ? [['session','当前会话']] : []),['window','额度窗口 · 全部会话']
    ],eventScope,v => { eventScope=v; eventModel=eventThread=''; }));
    if (eventScope === 'window') {
      const windows = data.account?.windows || [];
      if (windows.length) filters.append(picker('event-window','额度窗口',windows.map(w => [w.id,w.label]),
        selectedWindow || data.account.selected,v => { selectedWindow=v; eventModel=eventThread=''; }));
      const threads = options?.threads || (eventThread ? [[eventThread,eventThread.slice(0,8)]] : []);
      filters.append(picker('event-thread','会话',[['','全部会话'],...threads],eventThread,v => { eventThread=v; }));
    }
    filters.append(picker('event-model','模型',[['','全部模型'],...models.map(m => [m,m])],eventModel,v => { eventModel=v; }));
    controls.append(filters);
    const count = mark(node('p','caption event-tally'),'event-count');
    count.setAttribute('role','status');
    count.textContent = records ? `${num(records.count)} 条${records.count !== records.sourceCount ? ' / 共 ' + num(records.sourceCount) + ' 条' : ''}`
      : data.error || (eventScope === 'window' && data.account && !data.busy && !data.account.usage
        ? '此额度窗口没有可确认的记录范围。' : '正在读取请求事件…');
    if (records?.pages > 1) {
      const footer = node('div','row event-footer');
      const p = button('event-prev','上一页',() => { eventPage = records.page - 1; eventOpen = null; paint(); });
      const n = button('event-next','下一页',() => { eventPage = records.page + 1; eventOpen = null; paint(); });
      p.disabled = records.page <= 1; n.disabled = records.page >= records.pages;
      footer.append(count,node('span','caption','第 ' + records.page + ' / ' + records.pages + ' 页'),p,n);
      controls.append(footer);
    } else controls.append(count);
    if (!records || !records.rows.length) {
      if (records) hint(controls, records.sourceCount > 0 ? '没有符合条件的请求。' : '本机暂未记录此范围的模型请求。');
      return;
    }

    hint(controls,'按记账时间倒序。速度按服务端采样与传输用时计算；首输出可能是推理或工具项。未匹配保留「—」。','caption');
    const surface = section(dialog,'pad divider');
    const wrap = node('div','event-scroll');
    const table = mark(node('table','event-table'),'event-table');
    table.setAttribute('aria-label','模型请求明细');
    const headRow = node('tr');
    for (const title of ['记录时间','模型 / 会话','结果','速度 / 首输出','新输入','缓存读取','缓存命中率','输出','参考费用']) {
      const th = node('th',null,title); th.scope='col'; headRow.append(th);
    }
    const thead = node('thead'), tbody = node('tbody');
    thead.append(headRow); table.append(thead,tbody);
    for (const row of records.rows) {
      const line = mark(node('tr'),'event-row');
      line.dataset.eventId = row.id;
      const timeCell = node('td');
      const details = button('event-detail',eventDateTime.format(row.at * 1000),() => {
        eventOpen = eventOpen === row.id ? null : row.id;
        eventNotice = '';
        paint();
      },'event-link');
      details.setAttribute('aria-expanded',String(eventOpen === row.id));
      timeCell.append(details);
      const modelCell = node('td',null,row.model);
      const chatLabel = node('span','caption event-chat',row.chat);
      chatLabel.title = row.chat; modelCell.append(chatLabel);
      const clocks = mark(node('td',null),'event-timing');
      if (![row.tokPerSec,row.ttftMs,row.requestTotalMs].some(finite)) clocks.textContent = unavailable;
      else {
        const speed = mark(node('span',null,rate(row.tokPerSec)),'event-rate');
        const first = mark(node('span','caption',delay(row.ttftMs)),'event-ttft');
        first.style.display = 'block';
        clocks.append(speed,first);
        clocks.tabIndex = 0;
        clocks.addEventListener('pointerenter',()=>showTimingTip(clocks,row));
        clocks.addEventListener('pointerleave',()=>scheduleTimingHide(clocks));
        clocks.addEventListener('focusin',()=>showTimingTip(clocks,row));
        clocks.addEventListener('focusout',()=>scheduleTimingHide(clocks));
      }
      line.append(timeCell,modelCell,node('td',null,unavailable),clocks,
        node('td',null,num(row.freshInput)), node('td',null,num(row.cached)),
        node('td',null,pct(ratio(row.cached,row.input))),node('td',null,num(row.output)),node('td',null,dollars(row.cost)));
      tbody.append(line);
      if (eventOpen === row.id) {
        const extra = node('tr'), cell = node('td'); cell.colSpan = 9;
        const facts = mark(node('div','event-extra'),'event-facts');
        facts.append(node('span',null,`总输入 ${num(row.input)} · 缓存写入 ${num(row.cacheWrite)} · 推理 ${num(row.reasoning)} · 总 Token ${num(row.tokens)}`),
          node('code',null,row.id));
        if (row.message || selection.thread !== row.thread) facts.append(button('event-open-reply',
          row.message && selection.thread === row.thread ? '定位回复' : '打开会话',() => openReply(row)));
        if (finite(row.sampleMs)) facts.append(node('span',null,
          '采样与流式传输 ' + delay(row.sampleMs)));
        if (finite(row.ttftMs)) facts.append(node('span',null,'客户端首输出 ' + delay(row.ttftMs)));
        if (row.completionMatch) facts.append(node('span',null,'完成事件：' +
          (row.completionMatch === 'responseId' ? '按响应 ID 直接匹配' : '按计数与时间唯一匹配')));
        hint(cell,eventNotice,'alert');
        cell.prepend(facts); extra.append(cell); tbody.append(extra);
      }
    }
    wrap.append(table); surface.append(wrap);

  }

  function hideTimingTip() {
    clearTimeout(timingHideTimer);
    timingAnchor?.removeAttribute('aria-describedby');
    timingAnchor = null;
    timingTip.remove();
  }

  function scheduleTimingHide(anchor) {
    clearTimeout(timingHideTimer);
    timingHideTimer = setTimeout(() => {
      if (timingAnchor === anchor && !anchor?.matches(':hover, :focus-visible') && !timingTip.matches(':hover'))
        hideTimingTip();
    }, 150);
  }

  function showTimingTip(anchor, row) {
    hideTimingTip();
    timingAnchor = anchor;
    timingTip.replaceChildren(kv([
      ['生成速度',rate(row.tokPerSec)],
      ['端到端吞吐',rate(row.endToEndTokPerSec)],
      ['首输出延迟',delay(row.ttftMs)],
      ['采样与流式耗时',delay(row.sampleMs)],
    ]));
    if (finite(row.requestTotalMs))
      hint(timingTip,'请求发起至客户端收到完成事件：' + delay(row.requestTotalMs),'caption');
    dialog.append(timingTip);
    anchor.setAttribute('aria-describedby',timingTip.id);
    positionTimingTip(anchor);
  }

  function positionTimingTip(anchor) {
    const r = anchor.getBoundingClientRect(), tip = timingTip.getBoundingClientRect();
    const table = anchor.closest('.cu-event-scroll')?.getBoundingClientRect();
    if (!anchor.isConnected || (table && (r.bottom <= table.top || r.top >= table.bottom))) {
      hideTimingTip();
      return;
    }
    const gap = 7, gutter = 12;
    const right = r.right + gap, left = r.left - tip.width - gap;
    const below = r.bottom + gap;
    let x = r.right - tip.width;
    let y = below + tip.height + gutter <= innerHeight ? below : r.top - tip.height - gap;
    if (right + tip.width + gutter <= innerWidth || left >= gutter) {
      x = right + tip.width + gutter <= innerWidth ? right : left;
      y = r.top;
    }
    timingTip.style.left = Math.max(gutter, Math.min(innerWidth - tip.width - gutter, x)) + 'px';
    timingTip.style.top = Math.max(gutter, Math.min(innerHeight - tip.height - gutter, y)) + 'px';
  }

  function paint() {
    const session = data.thread === selection.thread ? data.session : null;
    const label = session?.latestRate > 0 ? '最近请求 ' + rate(session.latestRate)
      : session?.textLatestRate > 0 ? '最近答复 ' + rate(session.textLatestRate)
      : selection.thread ? '速度 · 暂无样本' : 'GPT PowerTool';
    if (speedText.textContent !== label) speedText.textContent = label;
    chip.dataset.ready = String(!!(session?.latestRate > 0 || session?.textLatestRate > 0));
    chip.setAttribute('aria-expanded',String(mode !== 'closed'));
    popover.hidden = mode !== 'session';
    if (mode === 'events' && eventComposing) return;
    const key = JSON.stringify([mode,selection.thread,
      mode === 'session' && session, mode === 'overview' && data.account,
      mode === 'events' && [data.events, data.account?.windows, data.account?.selected, !!data.account?.usage,
        data.busy, eventCriteria(), eventOpen, eventNotice, data.capture, captureChange],
      mode !== 'closed' && data.error, mode === 'overview' && data.busy,
      mode === 'overview' && data.autoRefreshError,
      mode === 'overview' && selectedWindow, mode === 'overview' && metric]);
    if (key === lastRender || mode === 'closed') return;
    lastRender = key;
    const pane = mode === 'session' ? popover : dialog;
    const scroll = pane.scrollTop;
    const active = document.activeElement;
    const fieldFocused = active?.matches('[data-codex-usage-event-search]');
    const fieldValue = fieldFocused ? active.value : null;
    const fieldStart = fieldFocused ? active.selectionStart : null;
    const fieldEnd = fieldFocused ? active.selectionEnd : null;
    const focused = pane.contains(document.activeElement)
      ? [...document.activeElement.attributes].find(a=>a.name.startsWith('data-codex-usage-'))?.name : null;
    const oldEvent = active?.closest('[data-codex-usage-event-row]')?.dataset.eventId;
    hideTimingTip();
    pane.replaceChildren();
    if (mode === 'session') listSession(session);
    else if (mode === 'events') listEvents();
    else listOverview(data.account);
    pane.scrollTop = scroll;
    if (focused) {
      const restored = oldEvent
        ? [...pane.querySelectorAll('[data-codex-usage-event-row]')]
          .find(row=>row.dataset.eventId === oldEvent)?.querySelector('[' + focused + ']')
        : pane.querySelector('[' + focused + ']');
      if (!restored?.disabled) restored?.focus({preventScroll:true});
      if (fieldFocused && restored?.value === fieldValue && fieldStart !== null)
        restored.setSelectionRange(fieldStart,fieldEnd);
    }
  }
  function open(next, focus=true) {
    if (next !== 'closed' && !selection.composer) return;
    const changed = mode !== next;
    mode = next;
    eventComposing = false;
    lastRender = '';
    const modal = next === 'overview' || next === 'events';
    dialog.dataset.view = next;
    if (next !== 'events') hideTimingTip();
    if (!modal && dialog.open) dialog.close();
    paint();
    position();
    if (modal) {
      if (!dialog.open) dialog.showModal();
      if (changed) dialog.scrollTop = 0;
      if (focus) dialog.querySelector(next === 'events' ? '[data-codex-usage-event-search]'
        : '[data-codex-usage-back]')?.focus({preventScroll:true});
    } else if (next === 'session') {
      if (focus) popover.querySelector('[data-codex-usage-close-session]')?.focus({preventScroll:true});
    } else if (focus && !chip.hidden) chip.focus({preventScroll:true});
  }
  const domObserver = new MutationObserver(events => {
    if (events.some(e => !root.contains(e.target) && !(e.target === document.body &&
      [...e.addedNodes,...e.removedNodes].every(n=>n === root)))) schedule();
  });
  domObserver.observe(document.body, {childList:true,subtree:true,attributes:true,attributeFilter:[
    'data-app-shell-active-page','data-app-action-sidebar-thread-id','data-app-action-sidebar-thread-host-id','data-app-action-sidebar-thread-active',
    'data-response-update-thread','data-response-update-host','data-thread-find-composer','data-codex-history-swipe-page'
  ]});
  document.addEventListener('pointerdown',e=>{
    if (mode==='session' && !root.contains(e.target)) open('closed',false);
  },{ ...options, capture:true });
  document.addEventListener('keydown',e=>{
    if (mode==='session' && e.key==='Escape') { e.preventDefault(); e.stopPropagation(); open('closed'); }
  },{ ...options, capture:true });
  window.addEventListener('resize',schedule,options);
  window[KEY] = {
    read() { sync(); return { thread:selection.thread, mode, window:selectedWindow, refresh,
      eventScope, eventSearch, eventModel, eventThread, eventPage, captureChange }; },
    update(payload) {
      if (captureChange && payload.capture?.ack === captureChange.id) captureChange = null;
      data=payload; sync();
    },
    close() {
      disposed=true;
      hideTimingTip();
      cancelAnimationFrame(frame);
      domObserver.disconnect();
      geometry.disconnect();
      signals.abort();
      if (dialog.open) dialog.close();
      root.remove();
      document.adoptedStyleSheets=document.adoptedStyleSheets.filter(s=>s!==sheet);
      delete window[KEY];
    }
  };
  sync();
})();
