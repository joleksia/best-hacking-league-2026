/* Floating assistant on every screen: a button in the bottom-right corner opens a chat bar at the bottom
   (like a desktop quick-entry box). Same agents, same chat session and same approvals as the Assistant page. */
(function () {
  const T = window.QA;
  const fab = document.getElementById('qa-fab');
  const box = document.getElementById('qa');
  if (!T || !fab || !box) return;
  const log = document.getElementById('qa-log');
  const props = document.getElementById('qa-props');
  const form = document.getElementById('qa-form');
  const input = document.getElementById('qa-input');
  const send = document.getElementById('qa-send');
  let busy = false, loaded = false;

  function remember(open) { try { sessionStorage.setItem('qa-open', open ? '1' : '0'); } catch (e) { /* storage blocked */ } }
  function wasOpen() { try { return sessionStorage.getItem('qa-open') === '1'; } catch (e) { return false; } }

  function add(cls, text) {
    const d = document.createElement('div');
    d.className = 'qa-msg ' + cls;
    d.textContent = text;
    log.appendChild(d);
    log.hidden = false;
    log.scrollTop = log.scrollHeight;
    return d;
  }

  // proposal cards: approve/reject in place, follow-ups appear after the card, nothing else disappears
  const cards = window.LCards ? window.LCards.make(props, T, { dark: true, onNote: n => add('event', n) }) : null;

  function describe(ev) {
    switch (ev.type) {
      case 'understand': return `✦ ${(ev.actions || []).join(', ') || ev.kind}`;
      case 'plan': return `☰ ${ev.steps}`;
      case 'verify': return `⚖ ${T.verify}: ${ev.count}`;
      case 'mode': return ev.mode === 'rules' ? `⚠ ${T.rules}` : null;
      default: return null;
    }
  }

  async function loadHistory() {
    if (loaded) return;
    loaded = true;
    try {
      const d = await (await fetch('/api/assistant/history')).json();
      (d.messages || []).forEach(m => add(m.role, m.content));
      if (cards && (d.pending || []).length) cards.merge(d.pending, false);
    } catch (e) { /* offline page: start empty */ }
  }

  function open() {
    box.hidden = false;
    fab.setAttribute('aria-expanded', 'true');
    document.body.classList.add('qa-open');
    remember(true);
    loadHistory();
    setTimeout(() => input.focus(), 0);
  }
  function close() {
    box.hidden = true;
    fab.setAttribute('aria-expanded', 'false');
    document.body.classList.remove('qa-open');
    remember(false);
    fab.focus();
  }

  async function poll(id, thinking) {
    let after = 0;
    for (;;) {
      await new Promise(r => setTimeout(r, 700));
      let d;
      try { d = await (await fetch(`/api/assistant/${id}?after=${after}`)).json(); } catch (e) { continue; }
      if (d.error) { thinking.remove(); add('assistant', '⚠ ' + d.error); return; }
      after = d.next;
      const lines = d.events.map(describe).filter(Boolean);
      if (lines.length) thinking.textContent = '… ' + lines[lines.length - 1];
      if (d.done) {
        thinking.remove();
        const r = d.result || {};
        add('assistant', r.answer || '—');
        if (cards && r.proposals && r.proposals.length) cards.merge(r.proposals, true);
        if (T.staff && r.run_id) {
          const a = document.createElement('a');
          a.href = `/ai/runs/${encodeURIComponent(r.run_id)}`;
          a.className = 'qa-msg event';
          a.textContent = '🧭 ' + T.why;
          log.appendChild(a);
          log.scrollTop = log.scrollHeight;
        }
        return;
      }
    }
  }

  async function submit() {
    const text = input.value.trim();
    if (busy || !text) return;
    busy = true;
    send.disabled = true;
    add('user', text);
    input.value = '';
    input.style.height = '';
    const thinking = add('event', '… ' + T.thinking);
    try {
      const r = await fetch('/api/assistant', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ message: text }) });
      const d = await r.json();
      if (!r.ok) throw new Error(d.error || r.status);
      await poll(d.run_id, thinking);
    } catch (e) {
      thinking.remove();
      add('assistant', '⚠ ' + T.error + ': ' + e.message);
    } finally {
      busy = false;
      send.disabled = false;
      input.focus();
    }
  }

  fab.addEventListener('click', () => (box.hidden ? open() : close()));
  box.querySelector('.qa-close').addEventListener('click', close);
  form.addEventListener('submit', e => { e.preventDefault(); submit(); });
  input.addEventListener('keydown', e => {
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); submit(); }
    if (e.key === 'Escape') close();
  });
  input.addEventListener('input', () => { input.style.height = ''; input.style.height = Math.min(input.scrollHeight, 160) + 'px'; });
  document.addEventListener('keydown', e => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); box.hidden ? open() : input.focus(); }
  });
  if (wasOpen()) open();
  if (window.LVoice) {
    const mic = document.getElementById('qa-mic');
    window.LVoice.attach(mic, input, (msg, warn, res) => {
      mic.title = msg;
      if (warn || (res && res.note)) add('assistant', msg + (res && res.note ? ' ' + res.note.url : ''));
    });
  }
})();
