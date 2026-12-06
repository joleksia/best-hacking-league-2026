# Demo guide

## Scenario options (pick one for the pitch)

All three use the same mechanics; the seeded data is option A.

**A. "Zimowy blackout" — winter blackout after an attack on the grid (seeded, recommended).**
December, −9 °C, Warsaw-Mokotów without power for 24 h+. Two PSP refuge points become warm shelters, one runs on a
generator. Why it lands with this jury: it is the season, it matches the challenge text (blackout, cyberattack, cloud
gone), and the cloud really disappears mid-demo. Hook line: *"Prąd zniknął, chmura zniknęła — a grafik wolontariuszy
nadal się układa."*

**B. "Gdzie się ukryć" — air-raid alert.**
Uses the map of 87,806 PSP refuge points and a striking number from the data: around Warsaw only **1.4%** of points
(111 of 7,875) are open 24 h; most are "on request", access not guaranteed. The system activates points, records
occupancy from phone reports and finds the nearest overflow points. Hook: *"Na mapie jest 7 875 punktów. Całodobowo
otwartych: 111."*

**C. "Powódź" — flood response.**
Sandbag and digging trainings created on the spot, skills granted when a supervisor marks participants as passed, then
immediately used for task assignment (the training → skill → assignment loop). Hook: *"Godzina szkolenia, a po niej
system wie, kogo wysłać na wał."*

## Hero moment (option A): pull the plug

The moment the jury should remember: **the cloud goes down on stage, and a phone in the audience still buzzes
with a correct, verified shift change.**

### Stage setup (do this before the slot)

1. A travel router (or the laptop's hotspot) **without Internet uplink**; laptop and 1–2 phones on it. Keep the
   laptop's second connection (or the venue Wi-Fi) for the cloud part, then cut it.
2. `.env` with API keys; run `python -m lacznik doctor` — all four roles should report `ok`.
3. `python -m lacznik reset` 10 minutes before the slot (scenario times are relative to now).
4. `python -m lacznik serve`; open the dashboard as **Tomasz Wójcik** (shelter manager). On a phone, scan the QR on
   the dashboard and log in as **Ołeh Kowalenko** (volunteer, Ukrainian UI). Optionally a second phone as **Maria
   Dąbrowska**.
5. JetBrains IDE with the **Lacznik** agent open in Air (`python -m lacznik install-acp`, restart the IDE).
6. Settings: autonomy **auto**, autopilot **off** during the pitch (trigger it by hand so timing is yours).

### 5-minute script

| Time | Action | Say (PL) |
|---|---|---|
| 0:00–0:30 | Dashboard: alerts | „Blackout, minus 9. Dwa schronienia, 164 osoby, 40 wrażliwych. System sam liczy: wody na 10 godzin, agregat na 5, Anna ma 14 godzin pracy w dobie i nocny dyżur przed sobą.” |
| 0:30–1:30 | Assistant (cloud): type or 🎤 say *„Znajdź zastępstwo za Annę Kowalską”* | „Model tylko czyta — zamienia zdanie na strukturę z nazwami. Dyżur Anny i zastępcę wybiera kod: twarde limity, potem ocena, przy wielu miejscach algorytm węgierski. Model z innej rodziny sprawdza, czy to jest to, o co prosiłem.” Show the ✅ line with the reason (*wynik 82/100 …*) and the *Dlaczego?* link (understanding → names → decision with the excluded people → verdict → rule); Ołeh's phone shows the new shift. |
| 1:30–2:15 | Click **Symuluj brak chmury** (or cut the uplink) | „Chmura zniknęła.” Pill turns to *AI: lokalnie*: Qwen3 8B reads, whisper small transcribes 🎤 on this laptop. Stop Ollama → pill turns amber; „Zamień Annę Kowalską na Ołeha Kowalenko” still works through the parser and waits for approval. „Decyzje nigdy nie zależały od modelu — dlatego nic się nie zmieniło.” (Before the slot: `ollama pull qwen3:8b`, whisper.cpp server running; diagram in docs/AI_MODES.md.) |
| 2:15–3:00 | **Sprawdź teraz** (Approvals) — the autopilot also runs by itself every 5 min | Michał's evening generator shift is swapped to Wiktor, water for Shelter A is reserved, urgent tasks get assignees — offline, guard-checked, logged. A supervisor's phone buzzes. |
| 3:00–3:45 | JetBrains Air: `/approvals` (or a request that needs approval) | „To samo jądro w IDE przez ACP. Decyzja wysokiego ryzyka zawsze czeka na człowieka — tu jest prośba o zgodę.” Approve. |
| 3:45–4:30 | Project → **Raport PDF**; then **Dziennik** | „Każde zdanie podsumowania wskazuje wpis w dzienniku. Liczby, których nie ma w cytowanych wpisach, są oznaczane. Dziennik to łańcuch SHA-256 — każda edycja jest widoczna.” |
| 4:30–5:00 | Close | „Model czyta, kod decyduje. Jedno wywołanie modelu zamiast kilkunastu, zero wymyślonych identyfikatorów, każda decyzja z uzasadnieniem — w przeglądarce, w IDE przez ACP i dla każdego klienta MCP. A bez żadnego modelu nadal chroni ludzi przed przemęczeniem.” |

Optional tamper demo for Q&A (shows the black box):
```bash
python -m lacznik tamper 60      # demo only: edits log entry #60 and runs the chain check
```
Reload **Dziennik**: the chain is reported broken at entry #60, and the PDF footer says so too. `python -m lacznik
reset` restores the demo.

### If something fails on stage

- Cloud model slow or failing → the failover moves to the next model; if all fail, rule mode answers. Keep talking:
  that *is* the point of the product.
- Phone cannot connect → the dashboard alone shows the same notifications (bell, top right).
- ACP agent not visible in Air → `python -m lacznik acp` must start without errors in a terminal; check
  `~/.jetbrains/acp.json` paths and restart the IDE.

## Questions the jury may ask

- *Why a second model?* The decisions are code; the remaining risk is a misread message. A verifier from another
  family (a model grading its own output tends to favour it) checks each step against the request and fresh database
  facts; the guard in code enforces the hard rules regardless of any model.
- *What does it do without AI?* Every decision (who, how much, from where, whether it may run) is deterministic code;
  models add language understanding and phrasing. Without them the parser reads common commands and the autopilot is
  unchanged. More answers: [PITCH.md](PITCH.md) §5.
- *Is personal data sent to the cloud?* No contact or health fields ever reach a model; tools return redacted
  views (name, role, skills, languages, fatigue).
- *Local hardware?* Any OpenAI-compatible local server works (Ollama, LM Studio, llama.cpp). The verifier only needs
  JSON output, so it can be a small model.
