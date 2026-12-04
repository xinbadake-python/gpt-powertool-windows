/* Local sidebar enhancement. Read only the row's already-loaded timestamp
   metadata; never call stores, fetch conversations, or change React state. */
(() => {
  const KEY = '__MYOWNBRAIN_SIDEBAR_ACTIVITY__';
  const ROW = '[data-sidebar-cycle-item]';
  const BADGE = '[data-mob-thread-time]';
  const UUID = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;

  function timestamp(value, now = Date.now()) {
    const ms = typeof value === 'number' ? value : typeof value === 'string' ? Date.parse(value) : NaN;
    return Number.isFinite(ms) && ms >= 1577836800000 && ms <= now + 60000 ? ms : null;
  }

  function relativeTime(ms, now = Date.now()) {
    if (timestamp(ms, now) === null) return '';
    const minutes = Math.floor(Math.max(0, now - ms) / 60000);
    if (minutes < 1) return '刚刚';
    if (minutes < 60) return `${minutes}分钟前`;
    const day = value => {
      const d = new Date(value);
      return Date.UTC(d.getFullYear(), d.getMonth(), d.getDate()) / 86400000;
    };
    const days = day(now) - day(ms);
    if (days === 0) return `${Math.floor(minutes / 60)}小时前`;
    if (days === 1) return '昨天';
    if (days < 30) return `${days}天前`;
    if (days < 365) return `${Math.floor(days / 30)}个月前`;
    return `${Math.floor(days / 365)}年前`;
  }

  function currentFiber(row) {
    const key = Object.keys(row).find(name => name.startsWith('__reactFiber$'));
    let fiber = key ? row[key] : null;
    let root = fiber;
    for (let i = 0; root?.return && i < 100; i += 1) root = root.return;
    if (root?.stateNode?.current && root.stateNode.current !== root) fiber = fiber?.alternate ?? null;
    return fiber;
  }

  function localMetadata(value, id, now) {
    if (!value || typeof value !== 'object' || Array.isArray(value) || value.id !== id) return null;
    // recencyAtMs is the native activity/sorting timestamp. updatedAtMs can
    // change when an old conversation is opened, so it is not a fallback.
    const ms = timestamp(value.recencyAtMs, now);
    if (ms === null) return null;
    return { id, ms, source: 'recencyAtMs', running: value.lastTurnStatus === 'inProgress'
      || value.hasPendingTurnSubmission === true };
  }

  function rowMetadata(row, now = Date.now()) {
    const binding = row.getAttribute('data-app-action-sidebar-thread-id');
    const boundId = binding?.split(':').at(-1);
    const host = row.getAttribute('data-app-action-sidebar-thread-host-id');
    let fiber = currentFiber(row);
    for (let depth = 0; fiber && depth < 18; depth += 1, fiber = fiber.return) {
      const props = fiber.memoizedProps;
      if (!props || typeof props !== 'object') continue;
      if (!binding && props.conversation && props.conversationId === props.conversation.id
          && UUID.test(props.conversationId)) {
        const ms = timestamp(props.conversation.update_time, now);
        if (ms !== null) return { id: props.conversationId, ms, source: 'update_time',
          running: props.statusState?.type === 'inProgress' || props.statusState?.type === 'running' };
      }
      const id = boundId || props.conversationId || props.entry?.conversationId;
      if (!UUID.test(id ?? '') || (binding && id !== boundId)) continue;
      // Only inspect hooks on the component explicitly bound to this row ID.
      if (props.conversationId !== id && props.entry?.conversationId !== id) continue;
      const componentHost = props.hostId ?? props.entry?.hostId;
      if (host && componentHost !== host) continue;
      if (fiber.tag !== 0) continue;
      let hook = fiber.memoizedState;
      for (let index = 0; hook && index < 70; index += 1, hook = hook.next) {
        const result = localMetadata(hook.memoizedState, id, now);
        if (result) return result;
      }
    }
    return null;
  }

  // Export pure readers for focused tests; the browser path has no imports.
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = { timestamp, relativeTime, rowMetadata, localMetadata };
    return;
  }
  const skin = window.__CODEX_DREAM_SKIN_STATE__;
  if (!skin || document.documentElement.getAttribute('data-dream-skin') !== 'active') return;
  window[KEY]?.cleanup();

  let disposed = false;
  let sidebar = null;
  let observer = null;
  let pending = null;
  const ownedRows = new Set();
  const originalCleanup = skin.cleanup;
  const state = { version: 1, cleanup, refresh, inspected: 0, displayed: 0, unavailable: 0 };
  window[KEY] = state;

  function removeBadge(row) {
    row.querySelectorAll(BADGE).forEach(node => node.remove());
    row.removeAttribute('data-mob-activity-row');
    ownedRows.delete(row);
  }

  function refresh() {
    pending = null;
    if (disposed) return;
    if (window.__CODEX_DREAM_SKIN_STATE__ !== skin
        || document.documentElement.getAttribute('data-dream-skin') !== 'active') {
      cleanup();
      return;
    }
    const next = document.querySelector('[data-ds-part="sidebar"]');
    if (next !== sidebar) {
      observer?.disconnect();
      for (const row of ownedRows) removeBadge(row);
      sidebar = next;
      if (sidebar) {
        observer = new MutationObserver(records => {
          // Ignore our own text updates, so streaming and observer callbacks
          // cannot form a mutation loop.
          if (records.every(record => record.target.closest?.(BADGE)
              || (record.type === 'childList' && [...record.addedNodes, ...record.removedNodes]
                .every(node => node.nodeType === 1 && node.matches(BADGE))))) return;
          if (pending === null) pending = setTimeout(refresh, 200);
        });
        observer.observe(sidebar, { childList: true, subtree: true, attributes: true,
          attributeFilter: ['data-app-action-sidebar-thread-id', 'data-app-action-sidebar-thread-active'] });
      }
    }
    let inspected = 0, displayed = 0, unavailable = 0;
    const now = Date.now();
    for (const row of sidebar?.querySelectorAll(ROW) ?? []) {
      const title = row.querySelector('[data-thread-title]');
      if (!title || title.closest(ROW) !== row) continue;
      inspected += 1;
      const trigger = row.querySelector('[data-thread-title-trigger]');
      const line = trigger && [...trigger.children].find(node => node.contains(title));
      const metadata = rowMetadata(row, now);
      if (!line || !metadata || metadata.running) {
        if (!metadata) unavailable += 1;
        removeBadge(row);
        continue;
      }
      const label = relativeTime(metadata.ms, now);
      if (!label) { removeBadge(row); continue; }
      let badge = row.querySelector(BADGE);
      if (!badge) {
        badge = document.createElement('time');
        badge.setAttribute('data-mob-thread-time', '');
        line.append(badge);
      } else if (badge.parentElement !== line) line.append(badge);
      const iso = new Date(metadata.ms).toISOString();
      if (badge.dateTime !== iso) badge.dateTime = iso;
      if (badge.textContent !== label) badge.textContent = label;
      const full = `最近活跃：${new Date(metadata.ms).toLocaleString('zh-CN', { hour12: false })}`;
      if (badge.getAttribute('aria-label') !== full) badge.setAttribute('aria-label', full);
      if (badge.dataset.source !== metadata.source) badge.dataset.source = metadata.source;
      row.setAttribute('data-mob-activity-row', '');
      ownedRows.add(row);
      displayed += 1;
    }
    for (const row of ownedRows) if (!row.isConnected || !sidebar?.contains(row)) removeBadge(row);
    Object.assign(state, { inspected, displayed, unavailable });
  }

  function cleanup() {
    if (disposed) return;
    disposed = true;
    observer?.disconnect();
    clearTimeout(pending);
    clearInterval(timer);
    for (const row of ownedRows) removeBadge(row);
    if (skin.cleanup === cleanupSkin) skin.cleanup = originalCleanup;
    if (window[KEY] === state) delete window[KEY];
  }

  function cleanupSkin(...args) {
    cleanup();
    return originalCleanup?.apply(this, args);
  }

  skin.cleanup = cleanupSkin;
  const timer = setInterval(refresh, 15000);
  refresh();
})();
