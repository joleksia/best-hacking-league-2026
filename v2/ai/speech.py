"""Speech to text (TREE 2, Q19): cloud first when online, then whisper.cpp, then a voice note.

    STT_CLOUD=openrouter:google/gemini-3.1-flash-lite   audio-input chat model on OpenRouter (input_audio);
                                                         openrouter-stt:<model> uses /audio/transcriptions; off = none
    STT_WHISPERCPP_URL=http://127.0.0.1:8080,http://127.0.0.1:2022   whisper.cpp servers, tried in order
    STT_WHISPERCPP_PATH=/inference                       only if the server was started with another path
    STT_LANGUAGE=                                        language hint (pl, en, uk); empty = detect

1. cloud: skipped when the "no cloud" switch is on or OPENROUTER_API_KEY is missing;
2. whisper.cpp: a local server (whisper-server, POST /inference); v1's in-process Python whisper engines are gone,
   whisper.cpp is enough (Q19);
3. nothing answers: the recording is kept as a voice note in the log (a supervisor can play it) and the person
   types the message. Nothing is lost and nothing is guessed.

The browser sends 16 kHz mono WAV (web/static/voice.js converts whatever the microphone produced). Kept from v1.
"""
from __future__ import annotations

import base64
import os
import re
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Callable

import httpx

from .. import db
from ..tools.base import log

VOICE_DIR = db.DATA_DIR / "voice"
MAX_BYTES = 12 * 1024 * 1024
AUDIO_TYPES = {"wav": "audio/wav", "mp3": "audio/mpeg", "m4a": "audio/mp4", "ogg": "audio/ogg", "webm": "audio/webm",
               "aac": "audio/aac", "flac": "audio/flac"}
PROMPT = ("Transcribe this audio exactly as spoken, in its original language (usually Polish, English or Ukrainian). "
          "Output only the transcript, without comments, quotes or translation. If there is no speech, output nothing.")


class STTError(Exception):
    pass


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


# ---------------------------------------------------------------- cloud
def _openrouter_chat(model: str, wav: bytes, lang: str | None, fmt: str = "wav") -> str:
    key = _env("OPENROUTER_API_KEY")
    if not key:
        raise STTError("OPENROUTER_API_KEY not set")
    base = _env("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1").rstrip("/")
    hint = f" The speaker most likely uses the language with code '{lang}'." if lang else ""
    body = {"model": model, "temperature": 0, "max_tokens": 2000,
            "messages": [{"role": "user", "content": [
                {"type": "text", "text": PROMPT + hint},
                {"type": "input_audio", "input_audio": {"data": base64.b64encode(wav).decode(), "format": fmt}}]}]}
    with httpx.Client(timeout=float(_env("STT_TIMEOUT", "60"))) as c:
        r = c.post(f"{base}/chat/completions", json=body,
                   headers={"Authorization": f"Bearer {key}", "X-Title": "Lacznik"})
    if r.status_code >= 400:
        raise STTError(f"HTTP {r.status_code}: {r.text[:200]}")
    msg = (r.json().get("choices") or [{}])[0].get("message") or {}
    content = msg.get("content")
    if isinstance(content, list):
        content = " ".join(p.get("text", "") for p in content if isinstance(p, dict))
    return str(content or "").strip()


def _openrouter_stt(model: str, wav: bytes, lang: str | None, fmt: str = "wav") -> str:
    key = _env("OPENROUTER_API_KEY")
    if not key:
        raise STTError("OPENROUTER_API_KEY not set")
    base = _env("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1").rstrip("/")
    body: dict[str, Any] = {"model": model, "input_audio": {"data": base64.b64encode(wav).decode(), "format": fmt}}
    if lang:
        body["language"] = lang
    with httpx.Client(timeout=float(_env("STT_TIMEOUT", "60"))) as c:
        r = c.post(f"{base}/audio/transcriptions", json=body, headers={"Authorization": f"Bearer {key}"})
    if r.status_code >= 400:
        raise STTError(f"HTTP {r.status_code}: {r.text[:200]}")
    return str(r.json().get("text") or "").strip()


_WCPP_PATHS = ("/inference", "/v1/audio/transcriptions", "/audio/transcriptions")
_wcpp_found: dict[str, str] = {}     # server → the transcription path that worked


def _discover_paths(c: httpx.Client, base: str) -> list[str]:
    """whisper.cpp's start page shows its inference path (it can be changed with --inference-path /
    --request-path); read it instead of guessing."""
    try:
        html = c.get(base + "/", timeout=5).text
    except httpx.HTTPError:
        return []
    found = re.findall(r'(?:action="|https?://[\w.\-]+:\d+)(/[A-Za-z0-9_./\-]+)', html)
    return [p for p in dict.fromkeys(found) if not p.endswith((".js", ".css", ".html", ".ico", ".png")) and p != "/load"]


def _whispercpp(url: str, wav: bytes, lang: str | None, fmt: str = "wav") -> str:
    base = url.rstrip("/")
    # whisper.cpp's server assumes English unless told otherwise: ask it to detect the language.
    # "model" is ignored by whisper.cpp and keeps OpenAI-style servers on the same path happy.
    data = {"response_format": "json", "temperature": "0.0", "language": lang or "auto", "model": "whisper-1"}
    queue = [p for p in (_wcpp_found.get(base), _env("STT_WHISPERCPP_PATH"), *_WCPP_PATHS) if p]
    tried: list[str] = []
    discovered = False
    discovered_paths: set[str] = set()
    with httpx.Client(timeout=float(_env("STT_LOCAL_TIMEOUT", "120"))) as c:
        while queue:
            path = queue.pop(0)
            if path in tried:
                continue
            tried.append(path)
            r = c.post(base + path, data=data, files={"file": (f"audio.{fmt}", wav, f"audio/{fmt}")})
            if r.status_code in (404, 405):
                if not discovered:
                    discovered = True
                    found = _discover_paths(c, base)
                    discovered_paths.update(found)
                    queue = found + queue
                continue
            if r.status_code >= 400:
                raise STTError(f"HTTP {r.status_code} at {path}: {r.text[:200]}")
            _wcpp_found[base] = path
            try:
                return str(r.json().get("text") or "").strip()
            except ValueError:
                return r.text.strip()       # response_format=text servers
    hint = ("the server's own page names one of these paths, so the route exists: whisper.cpp reports some "
            "processing errors as 404 — look at the whisper-server terminal") if discovered_paths & set(tried) else \
        "set STT_WHISPERCPP_PATH to the server's --inference-path"
    raise STTError(f"no transcription on {base} (tried {', '.join(tried)}); {hint}")


Engine = tuple[str, str, Callable[..., str]]   # (tier, label, fn(audio, language, format))


def engines(cloud_off: bool = False) -> list[Engine]:
    """The chain in order. Labels are shown in Settings and the log."""
    out: list[Engine] = []
    cloud = _env("STT_CLOUD", "openrouter:google/gemini-3.1-flash-lite")
    if cloud and cloud.lower() != "off" and not cloud_off and _env("OPENROUTER_API_KEY"):
        prov, _, model = cloud.partition(":")
        if prov == "openrouter":
            out.append(("cloud", cloud, lambda w, lg, f, m=model: _openrouter_chat(m, w, lg, f)))
        elif prov == "openrouter-stt":
            out.append(("cloud", cloud, lambda w, lg, f, m=model: _openrouter_stt(m, w, lg, f)))
    urls = [u.strip() for u in _env("STT_WHISPERCPP_URL", "http://127.0.0.1:8080,http://127.0.0.1:2022").split(",")
            if u.strip() and u.strip().lower() != "off"]
    out += [("local", f"whisper.cpp {u}", lambda w, lg, f, u=u: _whispercpp(u, w, lg, f)) for u in urls]
    return out


def save_voice_note(conn: sqlite3.Connection, audio: bytes, actor: dict, incident_id: int | None,
                    errors: list[str], fmt: str = "wav") -> dict:
    VOICE_DIR.mkdir(parents=True, exist_ok=True)
    fmt = fmt if fmt in AUDIO_TYPES else "wav"
    name = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}.{fmt}"
    (VOICE_DIR / name).write_bytes(audio)
    seconds = max(0.0, (len(audio) - 44) / 32000) if fmt == "wav" else 0.0       # 16 kHz, 16-bit mono
    with db.tx(conn):
        log(conn, actor, "voice_note", f"Voice note ({seconds:.0f} s) from {actor.get('name', '?')}, not transcribed "
            f"(no speech model answered): /voice/{name}", incident_id=incident_id,
            data={"voice_note": name, "seconds": round(seconds, 1), "stt_errors": errors[:4]})
    return {"file": name, "url": f"/voice/{name}", "seconds": round(seconds, 1)}


def transcribe(conn: sqlite3.Connection, audio: bytes, actor: dict, *, incident_id: int | None = None,
               lang: str | None = None, fmt: str = "wav") -> dict:
    """Run the chain. Returns {text, tier: cloud|local|voice_note, engine, ms, errors, note?}."""
    if not audio:
        raise STTError("empty recording")
    if len(audio) > MAX_BYTES:
        raise STTError("recording too long")
    from . import llm
    errors: list[str] = []
    for tier, label, fn in engines(cloud_off=not llm.online()):     # offline: straight to whisper.cpp
        t0 = time.time()
        try:
            text = fn(audio, lang or _env("STT_LANGUAGE") or None, fmt)
        except Exception as e:   # every engine failure falls through to the next one
            errors.append(f"{label}: {str(e)[:160]}")
            continue
        if text:
            return {"text": text, "tier": tier, "engine": label, "ms": int((time.time() - t0) * 1000), "errors": errors}
        errors.append(f"{label}: no speech recognised")
    note = save_voice_note(conn, audio, actor, incident_id, errors, fmt)
    return {"text": "", "tier": "voice_note", "engine": None, "ms": 0, "errors": errors, "note": note}


def status(conn: sqlite3.Connection) -> list[dict]:
    from . import llm
    return [{"tier": t, "engine": label} for t, label, _ in engines(cloud_off=not llm.online())] + \
        [{"tier": "voice_note", "engine": "—"}]


def voice_path(name: str) -> Path | None:
    p = (VOICE_DIR / name).resolve()
    if p.parent != VOICE_DIR.resolve() or p.suffix.lstrip(".") not in AUDIO_TYPES or not p.exists():
        return None
    return p
