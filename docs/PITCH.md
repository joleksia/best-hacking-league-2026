# Łącznik — pitch (PL) i obrona architektury

> **Model czyta. Kod decyduje.** Asystent kryzysowy, któremu można dać autopilota, bo model językowy nie podejmuje
> żadnej decyzji, której nie dałoby się sprawdzić, powtórzyć i wyjaśnić — także bez internetu.

## 1. Problem (30 s)

- W kryzysie (blackout, pożar, powódź) koordynator żongluje dziesiątkami wolontariuszy, dyżurami, zapasami i
  zgłoszeniami. Pisze i mówi szybko, nieprecyzyjnie, po polsku, ukraińsku, angielsku.
- Agent LLM „z narzędziami” wygląda świetnie na demo, ale w naszych własnych logach (31 przebiegów) widzieliśmy:
  - model **wymyślał identyfikatory** (osoba 25, 123, 456; dyżur 192), zamiast je sprawdzić;
  - router wysyłał prośbę do agenta, który **nie miał potrzebnego narzędzia**;
  - prosty przypadek — „dodaj tłumaczkę en/pl/ru/uk” — się wysypał: krok 2 wskazywał osobę, której krok 1 jeszcze
    nie utworzył;
  - przy braku chmury lokalny model 8B gubił się w pętli narzędzi.
- Wniosek: **LLM jest świetny w rozumieniu ludzi i słaby w wybieraniu spośród 40 osób z poszanowaniem limitów
  czasu pracy.** Tego drugiego nie wolno mu zostawiać — zwłaszcza na autopilocie.

## 2. Rozwiązanie (60 s) — siedem kroków, model tylko w pierwszym i ostatnim

```
wiadomość / 🎤 głos / IDE (ACP) / dowolny klient MCP
  1 ROZUMIENIE   model → JSON: akcje + NAZWY (bez id, bez wyborów)          ← jedyne miejsce, gdzie model „myśli”
  2 NAZWY→REKORDY kod: odmiana polska, cyrylica, aliasy; niejasne → pytanie, nigdy zgadywanie
  3 DECYZJA      modele decyzyjne: twarde ograniczenia → ocena wielokryterialna → algorytm węgierski
  4 PLAN         kroki z zależnościami („nadaj umiejętność osobie z kroku 1”)
  5 KONTROLA     strażnik w kodzie → weryfikator z innej rodziny modeli → tabela decyzyjna autonomii
  6 DZIAŁANIE    usługi → SQLite + dziennik łańcuchowany hashami
  7 WYJAŚNIENIE  każdy krok mówi „dlaczego”; ślad decyzji podpisany w dzienniku
```

- **Model nigdy nie widzi id.** Dostaje listę realnych nazw do skopiowania i formularz akcji (`person`, `shift`,
  `skill`…). Kod znajduje rekord albo pyta: „Którą Annę masz na myśli: Anna Kowalska / Anna Nowak?”.
- **Kto, ile, skąd — wybiera kod.** Filtr twardych reguł (umiejętność ważna do końca dyżuru, brak nakładania,
  12 h/24 h, 8 h ciągiem, odpoczynek, zmęczenie < czerwone, dostępność, późniejsze dyżury) →
  `wynik = 40·umiejętność + 30·wypoczęcie + 15·obciążenie + 10·język + 5·zespół` → przy kilku miejscach naraz
  **algorytm węgierski** (optimum globalne; nikt dwa razy). Zapasy: ilość z prognozy na 24 h, magazyn z zapasem.
- **Weryfikator** (Qwen, inna rodzina niż GLM) odpowiada na jedno pytanie: *czy ten krok robi to, o co prosił
  człowiek, i czy fakty z bazy to potwierdzają?* — bo jedyne ryzyko, jakie zostało, to źle zrozumiana wiadomość.
- **Autopilot w ogóle nie potrzebuje modelu językowego**: alerty to dane, poprawki liczą modele decyzyjne.
- **Stałe reguły planowania zamiast domysłów modelu:** praca dzieje się w miejscu, a miejsce bez aktywnego incydentu
  dostaje nowy incydent (projekt); kilka osób do jednego zadania to zespół na dyżurze; tłumacz = umiejętność na parę
  języków.
- **Kto zdecydował, ten odpowiada.** Polecenie koordynatora („zwolnij Annę”) to jego decyzja — wykonuje się od razu,
  bez dodatkowego zatwierdzania (reguły w kodzie nadal obowiązują). To, co wybrało AI („na jej miejsce Ołeh, wynik
  79/100, priorytet 26: pierwsza pomoc, 31 osób wrażliwych”), jest pytaniem — „tak” w czacie albo przycisk. Gdy nikt
  wolny nie spełnia warunków, AI proponuje przesunięcie osoby z wyraźnie mniej ważnego miejsca w tym samym
  incydencie i mówi dlaczego.

## 3. Dlaczego to jest innowacyjne i dlaczego się obroni

| Teza | Dowód w kodzie |
|---|---|
| Neuro-symboliczny podział: LLM = percepcja, kod = decyzja | `ai/understand.py` (1 wywołanie, JSON) vs `ai/decide.py`, `ai/rules.py`, `ai/proposals.py` |
| Klasa błędów „wymyślone id” znika z konstrukcji | katalog akcji bez slotów `_id` (test `test_action_catalog_has_no_id_slots`); id od modelu przyjmujemy tylko, gdy istnieje i zgadza się z nazwą (`test_a_made_up_id_is_never_used`) |
| Decyzje optymalne, powtarzalne, wyjaśnialne | algorytm węgierski bije zachłanny (`test_hungarian_beats_greedy`), nikt podwójnie (`test_fill_shifts_never_books_one_person_twice`), każdy wybór z wynikiem i listą odrzuconych |
| Plan zamiast pętli agenta | zależności między krokami (`test_plan_steps_depend_on_each_other`); błąd z naszego logu naprawiony (`test_new_person_and_their_skill_in_one_message`) |
| Działa bez chmury i bez modelu | chmura → lokalny Qwen3 8B → parser (plan czeka na człowieka); autopilot bez LLM; głos: chmura → lokalny whisper → notatka głosowa |
| Taniej i szybciej | wcześniej: router + do 6 kroków na agenta × 2 agentów + weryfikator + runda poprawek (do ~15 wywołań). Teraz: **1 wywołanie** do zrozumienia + **1** weryfikator (+1 na sformułowanie odpowiedzi na pytanie) |
| Audyt | każdy przebieg: zrozumienie → nazwy → decyzje → plan → werdykt → reguła; SHA-256 w dzienniku łańcuchowanym; zmiana wykrywana |
| Standardy | ACP (JetBrains), MCP (`python -m lacznik mcp`) — klient MCP **nie dostaje skrótu**: te same nazwy, decyzje, strażnik, weryfikator, dziennik |

## 4. Scenariusz demo (3 min)

1. **Onboarding po polsku, jednym zdaniem:** „Dodaj Olenę Szewczenko, tłumaczka en/pl/ru/uk”.
   → jeden krok `create_person` z umiejętnością `interpreter_uk` (złożone w jeden krok = jedno zatwierdzenie) i
   uczciwa informacja: „katalog ma tylko PL–UA; języki zapisane w profilu, liczą się przy dyżurach z językiem”.
2. **Polecenie = decyzja, wybór AI = pytanie:** „Zwolnij Annę Kowalską” → zdjęta z dyżuru od razu; asystent pyta
   „Czy na jej miejsce Ołeh? (wynik 79/100, priorytet dyżuru 26)” → „tak”.
   **Decyzja kodu, nie modelu:** „Znajdź zastępstwo za Annę”.
   → dyżur Anny znaleziony przez kod, zastępca z wynikiem `82/100 (umiejętność 2/3, zmęczenie 12%)`, obok kto
   odpadł i dlaczego (limit 12 h, brak umiejętności).
3. **Głos:** 🎤 „Kacper nie przyszedł” → transkrypcja w polu, sprawdzenie, wyślij → odnotowana nieobecność, dyżur
   wraca do uzupełnienia (autopilot dobiera zastępstwo algorytmem węgierskim).
4. **Wyłączamy chmurę** (przełącznik albo kabel): pastylka *Chmura → Lokalnie*. Zatrzymujemy Ollamę: *Reguły*.
   „Zamień Annę Kowalską na Ołeha Kowalenko” nadal działa (parser), plan czeka na zatwierdzenie; autopilot dalej
   uzupełnia dyżury.
5. **Ślad decyzji:** Ustawienia → Dziennik decyzji AI: rozumienie, dopasowanie nazw z wynikami, decyzja z
   alternatywami, werdykt weryfikatora, reguła polityki. `python -m lacznik tamper` → integralność: naruszona.

## 5. Pytania jury — przygotowane odpowiedzi

- **„Czemu nie pozwolić modelowi decydować? Jest coraz mądrzejszy.”**
  Bo decyzja o czasie pracy ludzi musi być powtarzalna (ta sama sytuacja → ten sam wybór), zgodna z regułami,
  wyjaśnialna i działać offline. Model może się pomylić w rozumieniu — to wyłapuje weryfikator i człowiek widzi plan
  zwykłym językiem — ale nie może wybrać osoby z przekroczonym limitem.
- **„Algorytm węgierski? Czemu nie OR-Tools?”**
  Przydział osób do miejsc to klasyczne zagadnienie przydziału; węgierski daje optimum w O(n³), w czystym Pythonie,
  bez zależności, na laptopie bez internetu. Dla grafików wielodniowych z regułami łączonymi CP-SAT (OR-Tools) jest w
  FUTURE.md — interfejs `decide.py` jest na to gotowy.
- **„A jeśli model źle zrozumie?”**
  (1) nazwy muszą się dopasować do rekordów, niejasne → pytanie; (2) weryfikator z innej rodziny dostaje prośbę i
  plan; (3) plan i powód każdego kroku są widoczne; (4) polityka: ryzyko wysokie zawsze czeka; tryb ręczny jednym
  kliknięciem.
- **„Lokalny model 8B wystarczy?”**
  Tak, bo nie prowadzi pętli narzędzi — wypełnia jeden formularz JSON nazwami, które ma na liście. Odpowiedzi na
  pytania formułuje z faktów zebranych przez kod.
- **„MCP to wasza innowacja?”**
  Nie — MCP to interfejs (jak ACP dla JetBrains). Innowacja: każdy klient, także cudzy model, przechodzi przez te same
  modele decyzyjne i kontrole. Sam MCP nie naprawia wyboru narzędzi; nasz podział na rozumienie i decyzję — tak.
- **„Prywatność?”**
  Dane zdrowotne nigdy nie trafiają do modeli ani narzędzi; kontaktów asystent nie powtarza; w trybie lokalnym nic
  nie wychodzi z laptopa; nagrania bez transkrypcji zostają w lokalnym dzienniku.
- **„Co jeśli nic nie działa — ani chmura, ani laptopowy model?”**
  Parser rozumie najczęstsze polecenia, autopilot i wszystkie reguły działają, głos zapisuje się jako notatka.
  System degraduje się łagodnie, nie wyłącza się.

## 6. Slajdy (propozycja, 6 sztuk)

1. **Łącznik** — „Model czyta. Kod decyduje.” (logo, jedno zdanie, zespół The Beatles / 42 Warsaw)
2. **Problem** — 3 cytaty z naszych logów (wymyślone id, zły agent, tłumaczka) + „agent LLM na autopilocie = ryzyko”.
3. **Architektura** — diagram 7 kroków (z `docs/ARCHITECTURE.md`), model tylko w kroku 1 i 7.
4. **Modele decyzyjne** — ograniczenia → wynik → algorytm węgierski; przykład „zachłanny vs optymalny” (2 dyżury,
   1 tłumacz).
5. **Odporność** — trzy schody: Chmura (GLM + Qwen) → Lokalnie (Qwen3 8B, whisper small) → Bez modelu (parser,
   autopilot, notatka głosowa). Liczby: 1 wywołanie zamiast ~15; 77 testów.
6. **Zaufanie** — podpisany ślad decyzji, tabela polityki, ACP + MCP z tymi samymi kontrolami. Wezwanie: „gotowe do
   pilotażu w gminie”.
