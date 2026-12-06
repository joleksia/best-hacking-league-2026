/* Assistant chat: starts a run, polls its events (route, tools, verification, decisions). */
(function () {
  const T = window.AST;
  const log = document.getElementById('log');
  const form = document.getElementById('chatform');
  const input = document.getElementById('msg');
  const props = document.getElementById('props');
  let busy = false;

  function add(cls, text) {
    const d = document.createElement('div');
    d.className = 'msg ' + cls;
    d.textContent = text;
    log.appendChild(d);
    log.scrollTop = log.scrollHeight;
    return d;
  }

  const cards = window.LCards ? window.LCards.make(props, T, { onNote: n => add('event', n) }) : null;
  if (cards && (window.AST_PENDING || []).length) cards.merge(window.AST_PENDING, false);

  function describe(ev) {
    switch (ev.type) {
      case 'understand': return `✦ ${ev.method}: ${(ev.actions || []).join(', ') || ev.kind} (${ev.language})`;
      case 'plan': return `☰ ${ev.steps} · ❓ ${ev.issues}`;
      case 'proposal': return `  ✎ #${ev.proposal.id} ${ev.proposal.summary}`;
      case 'verify': return `⚖ ${T.verify}: ${ev.count}`;
      case 'mode': return ev.mode === 'rules' ? `⚠ ${T.rules}` : null;
      default: return null;
    }
  }

  async function poll(id, thinking) {
    let after = 0;
    const shown = {};
    for (;;) {
      await new Promise(r => setTimeout(r, 700));
      let d;
      try { d = await (await fetch(`/api/assistant/${id}?after=${after}`)).json(); } catch (e) { continue; }
      if (d.error) { thinking.remove(); add('assistant', '⚠ ' + d.error); break; }
      after = d.next;
      for (const ev of d.events) {
        const text = describe(ev);
        if (text) add('event', text);
        if (ev.proposal) shown[ev.proposal.id] = ev.proposal;
      }
      const list = Object.values(shown);
      if (cards && list.length) cards.merge(list, false);
      if (d.done) {
        thinking.remove();
        add('assistant', (d.result && d.result.answer) || '—');
        if (T.staff && d.result && d.result.run_id) {
          const a = document.createElement('a');
          a.href = `/ai/runs/${encodeURIComponent(d.result.run_id)}`;
          a.className = 'msg event';
          a.textContent = '🧭 ' + T.why;
          log.appendChild(a);
          log.scrollTop = log.scrollHeight;
        }
        if (cards && d.result && d.result.proposals && d.result.proposals.length) cards.merge(d.result.proposals, true);
        break;
      }
    }
  }

  async function send(text) {
    if (busy || !text.trim()) return;
    busy = true;
    document.getElementById('send').disabled = true;
    add('user', text);
    input.value = '';
    const thinking = add('event', '… ' + T.thinking);
    try {
      const r = await fetch('/api/assistant', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ message: text }) });
      const d = await r.json();
      if (!r.ok) throw new Error(d.error || r.status);
      await poll(d.run_id, thinking);
    } catch (e) {
      thinking.remove();
      add('assistant', '⚠ ' + T.error + ': ' + e.message);
    } finally {
      busy = false;
      document.getElementById('send').disabled = false;
      input.focus();
    }
  }

  form.addEventListener('submit', e => { e.preventDefault(); send(input.value); });
  input.addEventListener('keydown', e => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(input.value); } });
  document.querySelectorAll('.chip').forEach(c => c.addEventListener('click', () => send(c.dataset.q)));
  log.scrollTop = log.scrollHeight;
  // speech to text: the transcript goes into the box, the person checks it and sends
  if (window.LVoice) {
    window.LVoice.attach(document.getElementById('mic'), input, (msg, warn, res) => {
      if (warn || (res && res.note)) add('assistant', msg + (res && res.note ? ' ' + res.note.url : ''));
      else document.getElementById('mic').title = msg;
    });
  }
})();
