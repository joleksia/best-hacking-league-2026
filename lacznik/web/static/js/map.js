/* Map: PSP refuge points for all of Poland (server-side clustering), active sites, warehouses.
   Online: OpenStreetMap tiles. Offline: voivodeship outlines (Natural Earth) + the points themselves. */
(function () {
  const T = window.MAPT;
  const map = L.map('map', { preferCanvas: true, zoomControl: true }).setView([52.07, 19.4], 6);
  const canvas = L.canvas({ padding: 0.3 });
  let tileErrors = 0;
  const tiles = L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
    maxZoom: 19, attribution: '© OpenStreetMap contributors · PSP: gdziesieukryc.pl (CC BY 4.0) · Natural Earth'
  }).addTo(map);
  tiles.on('tileerror', () => { if (++tileErrors === 3) document.getElementById('offline').style.display = 'block'; });
  tiles.on('tileload', () => { tileErrors = 0; document.getElementById('offline').style.display = 'none'; });

  fetch('/api/poland.geojson').then(r => r.json()).then(g => {
    L.geoJSON(g, { style: { color: '#33415c', weight: 1, fill: true, fillColor: '#f7f9fc', fillOpacity: 0.25 },
      interactive: false }).addTo(map).bringToBack();
  });

  const shelterLayer = L.layerGroup().addTo(map);
  const siteLayer = L.layerGroup().addTo(map);
  const colors = { 'Całodobowa': '#1e7d3a', 'Określone godziny': '#1f5fbf', 'Na żądanie': '#8a97a8' };
  const panel = document.getElementById('panel');
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  let sitesData = [];
  let timer = null;

  function params() {
    const b = map.getBounds();
    const p = new URLSearchParams({ south: b.getSouth(), west: b.getWest(), north: b.getNorth(), east: b.getEast(),
      zoom: map.getZoom(), availability: document.getElementById('avail').value,
      q: document.getElementById('q').value.trim(), voivodeship: document.getElementById('voiv').value });
    return p.toString();
  }

  function loadShelters() {
    fetch('/api/shelters?' + params()).then(r => r.json()).then(d => {
      shelterLayer.clearLayers();
      document.getElementById('count').textContent = d.total + ' ' + T.points + (d.mode === 'clusters' ? ' · ' + T.clusters : '');
      if (d.mode === 'clusters') {
        d.clusters.forEach(c => {
          const size = Math.round(18 + Math.min(26, Math.sqrt(c.n) * 1.6));
          const m = L.marker([c.lat, c.lon], { icon: L.divIcon({ className: '', html: `<div class="cluster-icon" style="width:${size}px;height:${size}px">${c.n}</div>`, iconSize: [size, size] }) });
          m.on('click', () => map.setView([c.lat, c.lon], Math.min(map.getZoom() + 2, 17)));
          shelterLayer.addLayer(m);
        });
      } else {
        d.points.forEach(p => {
          const m = L.circleMarker([p.lat, p.lon], { renderer: canvas, radius: p.active ? 7 : 5, weight: p.active ? 3 : 1,
            color: p.active ? '#e8a317' : '#fff', fillColor: colors[p.availability] || '#8a97a8', fillOpacity: 0.9 });
          m.on('click', () => showShelter(p.id));
          shelterLayer.addLayer(m);
        });
      }
    });
  }

  function showShelter(id) {
    fetch('/api/shelters/' + encodeURIComponent(id)).then(r => r.json()).then(s => {
      const note = s.availability === 'Na żądanie' ? `<div class="muted" style="font-size:.8rem">${esc(T.not_guaranteed)}</div>` : '';
      const active = (s.sites || []).map(x => `<div><span class="badge b-${esc(x.status)}">${esc(x.status)}</span> ${esc(x.project_name)} · ${x.occupancy}/${x.capacity}</div>`).join('');
      panel.innerHTML = `<h2>${esc(s.address || s.id)}</h2><div class="mono muted">${esc(s.id)}</div>
        <dl class="kv" style="margin-top:.5rem"><dt>${esc(T.gmina)}</dt><dd>${esc(s.gmina || '—')}</dd>
        <dt>${esc(T.availability)}</dt><dd><span class="badge" style="background:${colors[s.availability]}22">${esc(s.availability)}</span></dd>
        <dt>GPS</dt><dd class="mono">${s.lat.toFixed(5)}, ${s.lon.toFixed(5)}</dd></dl>${note}
        ${active ? `<h3>${esc(T.active_in)}</h3>${active}` : ''}`;
      const tpl = document.getElementById('tpl-attach');
      if (tpl && tpl.content.firstElementChild) {
        const node = tpl.content.cloneNode(true);
        node.querySelector('input[name=shelter_id]').value = s.id;
        panel.appendChild(node);
      }
    });
  }

  function showSite(s) {
    const fc = (s.forecast || []).map(f => `<div class="supply"><span>${esc(f.item)}</span><span class="badge b-${esc(f.status)}">${f.hours_left == null ? '∞' : f.hours_left + ' h'}${f.incoming ? ' · +' + f.incoming : ''}</span></div>`).join('');
    const hist = (s.history || []).map(h => `<div style="font-size:.8rem">${esc(h.ts.slice(5, 16))} · ${h.occupancy} (${h.vulnerable}) · ${esc(h.reporter || '')}</div>`).join('');
    panel.innerHTML = `<h2>${esc(s.name)}</h2><div class="muted" style="font-size:.85rem">${esc(s.project_name)} · PSP ${esc(s.shelter_id || '—')}</div>
      <dl class="kv" style="margin-top:.5rem"><dt>${esc(T.occupancy)}</dt><dd><b>${s.occupancy}/${s.capacity}</b> (${s.fill_pct}%)</dd>
      <dt>${esc(T.vulnerable)}</dt><dd>${s.vulnerable}</dd><dt>${esc(T.team)}</dt><dd>${esc(s.team_name || '—')}</dd>
      <dt>${esc(T.manager)}</dt><dd>${esc(s.manager_name || '—')}</dd><dt>${esc(T.power)}</dt><dd>${esc(s.power)}</dd></dl>
      <h3>${esc(T.supplies)}</h3>${fc || '—'}<h3>${esc(T.history)}</h3>${hist || '—'}`;
    const node = document.getElementById('tpl-site').content.cloneNode(true);
    node.querySelector('form.occ').action = '/sites/' + s.id + '/occupancy';
    const res = node.querySelector('form.res');
    if (res) res.querySelector('input[name=site_id]').value = s.id;
    const upd = node.querySelector('form.upd');
    if (upd) upd.action = '/sites/' + s.id + '/update';
    panel.appendChild(node);
  }

  function loadSites() {
    fetch('/api/sites').then(r => r.json()).then(d => {
      siteLayer.clearLayers();
      sitesData = d.sites;
      d.sites.filter(s => s.lat != null).forEach(s => {
        const m = L.marker([s.lat, s.lon], { zIndexOffset: 1000, icon: L.divIcon({ className: '',
          html: `<div class="site-icon" style="width:38px;height:24px">${s.fill_pct}%</div>`, iconSize: [38, 24] }) });
        m.on('click', () => showSite(s));
        m.bindTooltip(s.name);
        siteLayer.addLayer(m);
      });
      d.warehouses.filter(w => w.lat != null).forEach(w => {
        const m = L.marker([w.lat, w.lon], { icon: L.divIcon({ className: '', html: '<div class="wh-icon" style="width:22px;height:22px">▦</div>', iconSize: [22, 22] }) });
        m.bindTooltip(T.warehouse + ': ' + w.name);
        siteLayer.addLayer(m);
      });
    });
  }

  function fitSites() {
    const pts = sitesData.filter(s => s.lat != null).map(s => [s.lat, s.lon]);
    if (pts.length) map.fitBounds(L.latLngBounds(pts).pad(0.6), { maxZoom: 15 });
  }

  map.on('moveend', () => { clearTimeout(timer); timer = setTimeout(loadShelters, 150); });
  ['avail', 'voiv'].forEach(id => document.getElementById(id).addEventListener('change', loadShelters));
  document.getElementById('q').addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(loadShelters, 350); });
  document.getElementById('fit').addEventListener('click', fitSites);
  loadSites();
  loadShelters();
})();
