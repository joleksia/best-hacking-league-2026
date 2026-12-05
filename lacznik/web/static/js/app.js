/* Notifications for every page: polls the laptop over the local network (no Internet needed),
   shows a toast and plays a short tone for new items; the bell opens the latest ones. */
(function () {
  if (!window.LZ || !window.LZ.loggedIn) return;
  const bell = document.getElementById('bell');
  const count = document.getElementById('bellcount');
  const panel = document.getElementById('npanel');
  const toasts = document.getElementById('toasts');
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const seenKey = 'lz_seen_notifications';
  let seen;
  try { seen = new Set(JSON.parse(sessionStorage.getItem(seenKey) || '[]')); } catch (e) { seen = new Set(); }
  let first = true;
  let audio = null;

  function beep(level) {
    try {
      audio = audio || new (window.AudioContext || window.webkitAudioContext)();
      const o = audio.createOscillator();
      const g = audio.createGain();
      o.frequency.value = level === 'critical' ? 880 : 660;
      g.gain.value = 0.06;
      o.connect(g); g.connect(audio.destination);
      o.start(); o.stop(audio.currentTime + (level === 'critical' ? 0.35 : 0.15));
    } catch (e) { /* audio needs a user gesture on some browsers */ }
    if (navigator.vibrate && level !== 'info') { try { navigator.vibrate(level === 'critical' ? [200, 80, 200] : 120); } catch (e) {} }
  }

  function toast(n) {
    const d = document.createElement('div');
    d.className = 'toast ' + (n.level || 'info');
    d.innerHTML = `<b>${esc(n.title)}</b>${esc(n.body || '')}`;
    if (n.link) { d.style.cursor = 'pointer'; d.onclick = () => { location.href = n.link; }; }
    toasts.appendChild(d);
    setTimeout(() => d.remove(), n.level === 'critical' ? 12000 : 7000);
  }

  async function poll() {
    try {
      const r = await fetch('/api/notifications');
      if (!r.ok) return;
      const d = await r.json();
      count.textContent = d.unread;
      count.style.display = d.unread ? 'inline' : 'none';
      const fresh = d.items.filter(n => !seen.has(n.id));
      if (!first) fresh.slice(0, 3).forEach(n => { toast(n); beep(n.level); });
      fresh.forEach(n => seen.add(n.id));
      sessionStorage.setItem(seenKey, JSON.stringify([...seen].slice(-200)));
      first = false;
      if (panel.classList.contains('open')) render(d.items);
    } catch (e) { /* laptop unreachable: keep trying */ }
  }

  function render(items) {
    panel.innerHTML = (items.length ? items.map(n =>
      `<div class="n ${esc(n.level)}"><small class="muted">${esc(n.time)}</small> <b>${esc(n.title)}</b><div style="font-size:.85rem">${esc(n.body || '')}</div>${n.link ? `<a href="${esc(n.link)}">→</a>` : ''}</div>`).join('')
      : `<div class="n muted">${esc(LZ.t.noNotif)}</div>`) + `<div class="n"><a href="/notifications">${esc(LZ.t.all)}</a></div>`;
  }

  bell.addEventListener('click', async () => {
    panel.classList.toggle('open');
    if (panel.classList.contains('open')) {
      const d = await (await fetch('/api/notifications')).json();
      render(d.items);
      if (d.items.length) {
        await fetch('/api/notifications/read', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ids: d.items.map(n => n.id) }) });
        count.style.display = 'none';
      }
    }
  });
  document.addEventListener('click', e => { if (!panel.contains(e.target) && e.target !== bell && !bell.contains(e.target)) panel.classList.remove('open'); });
  poll();
  setInterval(poll, 5000);
})();
