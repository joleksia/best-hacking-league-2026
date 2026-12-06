/* Floating assistant on every page: the button in the bottom-right corner opens a chat bar at the bottom.
   Same router, same per-person conversation and same rules as the Assistant page (POST /api/assistant). */
(function () {
  var T = window.QA;
  var fab = document.getElementById('qa-fab');
  var box = document.getElementById('qa');
  if (!T || !fab || !box) return;
  var log = document.getElementById('qa-log');
  var form = document.getElementById('qa-form');
  var input = document.getElementById('qa-input');
  var send = document.getElementById('qa-send');
  var busy = false, loaded = false;

  function remember(open) { try { sessionStorage.setItem('qa-open', open ? '1' : '0'); } catch (e) { /* storage blocked */ } }
  function wasOpen() { try { return sessionStorage.getItem('qa-open') === '1'; } catch (e) { return false; } }

  function scroll() { log.hidden = false; log.scrollTop = log.scrollHeight; }
  function add(cls, text) {
    var d = document.createElement('div');
    d.className = 'qa-msg ' + cls;
    d.textContent = text;
    log.appendChild(d);
    scroll();
    return d;
  }

  // one exchange from the server: answer lines, then the Force button or the Approvals link, then the meta line
  function answer(m) {
    var d = add('assistant', (m.lines || []).join('\n') || '—');
    if (m.kind === 'confirm' && m.recipe) {
      var f = document.createElement('form');
      f.method = 'post';
      f.action = '/assistant/force';
      f.style.marginTop = '.4rem';
      [['recipe', m.recipe], ['args', JSON.stringify(m.args || {})]].forEach(function (kv) {
        var i = document.createElement('input');
        i.type = 'hidden'; i.name = kv[0]; i.value = kv[1];
        f.appendChild(i);
      });
      var b = document.createElement('button');
      b.className = 'btn danger sm';
      b.textContent = T.force;
      f.appendChild(b);
      d.appendChild(f);
    } else if (m.kind === 'plan_queued') {
      var a = document.createElement('a');
      a.className = 'btn sm sec';
      a.href = '/approvals';
      a.style.marginTop = '.4rem';
      a.textContent = T.approvals + ' →';
      d.appendChild(document.createElement('br'));
      d.appendChild(a);
    }
    add('event', (m.label || m.kind) + (m.model ? ' · ' + m.model : ''));
  }

  function loadHistory() {
    if (loaded) return;
    loaded = true;
    fetch('/api/assistant').then(function (r) { return r.json(); }).then(function (d) {
      (d.messages || []).forEach(function (m) { add('user', m.text); answer(m); });
    }).catch(function () { /* start empty */ });
  }

  function open() {
    box.hidden = false;
    fab.setAttribute('aria-expanded', 'true');
    document.body.classList.add('qa-open');
    remember(true);
    loadHistory();
    setTimeout(function () { input.focus(); }, 0);
  }
  function close() {
    box.hidden = true;
    fab.setAttribute('aria-expanded', 'false');
    document.body.classList.remove('qa-open');
    remember(false);
    fab.focus();
  }

  function submit() {
    var text = input.value.trim();
    if (busy || !text) return;
    busy = true;
    send.disabled = true;
    add('user', text);
    input.value = '';
    input.style.height = '';
    var thinking = add('event', '… ' + T.thinking);
    fetch('/api/assistant', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text: text }) })
      .then(function (r) {
        if (r.status === 404) {   // the page is newer than the running server: say how to fix it
          throw new Error(T.old && T.old !== 'qa_old_server' ? T.old :
            'The server is running older code: stop it (make stop) and start it again (make).');
        }
        return r.text().then(function (body) {
          var d = null;
          try { d = JSON.parse(body); } catch (e) { /* an HTML error page */ }
          if (!r.ok || !d) throw new Error((d && d.error) || ('HTTP ' + r.status + (r.status >= 500 ? ' (server error: see the terminal running make)' : '')));
          return d;
        });
      })
      .then(function (d) { thinking.remove(); answer(d); })
      .catch(function (e) { thinking.remove(); add('assistant', '⚠ ' + T.error + ': ' + e.message); })
      .then(function () { busy = false; send.disabled = false; input.focus(); });
  }

  fab.addEventListener('click', function () { box.hidden ? open() : close(); });
  box.querySelector('.qa-close').addEventListener('click', close);
  form.addEventListener('submit', function (e) { e.preventDefault(); submit(); });
  input.addEventListener('keydown', function (e) {
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); submit(); }
    if (e.key === 'Escape') close();
  });
  input.addEventListener('input', function () { input.style.height = ''; input.style.height = Math.min(input.scrollHeight, 160) + 'px'; });
  document.addEventListener('keydown', function (e) {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); box.hidden ? open() : input.focus(); }
  });
  if (wasOpen()) open();
  if (window.LVoice) {
    var mic = document.getElementById('qa-mic');
    window.LVoice.attach(mic, input, function (msg, bad) { mic.title = msg; if (bad) add('assistant', msg); });
  }
})();
