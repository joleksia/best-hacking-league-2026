/* Speech to text for the chat boxes (assistant page and floating assistant).
   Records with MediaRecorder (needs https or localhost) or, on phones over plain http, the phone's own
   recorder (<input type=file capture>). Every recording is converted here to 16 kHz mono WAV, sent to
   /api/assistant/voice (cloud → local whisper → voice note) and the transcript is put into the text box,
   so the person can check it before sending. */
(function () {
  const T = window.VOICE_T || {};

  async function toWav16k(blob) {
    const AC = window.AudioContext || window.webkitAudioContext;
    const ac = new AC();
    const raw = await blob.arrayBuffer();
    const decoded = await new Promise((res, rej) => ac.decodeAudioData(raw, res, rej));
    if (ac.close) ac.close();
    const rate = 16000;
    const off = new OfflineAudioContext(1, Math.max(1, Math.ceil(decoded.duration * rate)), rate);
    const src = off.createBufferSource();
    src.buffer = decoded;
    src.connect(off.destination);
    src.start();
    const data = (await off.startRendering()).getChannelData(0);
    const buf = new ArrayBuffer(44 + data.length * 2);
    const v = new DataView(buf);
    const w = (o, s) => { for (let i = 0; i < s.length; i++) v.setUint8(o + i, s.charCodeAt(i)); };
    w(0, 'RIFF'); v.setUint32(4, 36 + data.length * 2, true); w(8, 'WAVE'); w(12, 'fmt ');
    v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true); v.setUint32(24, rate, true);
    v.setUint32(28, rate * 2, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true); w(36, 'data');
    v.setUint32(40, data.length * 2, true);
    for (let i = 0; i < data.length; i++) {
      const s = Math.max(-1, Math.min(1, data[i]));
      v.setInt16(44 + i * 2, s < 0 ? s * 0x8000 : s * 0x7fff, true);
    }
    return new Blob([buf], { type: 'audio/wav' });
  }

  async function upload(blob, name) {
    const fd = new FormData();
    fd.append('audio', blob, name);
    const r = await fetch('/api/assistant/voice', { method: 'POST', body: fd });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.error || r.status);
    return j;
  }

  async function handle(blob, ext, textarea, info) {
    info(T.busy || '…');
    let wav = blob, name = 'audio.' + ext;
    try { wav = await toWav16k(blob); name = 'audio.wav'; } catch (e) { /* send the original; the server engines decode it */ }
    try {
      const res = await upload(wav, name);
      if (res.text) {
        textarea.value = (textarea.value ? textarea.value.trimEnd() + ' ' : '') + res.text;
        textarea.dispatchEvent(new Event('input'));
        textarea.focus();
        info((T.done || '{engine}').replace('{engine}', res.engine || res.tier), false, res);
      } else {
        info(T.note || 'voice note', true, res);
      }
    } catch (e) {
      info((T.error || 'error') + ': ' + e.message, true);
    }
  }

  function attach(btn, textarea, info) {
    if (!btn || !textarea) return;
    info = info || ((m) => { btn.title = m; });
    let rec = null, chunks = [];
    const live = !!(window.isSecureContext && navigator.mediaDevices && window.MediaRecorder);
    let picker = null;
    if (!live) {   // phones on the local network over http: use the phone's recorder app
      picker = document.createElement('input');
      picker.type = 'file'; picker.accept = 'audio/*'; picker.setAttribute('capture', ''); picker.hidden = true;
      btn.after(picker);
      picker.addEventListener('change', () => {
        const f = picker.files && picker.files[0];
        if (f) handle(f, (f.name.split('.').pop() || 'wav').toLowerCase(), textarea, info);
        picker.value = '';
      });
    }
    btn.addEventListener('click', async () => {
      if (picker) { picker.click(); return; }
      if (rec && rec.state === 'recording') { rec.stop(); return; }
      let stream;
      try { stream = await navigator.mediaDevices.getUserMedia({ audio: true }); }
      catch (e) { info(T.denied || 'microphone blocked', true); return; }
      chunks = [];
      rec = new MediaRecorder(stream);
      rec.ondataavailable = e => { if (e.data.size) chunks.push(e.data); };
      rec.onstop = () => {
        stream.getTracks().forEach(t => t.stop());
        btn.classList.remove('rec');
        const type = rec.mimeType || 'audio/webm';
        handle(new Blob(chunks, { type }), type.includes('mp4') ? 'm4a' : type.includes('ogg') ? 'ogg' : 'webm', textarea, info);
      };
      rec.start();
      btn.classList.add('rec');
      info(T.start || '●');
    });
  }

  window.LVoice = { attach, toWav16k };
})();
