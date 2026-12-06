"""Step 9: speech to text chain (Q19): cloud -> whisper.cpp -> voice note; nothing is lost, nothing is guessed."""
import json
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from fastapi.testclient import TestClient

from v2 import clock, db, seed
from v2.ai import speech
from v2.web.app import create_app

NOW = datetime(2026, 12, 6, 12, 0, 0)
WAV = b"RIFF" + b"\0" * 40 + b"\1\2" * 16000          # 1 s of 16 kHz mono


class Whisper(BaseHTTPRequestHandler):
    """A stand-in whisper.cpp server: POST /inference -> {"text": ...}."""
    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if self.path != "/inference":
            self.send_response(404); self.end_headers(); return
        body = json.dumps({"text": " Zwolnij Martę Nowak. "}).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b"whisper.cpp server")

    def log_message(self, *a):
        pass


@pytest.fixture
def whisper_url():
    srv = HTTPServer(("127.0.0.1", 0), Whisper)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


@pytest.fixture
def env(tmp_path, monkeypatch):
    clock.set_now(NOW)
    monkeypatch.setattr(speech, "VOICE_DIR", tmp_path / "voice")
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    path = tmp_path / "s.db"
    conn = db.connect(path)
    ids = seed.seed(conn, NOW)
    ewa = dict(conn.execute("SELECT * FROM people WHERE id = ?", (ids["ewa"],)).fetchone())
    yield conn, ids, ewa, path
    clock.set_now(None)


def test_chain_is_cloud_then_whisper_cpp(env, monkeypatch):
    conn, *_ = env
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    monkeypatch.setenv("STT_WHISPERCPP_URL", "http://127.0.0.1:8080")
    assert [e["tier"] for e in speech.status(conn)] == ["cloud", "local", "voice_note"]
    from v2.ai import llm
    monkeypatch.setattr(llm, "online", lambda: False)        # network cable out: no cloud speech
    assert [e["tier"] for e in speech.status(conn)] == ["local", "voice_note"]


def test_whisper_cpp_transcribes(env, monkeypatch, whisper_url):
    conn, ids, ewa, _ = env
    monkeypatch.setenv("STT_WHISPERCPP_URL", whisper_url)
    out = speech.transcribe(conn, WAV, ewa)
    assert out["text"] == "Zwolnij Martę Nowak." and out["tier"] == "local"


def test_nothing_answers_keeps_a_voice_note(env, monkeypatch):
    conn, ids, ewa, _ = env
    monkeypatch.setenv("STT_WHISPERCPP_URL", "http://127.0.0.1:9")          # nothing listens there
    out = speech.transcribe(conn, WAV, ewa, incident_id=ids["incident"])
    assert out["tier"] == "voice_note" and out["errors"]
    assert (speech.VOICE_DIR / out["note"]["file"]).read_bytes() == WAV
    assert conn.execute("SELECT COUNT(*) FROM log WHERE kind = 'voice_note'").fetchone()[0] == 1


def test_voice_endpoint_and_playback(env, monkeypatch, whisper_url):
    conn, ids, ewa, path = env
    client = TestClient(create_app(path, run_autopilot=False))
    client.post("/login", data={"person_id": ids["ewa"], "pin": "1234"})
    monkeypatch.setenv("STT_WHISPERCPP_URL", whisper_url)
    r = client.post("/api/voice", files={"audio": ("audio.wav", WAV, "audio/wav")})
    assert r.json()["text"] == "Zwolnij Martę Nowak."
    monkeypatch.setenv("STT_WHISPERCPP_URL", "off")
    note = client.post("/api/voice", files={"audio": ("audio.wav", WAV, "audio/wav")}).json()["note"]
    assert client.get(note["url"]).content == WAV
    assert "<audio" in client.get("/log").text
    assert client.post("/api/voice", files={"audio": ("a.wav", b"", "audio/wav")}).status_code == 400
    client.cookies.clear()
    client.post("/login", data={"person_id": ids["anna"], "pin": "1234"})
    assert client.get(note["url"]).status_code == 403
