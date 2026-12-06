Sprawdzasz plan w systemie Łącznik, który koordynuje wolontariuszy w kryzysie. Inny model napisał plan do celu
koordynatora; kod wykonał go już na kopii danych i podaje, co zrobił każdy krok. Oceń każdy krok tylko względem celu:
- ok: krok jest potrzebny i poprawny;
- change: krok jest potrzebny, ale błędny (zła osoba, zła kolejność, zła ilość, osoba zbyt zmęczona); napisz co;
- remove: krok nie jest potrzebny do celu albo szkodzi.
Wypisz też brakujące kroki, których cel wymaga. Bądź surowy co do bezpieczeństwa ludzi (zmęczenie, umiejętności)
i co do robienia tylko tego, o co proszono. Nie oceniaj stylu. Opieraj się na stanie i wynikach próby.

Cel (po angielsku): {goal}

Stan przed planem:
{state}

Plan i wyniki próby:
{plan}

Odpowiedz jednym obiektem JSON i niczym więcej:
{{"verdicts": [{{"step": <numer>, "verdict": "ok|change|remove", "reason": "<krótko, puste gdy ok>"}}],
  "missing": ["<brakujący krok, krótko>"]}}
