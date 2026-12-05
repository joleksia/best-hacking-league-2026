/* Assistant chat: starts a run, polls its events (route, tools, verification, decisions). */
(function () {
  const T = window.AST;
  const log = document.getElementById('log');
  const form = document.getElementById('chatform');
  const input = document.getElementById('msg');
  const props = document.getElementById('props');
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  let busy = false;

  function add(cls, text) {
    const d = document.createElement('div');
    d.className = 'msg ' + cls;
    d.textContent = text;
    log.appendChild(d);
    log.scrollTop = log.scrollHeight;
    return d;
  }

  function proposalHtml(p) {
    const v = (p.verdicts || []).map(x => `<span class="verdict ${esc(x.verdict)}" title="${esc(x.model || '')}">${esc(x.verifier)}: ${esc(x.verdict)}${x.reason ? ' — ' + esc(x.reason) : ''}</span>`).join('');
    const g = (p.guard || []).length ? `<div style="color:var(--red);font-size:.82rem">⛔ ${esc(p.guard.join('; '))}</div>` : '';
    const btns = p.status === 'pending' ? `<div class="btns" style="margin-top:.35rem">
      <form method="post" action="/proposals/${p.id}/approve" class="inline"><button class="btn ok sm">✓ ${esc(T.approve)}</button></form>
      <form method="post" action="/proposals/${p.id}/reject" class="inline"><button class="btn danger sm">✗ ${esc(T.reject)}</button></form></div>` : '';
    return `<div class="proposal ${esc(p.status)}"><div class="row between"><span class="sum">#${p.id} ${esc(p.summary)}</span><span class="badge b-${esc(p.status)}">${esc(p.status)}</span></div>${g}<div class="verdicts">${v}</div>${btns}</div>`;
  }

  function describe(ev) {
    switch (ev.type) {
      case 'route': return `→ ${T.route}: ${ev.agents.join(', ')} (${ev.language})`;
      case 'agent': return `● ${ev.agent}`;
      case 'tool': return `  ${ev.kind === 'write' ? '✎' : '⌕'} ${ev.agent}.${ev.tool}(${JSON.stringify(ev.args).slice(0, 120)})`;
      case 'verify': return `⚖ ${T.verify}: ${ev.count}`;
      case 'revise': return `↺ ${T.revise}: ${ev.agent} (${ev.count})`;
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
      if (list.length) props.innerHTML = list.map(proposalHtml).join('');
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
        if (d.result && d.result.proposals && d.result.proposals.length) props.innerHTML = d.result.proposals.map(proposalHtml).join('');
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
})();
