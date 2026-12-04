// Codex for Windows: annotate only completed, local, native final replies.
(() => {
  if (location.protocol !== 'app:' || location.hostname !== '-' || location.pathname !== '/index.html') return;
  const key = '__codexLocalReplyUsageV1';
  if (window[key]) return;
  const answer = '[data-turn-response="answer"][data-local-conversation-final-assistant="true"]';
  const anchor = '[data-response-update-host="local"][data-response-update-thread][data-response-update-turn][data-response-update-item]';
  const badge = '[data-local-reply-usage]';
  let rows = new Map();
  const number = new Intl.NumberFormat('en-US');
  const owned = new Map();
  function refresh() {
    const kept = new Set();
    for (const root of document.querySelectorAll('[data-app-shell-active-page="true"] ' + answer)) {
      const matches = root.querySelectorAll(anchor);
      if (matches.length !== 1) continue;
      const a = matches[0].dataset;
      const id = JSON.stringify([a.responseUpdateThread, a.responseUpdateTurn, a.responseUpdateItem]);
      const row = rows.get(id);
      if (!row || a.responseAnnotationConversation !== a.responseUpdateThread ||
          a.responseAnnotationTarget !== a.responseUpdateItem ||
          root.closest('[data-content-search-turn-key]')?.dataset.contentSearchTurnKey !== a.responseUpdateTurn) continue;
      let node = owned.get(root);
      if (!node) {
        node = document.createElement('div');
        node.setAttribute('data-local-reply-usage', '');
        node.setAttribute('role', 'note');
        node.style.cssText = 'display:block;margin:8px 0 2px;font:normal 12px/1.5 system-ui,sans-serif;font-variant-numeric:tabular-nums;color:var(--color-text-secondary,currentColor);overflow-wrap:anywhere;user-select:text';
        owned.set(root, node);
      }
      if (node.parentElement !== root) root.append(node);
      const label = '本轮模型 ' + row.model + ' · ' + number.format(row.requests) + ' 次请求 · ' + number.format(row.tokens) + ' Token';
      if (node.textContent !== label) node.textContent = label;
      kept.add(root);
    }
    for (const [root, node] of owned) if (!kept.has(root)) { node.remove(); owned.delete(root); }
  }
  const observer = new MutationObserver(changes => {
    // Streamed text cannot change a reply identity. Refresh only on structural
    // or identity changes, including virtualized rows recycled in place.
    if (changes.some(m => m.type === 'attributes' ||
          [...m.addedNodes, ...m.removedNodes].some(n => n.nodeType === 1 &&
            !n.matches(badge) && (n.matches(anchor + ',' + answer + ',[data-app-shell-active-page]') ||
            n.querySelector(anchor) || owned.has(n))) ||
          (m.target.nodeType === 1 && owned.has(m.target) &&
            [...m.removedNodes].some(n => n.matches?.(badge))))) refresh();
  });
  observer.observe(document.documentElement, {childList:true, subtree:true, attributes:true,
    attributeFilter:['data-app-shell-active-page','data-turn-response','data-local-conversation-final-assistant',
      'data-response-update-host','data-response-update-thread','data-response-update-turn','data-response-update-item',
      'data-response-annotation-conversation','data-response-annotation-target','data-content-search-turn-key']});
  window[key] = {
    update(values) {
      rows = new Map(values.map(r => [JSON.stringify([r.thread, r.turn, r.message_id]), r]));
      refresh();
      return owned.size;
    },
    close() {
      observer.disconnect();
      for (const n of owned.values()) n.remove();
      owned.clear(); rows.clear(); delete window[key];
    }
  };
})();
