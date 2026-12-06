/* Proposal cards in the chats (assistant page and floating assistant).
   Approve / reject without reloading the page: only the card you pressed changes, the others stay. Follow-up
   suggestions returned by the server (e.g. who takes the freed place) appear right after the card.
   Cards are kept by id, so a new answer updates existing cards instead of wiping them. */
(function () {
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  function make(container, T, opts) {
    const cards = new Map();          // id -> proposal (insertion order = display order)
    const cls = opts.dark ? 'qa-prop' : 'proposal';

    function html(p) {
      const v = (p.verdicts || []).map(x => `<span class="verdict ${esc(x.verdict)}" title="${esc(x.model || '')}">${esc(x.verifier)}: ${esc(x.verdict)}</span>`).join('');
      const g = (p.guard || []).length ? `<div class="card-guard">⛔ ${esc(p.guard.join('; '))}</div>` : '';
      const why = p.why ? `<div class="card-why">↳ ${esc(p.why)}</div>` : '';
      const btns = p.status === 'pending' && T.staff ? `<div class="btns">
        <button type="button" class="btn ok sm" data-act="approve">✓ ${esc(T.approve)}</button>
        <button type="button" class="btn danger sm" data-act="reject">✗ ${esc(T.reject)}</button></div>` : '';
      const tag = p.origin === 'suggestion' ? ' ❓' : '';
      return `<div class="${cls} ${esc(p.status)}" data-id="${p.id}"><div class="row between"><span class="sum">#${p.id} ${esc(p.summary)}${tag}</span>` +
        `<span class="badge b-${esc(p.status)}">${esc(p.status)}</span></div>${why}${g}<div class="verdicts">${v}</div>${btns}<div class="card-err"></div></div>`;
    }

    function draw() {
      const list = [...cards.values()];
      const pending = list.filter(p => p.status === 'pending').length;
      const all = pending >= 2 && T.staff ? `<div class="btns card-all"><button type="button" class="btn ok sm" data-act="all">✓✓ ${esc(T.approveAll)} (${pending})</button></div>` : '';
      container.innerHTML = all + list.map(html).join('');
      container.hidden = !list.length;
      if (opts.onChange) opts.onChange(list);
    }

    // newer answer: update cards we know, add new ones; drop finished cards that this answer does not mention
    function merge(list, keepPendingOnly) {
      const ids = new Set(list.map(p => p.id));
      if (keepPendingOnly) for (const [id, p] of cards) if (!ids.has(id) && p.status !== 'pending') cards.delete(id);
      for (const p of list) cards.set(p.id, { ...(cards.get(p.id) || {}), ...p });
      draw();
    }

    async function decide(id, act) {
      const el = container.querySelector(`[data-id="${id}"]`);
      if (el) el.querySelectorAll('button').forEach(b => { b.disabled = true; });
      try {
        const r = await fetch(`/api/proposals/${id}/${act}`, { method: 'POST', headers: { Accept: 'application/json' } });
        const d = await r.json();
        if (!r.ok) throw new Error(d.error || r.status);
        cards.set(id, { ...(cards.get(id) || {}), ...d.proposal });
        // follow-ups go right after the card that caused them
        const entries = [...cards.entries()];
        const at = entries.findIndex(([k]) => k === id);
        const extra = (d.followups || []).map(p => [p.id, p]);
        cards.clear();
        [...entries.slice(0, at + 1), ...extra, ...entries.slice(at + 1)].forEach(([k, v]) => cards.set(k, v));
        draw();
        if (opts.onNote) (d.notes || []).forEach(n => opts.onNote(n));
        return true;
      } catch (e) {
        draw();
        const again = container.querySelector(`[data-id="${id}"] .card-err`);
        if (again) again.textContent = '⚠ ' + (T.error || 'error') + ': ' + e.message;
        return false;
      }
    }

    container.addEventListener('click', async e => {
      const b = e.target.closest('button[data-act]');
      if (!b) return;
      if (b.dataset.act === 'all') {    // in creation order, so a step runs after the one it depends on
        const ids = [...cards.values()].filter(p => p.status === 'pending').map(p => p.id).sort((a, c) => a - c);
        b.disabled = true;
        for (const id of ids) if (cards.get(id) && cards.get(id).status === 'pending') await decide(id, 'approve');
        return;
      }
      const el = b.closest('[data-id]');
      if (el) decide(Number(el.dataset.id), b.dataset.act);
    });

    return { merge, draw, cards };
  }

  window.LCards = { make };
})();
