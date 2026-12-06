# Pitch talking points (Polish on stage, English notes)

Finals: **5 min pitch + 3 min Q&A, in Polish**. Pre-eliminations (12:00–13:00): presentation **and code**, so prepare
the 2-minute booth version and the 60-second code tour too (§3, §4).

Priority: **[H]** = say it. **[M]** = say it if time allows or when asked. **[L]** = background.

---

## 1. One line [H]

> **„Model czyta. Kod decyduje. Człowiek ma ostatnie słowo.”**
> *(The model reads. Code decides. A human has the last word.)*

Say it at the start of the solution part and as the last sentence.

---

## 2. Five-minute script (timed)

Speakers: **S1** = story and problem, **S2** = live demo (hands on the laptop), **S3** = architecture and close.
Times are cumulative. Stop the demo at 3:50 whatever happens.

### 0:00–0:30 · S1 · The scene [H]
> Noc. Blackout na Mokotowie, minus dziewięć stopni. Kierownik schronienia ma 118 osób, zespół 24 ludzi, agregat
> z paliwem na pięć godzin i wodę na dziesięć. Wiadomości przychodzą po polsku i po ukraińsku, głosem, z literówkami.
> Zwykły czat z modelem tu nie pomoże — a agent, który sam podejmuje decyzje o ludziach, jest groźny.

*On screen:* slide 1 (name + one line) → slide 2 (problem). Numbers come from the seeded scenario (shelter A: 118/150
people, generator 5.1 h, water 9.9 h).

### 0:30–1:10 · S1 · What we learned from our own logs [H]
> Najpierw zbudowaliśmy klasycznego agenta z narzędziami. W naszych logach model wymyślał identyfikatory osób,
> wysyłał prośbę do agenta, który nie miał potrzebnego narzędzia, a polecenie „dodaj tłumaczkę” rozsypało się, bo krok
> drugi wskazywał osobę, której krok pierwszy jeszcze nie utworzył. Wniosek: model świetnie rozumie ludzi, ale nie
> powinien wybierać, kto z czterdziestu osób może wziąć dyżur bez łamania limitów.

*On screen:* 3 short quotes from the logs (invented id, wrong agent, the interpreter case).

### 1:10–1:50 · S3 · The solution in seven steps [H]
> Model czyta. Kod decyduje. Jedno wywołanie modelu zamienia wiadomość w formularz z nazwami — bez identyfikatorów
> i bez wyborów. Kod dopasowuje nazwy do rekordów, a gdy są niejasne — pyta. Modele decyzyjne wybierają ludzi
> i ilości: twarde limity, ocena wielokryterialna, algorytm węgierski. Strażnik w kodzie i weryfikator z innej rodziny
> modeli sprawdzają każdy krok, a tabela decyzyjna mówi, co autopilot może zrobić sam. Wszystko trafia do dziennika
> z łańcuchem hashy.

*On screen:* slide 3, the 7-step diagram; model highlighted only in step 1 and 7.

### 1:50–3:50 · S2 · Live demo (2 min) [H]
Use **Plan A** from `TODO.md` H6 (database reset 10 min before the slot; autopilot already ran).
1. **Decyzje → „Dlaczego?”** (30 s)
   > Autopilot już zadziałał. Anna przekroczyłaby limit 24 godzin. Kod wybrał Ołeha — wynik 79 na 100 — i pokazuje,
   > kogo odrzucił i dlaczego. Ślad decyzji jest zapieczętowany w dzienniku.
2. **Asystent:** „Pożar przy Puławskiej 120, potrzeba 6 wolontariuszy” (30 s)
   > Nowy incydent to nowy projekt. Model tylko przeczytał; kto pojedzie, wybrał kod — tylko osoby, które nie
   > złamią limitów.
3. **Wyłączamy chmurę** (Wi-Fi off or *Symuluj brak chmury*) → „Popraw dyżury” (40 s)
   > Bez internetu. Pastylka pokazuje tryb. System działa dalej: na lokalnym modelu, a bez modelu — na regułach.
   > Plan czeka na moje zatwierdzenie. *(click Zatwierdź)*
4. **Raport PDF** with `[#id]` citations, or `python -m lacznik tamper` + `verify` (20 s)
   > Każde zdanie podsumowania cytuje wpis z dziennika. Zmiana jednego wpisu — i integralność: naruszona.

*If the demo breaks:* say „To jest dokładnie scenariusz awarii, na który projektowaliśmy”, switch to screenshots
(slide backup), keep the timing.

### 3:50–4:30 · S3 · Why this is strong (mapped to the judging criteria) [H]
> Innowacja: podział neuro-symboliczny — model to percepcja, kod to decyzja; zmyślone identyfikatory znikają
> z konstrukcji. Odporność: chmura, lokalny Qwen, reguły — system degraduje się łagodnie, a autopilot w ogóle nie
> potrzebuje modelu. Praktyka: jedno wywołanie modelu zamiast kilkunastu, 82 testy automatyczne. Kompletność: agent
> ACP dla JetBrains Air, serwer MCP — i te same kontrole dla każdego klienta.

### 4:30–5:00 · S3 · Close [H]
> Łącznik jest gotowy do pilotażu w gminnym centrum zarządzania kryzysowego. Model czyta. Kod decyduje. Człowiek ma
> ostatnie słowo. Dziękujemy.

---

## 3. Two-minute booth version (pre-eliminations) [H]

1. (20 s) The one line + the scene in two sentences.
2. (40 s) One command live: „Popraw dyżury” → plan with reasons → „Dlaczego?” → trace.
3. (30 s) Offline: Symuluj brak chmury → the same command still works (rule mode).
4. (30 s) Open the code (§4), then: „82 testy, ACP w JetBrains Air, MCP.”

---

## 4. Sixty-second code tour (have these tabs open in the IDE) [H]

| Order | File:line | Say |
|---|---|---|
| 1 | `lacznik/ai/pipeline.py:1–17` | „Cały przepływ w jednym docstringu: 7 kroków.” |
| 2 | `lacznik/ai/understand.py:28` | „Jedyny prompt, który czyta. Reguła 3: nigdy nie wymyślaj identyfikatorów.” |
| 3 | `lacznik/ai/decide.py:57` | „Algorytm węgierski w czystym Pythonie, bez internetu.” |
| 4 | `lacznik/ai/proposals.py:37` | „Tabela decyzyjna autonomii: 8 wierszy, pierwszy pasujący wygrywa.” |
| 5 | `lacznik/logbook.py:20` | „Łańcuch SHA-256: każdy wpis zawiera hash poprzedniego.” |
| 6 | `tests/test_ai.py:192` | „Test: węgierski bije zachłanny.” |

---

## 5. Q&A: the twelve most likely questions, in Polish [H]

1. **„Dlaczego nie pozwolić modelowi decydować?”**
   Bo decyzja o czasie pracy ludzi musi być powtarzalna, zgodna z limitami, wyjaśnialna i działać offline. Model może
   źle zrozumieć wiadomość — to wyłapuje weryfikator i człowiek — ale nie może wybrać osoby z przekroczonym limitem.
2. **„A jeśli model źle zrozumie?”**
   Cztery zabezpieczenia: nazwy muszą pasować do rekordów, niejasne — pytanie; weryfikator z innej rodziny sprawdza
   zgodność z prośbą; plan i powód każdego kroku są widoczne; ryzykowne kroki czekają na człowieka.
3. **„Gdzie tu jest wywoływanie narzędzi?”**
   Model wypełnia formularz akcji, a kod zamienia każdą akcję w wywołanie narzędzia ze strażnikiem. Mamy 58 narzędzi:
   22 do odczytu, 36 do zapisu. Te same narzędzia są dostępne przez MCP i w JetBrains Air przez ACP.
4. **„Demo było w chmurze, a zadanie mówi: lokalnie.”**
   Jeden klient zgodny z OpenAI: przejście z chmury na lokalny model to jedna linia w `.env`. Łańcuch: GLM → lokalny
   Qwen3 8B w Ollamie → reguły. Chmurę użyliśmy ze względów sprzętowych, co regulamin dopuszcza.
   *(Po H7 dodaj: „Lokalnie odpowiedź trwa około X sekund.”)*
5. **„Czy model 8B wystarczy?”**
   Tak, bo nie prowadzi pętli narzędzi. Wypełnia jeden formularz JSON nazwami, które ma na liście. Odpowiedzi na
   pytania formułuje z faktów, które zebrał kod.
6. **„Algorytm węgierski? Czemu nie OR-Tools?”**
   Przydział osób do miejsc to klasyczne zagadnienie przydziału: węgierski daje optimum w O(n³), w czystym Pythonie.
   Dla grafików wielodniowych planujemy CP-SAT.
7. **„Czy to jest system wieloagentowy?”**
   Tak: model czytający, weryfikator z innej rodziny, deterministyczne modele decyzyjne i autopilot — każdy ma jedno
   zadanie. Swobodnych agentów z narzędziami usunęliśmy celowo, bo w naszych logach wymyślały identyfikatory.
8. **„Co, jeśli nie działa ani chmura, ani lokalny model?”**
   Parser rozumie najczęstsze polecenia, a ich plany czekają na człowieka. Autopilot i wszystkie reguły działają dalej,
   głos zapisuje się jako notatka. System degraduje się łagodnie, nie wyłącza się.
9. **„Prywatność?”**
   Dane zdrowotne nigdy nie trafiają do modeli ani do argumentów narzędzi. Asystent nie powtarza kontaktów. W trybie
   lokalnym nic nie wychodzi z laptopa.
10. **„Czy autopilot nie jest zbyt samodzielny?”**
    Wykonuje tylko to, na co pozwala tabela decyzyjna: strażnik musi przejść i jest sprawdzany ponownie przy
    wykonaniu, weryfikator musi zatwierdzić, wysokie ryzyko zawsze czeka, tryb ręczny to jedno kliknięcie.
11. **„Czy napisaliście to sami? Widać duże commity.”**
    Używaliśmy Claude Code jako asystenta programisty — regulamin na to pozwala. Architekturę zmieniliśmy sami, po
    błędach, które znaleźliśmy w naszych logach. Każdą część możemy wyjaśnić — proszę wskazać plik.
12. **„Jakie dane?”**
    Oficjalne punkty schronienia PSP — dane za gdziesieukryc.pl: 87 806 punktów, licencja CC BY 4.0, kopia offline
    z 24 października 2026. Osoby i scenariusz są fikcyjne.

---

## 6. Honest answers (say this, not that) [H]

| Topic | Say | Do not say |
|---|---|---|
| Local model | "Działa lokalnie; zmierzyliśmy X s na odpowiedź." (only after H7) | "Działa offline z każdym modelem" |
| Verifier offline | "Offline weryfikator to ten sam lokalny model — to samokontrola; dlatego strażnik w kodzie jest twardy." | "Zawsze dwie niezależne rodziny modeli" |
| Parser | "Rozumie kilka najczęstszych wzorców; wszystko, co przeczyta, czeka na człowieka." | "Rozumie wszystko bez modelu" |
| Tests | "82 testy; model w testach jest skryptowany." | "77 testów", "przetestowane z prawdziwym GLM" (unless H7 done) |
| Verifiers | "Jeden weryfikator z innej rodziny." | "Dwa weryfikatory", "wiele weryfikatorów" |
| Limits | "Domyślne, konfigurowalne; oparte luźno na dyrektywie o czasie pracy; wolontariuszy prawnie nie obejmuje." | "Zgodne z prawem pracy" |
| Real use | "Gotowe do pilotażu." | "Używane przez gminę" |
| Scale | "Jeden laptop jako serwer; synchronizacja wielu miejsc to kolejny krok." | "Skaluje się na cały kraj" |

---

## 7. Numbers card (print it) [H]

| Number | Meaning |
|---|---|
| **1 + 1** | model calls per command: understand + verify (old design: up to ~15) |
| **4** | prompts in the whole system |
| **7** | pipeline steps; model only in the first and the last |
| **8** | rows in the autonomy decision table |
| **40 / 30 / 15 / 10 / 5** | score weights: skill / rest / load / language / team |
| **12 h / 8 h / 80** | limits: hours in 24 h / continuous hours / fatigue red |
| **58** | tools (22 read, 36 write); 39 actions in the model's form |
| **82** | automated tests |
| **87 806** | official PSP refuge points offline |
| **4** | languages: PL, EN, UK, RU |
| **3** | steps of every fallback ladder: cloud → local → rules |

---

## 8. Six slides (send by 11:45)

1. **Łącznik** — „Model czyta. Kod decyduje.” Team name, 42 Warsaw.
2. **Problem** — the night scene numbers + 3 quotes from our logs.
3. **Architecture** — the 7 steps; model only in 1 and 7; guard + verifier + decision table.
4. **Decision models** — limits → score (weights) → Hungarian; greedy vs Hungarian picture (2 shifts, 1 interpreter).
5. **Resilience** — three steps: Cloud (GLM + Qwen) → Local (Qwen3 8B, whisper) → No model (parser, autopilot, voice
   note). "1 call instead of ~15", "82 tests".
6. **Trust and call to action** — decision trace, hash-chained log, ACP + MCP with the same checks; „Gotowe do
   pilotażu w gminie”. Backup slide: screenshots of each demo step.

---

## 9. Criteria → our evidence (one sentence each, for slide 6 or Q&A) [M]

| Criterion (weight) | Evidence | One sentence (PL) |
|---|---|---|
| Creativity (30 %) | neuro-symbolic split; names not ids; Hungarian; verifier of another family; cited report with code checks; MCP | „Zmyślone identyfikatory znikają z konstrukcji, a każdą decyzję da się powtórzyć i wyjaśnić.” |
| Fit to theme (20 %) | offline ladders; PL/UK/RU + voice; autopilot under time pressure | „Bez internetu, w chaosie informacyjnym i pod presją czasu system działa dalej.” |
| Practical use (20 %) | 1 call per command; 82 tests; one laptop; phones over LAN | „Jedno wywołanie modelu zamiast kilkunastu — szybciej i taniej na słabym sprzęcie.” |
| Design and ease (20 %) | plain-language plans with "why"; trace; floating assistant; 4 languages | „Każdy krok mówi dlaczego, w języku użytkownika.” |
| Completeness (10 %) | ACP stdio + `install-acp`; MCP; clean layers; docs; datasets named | „Ten sam silnik w przeglądarce, w JetBrains Air i w każdym kliencie MCP.” |
