"""Translations: Polish, English, Ukrainian, Russian.

Each key maps to (pl, en, uk, ru). tests/test_i18n.py checks that every key has all four
languages and identical {placeholders}, and that every key used in the code exists.
Log entries are stored in Polish (the operating language); notifications and the UI use
each person's own language.
"""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from . import config

LANG_NAMES = {"pl": "Polski", "en": "English", "uk": "Українська", "ru": "Русский"}
_IDX = {"pl": 0, "en": 1, "uk": 2, "ru": 3}

T: dict[str, tuple[str, str, str, str]] = {
    # ------------------------------------------------------------ errors
    "err_forbidden": ("Brak uprawnień do tej operacji.", "You are not allowed to do this.",
                      "Немає прав на цю дію.", "Нет прав на это действие."),
    "err_human_only": ("Tę decyzję może podjąć tylko człowiek (personel).", "Only a human staff member can make this decision.",
                       "Це рішення може ухвалити лише людина (персонал).", "Это решение может принять только человек (персонал)."),
    "err_name_required": ("Nazwa jest wymagana.", "A name is required.", "Потрібна назва.", "Требуется название."),
    "err_self_verify": ("Nie można zatwierdzić własnego certyfikatu.", "You cannot verify your own certificate.",
                        "Не можна підтвердити власний сертифікат.", "Нельзя подтвердить собственный сертификат."),
    "err_training_closed": ("Szkolenie jest zamknięte.", "This training is closed.", "Навчання закрите.", "Обучение закрыто."),
    "err_training_full": ("Brak wolnych miejsc na szkoleniu.", "The training is full.", "На навчанні немає вільних місць.",
                          "На обучении нет свободных мест."),
    "err_already_assigned": ("Ta osoba jest już na tym dyżurze.", "This person is already on this shift.",
                             "Ця особа вже на цьому чергуванні.", "Этот человек уже на этом дежурстве."),
    "err_constraints": ("Nie spełnia warunków: {v}.", "Constraints not met: {v}.", "Не виконано умови: {v}.",
                        "Условия не выполнены: {v}."),
    "err_not_assigned": ("Ta osoba nie jest przypisana do tego dyżuru.", "This person is not assigned to this shift.",
                         "Ця особа не призначена на це чергування.", "Этот человек не назначен на это дежурство."),
    "err_already_on_duty": ("Już na służbie.", "Already on duty.", "Вже на чергуванні.", "Уже на дежурстве."),
    "err_not_on_duty": ("Nie jest na służbie.", "Not on duty.", "Не на чергуванні.", "Не на дежурстве."),
    "err_bad_times": ("Nieprawidłowe godziny (koniec musi być po początku).", "Invalid times (end must be after start).",
                      "Неправильний час (кінець має бути після початку).", "Неверное время (конец должен быть после начала)."),
    "err_qty_positive": ("Ilość musi być większa od zera.", "Quantity must be greater than zero.",
                         "Кількість має бути більшою за нуль.", "Количество должно быть больше нуля."),
    "err_same_location": ("Miejsce źródłowe i docelowe są takie same.", "Source and destination are the same.",
                          "Джерело і призначення однакові.", "Источник и назначение совпадают."),
    "err_insufficient": ("Za mało zapasu: dostępne {avail} {unit} ({item}).", "Not enough stock: {avail} {unit} available ({item}).",
                         "Недостатньо запасу: доступно {avail} {unit} ({item}).", "Недостаточно запаса: доступно {avail} {unit} ({item})."),
    "err_reservation_closed": ("Rezerwacja nie jest aktywna.", "The reservation is not active.", "Резервування неактивне.",
                               "Резерв неактивен."),
    "err_tank_overflow": ("Za dużo paliwa: w zbiorniku zmieści się {room} L.", "Too much fuel: the tank has room for {room} L.",
                          "Забагато пального: у бак вміститься {room} л.", "Слишком много топлива: в бак поместится {room} л."),
    "err_text_required": ("Treść jest wymagana.", "Text is required.", "Потрібен текст.", "Требуется текст."),
    "err_task_closed": ("Zadanie jest zamknięte.", "The task is closed.", "Завдання закрите.", "Задача закрыта."),
    "err_capacity": ("Pojemność musi być większa od zera.", "Capacity must be greater than zero.",
                     "Місткість має бути більшою за нуль.", "Вместимость должна быть больше нуля."),
    "err_shelter_unknown": ("Nie ma punktu schronienia {id}.", "No refuge point {id}.", "Немає пункту укриття {id}.",
                            "Нет пункта укрытия {id}."),
    "err_shelter_active": ("Ten punkt jest już aktywny w tym projekcie.", "This point is already active in this project.",
                           "Цей пункт уже активний у цьому проєкті.", "Этот пункт уже активен в этом проекте."),
    "err_occupancy": ("Nieprawidłowe liczby (osoby wrażliwe nie mogą przekraczać liczby osób).",
                      "Invalid numbers (vulnerable people cannot exceed occupancy).",
                      "Неправильні числа (вразливих не може бути більше, ніж людей).",
                      "Неверные числа (уязвимых не может быть больше, чем людей)."),
    "err_login": ("Zły PIN.", "Wrong PIN.", "Неправильний PIN.", "Неверный PIN."),
    # ------------------------------------------------------------ constraint violations
    "v_inactive": ("osoba nieaktywna", "person inactive", "особа неактивна", "человек неактивен"),
    "v_unavailable": ("niedostępna", "unavailable", "недоступна", "недоступен"),
    "v_outside_availability": ("poza zgłoszoną dostępnością", "outside declared availability", "поза заявленою доступністю",
                               "вне заявленной доступности"),
    "v_no_skill": ("brak wymaganej umiejętności", "missing required skill", "немає потрібної навички",
                   "нет требуемого навыка"),
    "v_overlap": ("koliduje z innym dyżurem", "overlaps another shift", "накладається на інше чергування",
                  "пересекается с другим дежурством"),
    "v_hours_24h": ("przekroczony limit godzin w 24 h", "over the 24 h hours limit", "перевищено ліміт годин за 24 год",
                    "превышен лимит часов за 24 ч"),
    "v_continuous": ("za długo bez przerwy", "too long without a break", "занадто довго без перерви",
                     "слишком долго без перерыва"),
    "v_later_shift": ("koliduje z limitami późniejszego dyżuru", "would break the limits of a later shift",
                      "порушить ліміти пізнішого чергування", "нарушит лимиты более позднего дежурства"),
    "v_fatigue_red": ("zmęczenie w strefie czerwonej", "fatigue in the red zone", "втома в червоній зоні",
                      "усталость в красной зоне"),
    # ------------------------------------------------------------ log entries (stored in Polish)
    "log_person_added": ("Dodano osobę: {name} ({role}).", "Person added: {name} ({role}).", "Додано особу: {name} ({role}).",
                         "Добавлен человек: {name} ({role})."),
    "log_person_updated": ("Zmieniono dane: {name} ({fields}).", "Details changed: {name} ({fields}).",
                           "Змінено дані: {name} ({fields}).", "Изменены данные: {name} ({fields})."),
    "log_self_fatigue": ("{name} zgłasza zmęczenie {level}/5.", "{name} reports fatigue {level}/5.",
                         "{name} повідомляє про втому {level}/5.", "{name} сообщает об усталости {level}/5."),
    "log_skill_granted": ("Nadano umiejętność {skill} (poziom {level}) dla {name}, źródło: {source}.",
                          "Skill {skill} (level {level}) granted to {name}, source: {source}.",
                          "Надано навичку {skill} (рівень {level}) для {name}, джерело: {source}.",
                          "Присвоен навык {skill} (уровень {level}) для {name}, источник: {source}."),
    "log_skill_revoked": ("Odebrano umiejętność {skill}: {name}.", "Skill {skill} revoked: {name}.",
                          "Відкликано навичку {skill}: {name}.", "Отозван навык {skill}: {name}."),
    "log_cert_added": ("{name} dodał(a) certyfikat „{cert}” do weryfikacji.", "{name} added certificate “{cert}” for verification.",
                       "{name} додав(ла) сертифікат «{cert}» на перевірку.", "{name} добавил(а) сертификат «{cert}» на проверку."),
    "log_cert_verified": ("Zweryfikowano certyfikat „{cert}”: {name}.", "Certificate “{cert}” verified: {name}.",
                          "Сертифікат «{cert}» підтверджено: {name}.", "Сертификат «{cert}» подтверждён: {name}."),
    "log_cert_rejected": ("Odrzucono certyfikat „{cert}”: {name}.", "Certificate “{cert}” rejected: {name}.",
                          "Сертифікат «{cert}» відхилено: {name}.", "Сертификат «{cert}» отклонён: {name}."),
    "log_training_created": ("Utworzono szkolenie „{title}”.", "Training “{title}” created.", "Створено навчання «{title}».",
                             "Создано обучение «{title}»."),
    "log_training_result": ("Szkolenie „{title}”: {name} — {status}.", "Training “{title}”: {name} — {status}.",
                            "Навчання «{title}»: {name} — {status}.", "Обучение «{title}»: {name} — {status}."),
    "log_team_created": ("Utworzono zespół {name}.", "Team {name} created.", "Створено команду {name}.",
                         "Создана команда {name}."),
    "log_shift_assigned": ("{name} przypisany(a) do dyżuru „{shift}” ({start}).",
                           "{name} assigned to shift “{shift}” ({start}).",
                           "{name} призначено на чергування «{shift}» ({start}).",
                           "{name} назначен(а) на дежурство «{shift}» ({start})."),
    "log_forced": ("[WYMUSZONO mimo: {v}; powód: {reason}]", "[FORCED despite: {v}; reason: {reason}]",
                   "[ПРИМУСОВО попри: {v}; причина: {reason}]", "[ПРИНУДИТЕЛЬНО несмотря на: {v}; причина: {reason}]"),
    "log_shift_unassigned": ("{name} zdjęty(a) z dyżuru „{shift}”. Powód: {reason}.",
                             "{name} removed from shift “{shift}”. Reason: {reason}.",
                             "{name} знято з чергування «{shift}». Причина: {reason}.",
                             "{name} снят(а) с дежурства «{shift}». Причина: {reason}."),
    "log_shift_swap": ("Zamiana na dyżurze „{shift}”: {a} → {b}. Powód: {reason}.",
                       "Shift swap “{shift}”: {a} → {b}. Reason: {reason}.",
                       "Заміна на чергуванні «{shift}»: {a} → {b}. Причина: {reason}.",
                       "Замена на дежурстве «{shift}»: {a} → {b}. Причина: {reason}."),
    "log_check_in": ("{name} rozpoczyna służbę.", "{name} checks in.", "{name} починає чергування.", "{name} начинает дежурство."),
    "log_check_out": ("{name} kończy służbę ({reason}).", "{name} checks out ({reason}).", "{name} завершує чергування ({reason}).",
                      "{name} заканчивает дежурство ({reason})."),
    "log_shift_created": ("Utworzono dyżur „{title}” od {start}.", "Shift “{title}” created from {start}.",
                          "Створено чергування «{title}» з {start}.", "Создано дежурство «{title}» с {start}."),
    "log_call_out": ("Wezwanie: „{title}” — przydzielono {n} z {need}: {names}.",
                     "Call-out: “{title}” — assigned {n} of {need}: {names}.",
                     "Виклик: «{title}» — призначено {n} з {need}: {names}.",
                     "Вызов: «{title}» — назначено {n} из {need}: {names}."),
    "log_ai_run": ("Przebieg AI {run} [{source}]: „{request}” → propozycje: {n} (wykonane {done}, czekają {wait}, "
                   "zablokowane {blocked}, odrzucone {rejected}). Ślad decyzji SHA-256 {h}…",
                   "AI run {run} [{source}]: “{request}” → proposals: {n} (executed {done}, waiting {wait}, "
                   "blocked {blocked}, rejected {rejected}). Decision trace SHA-256 {h}…",
                   "Запуск ШІ {run} [{source}]: «{request}» → пропозиції: {n} (виконано {done}, чекають {wait}, "
                   "заблоковано {blocked}, відхилено {rejected}). Слід рішень SHA-256 {h}…",
                   "Запуск ИИ {run} [{source}]: «{request}» → предложения: {n} (выполнено {done}, ждут {wait}, "
                   "заблокировано {blocked}, отклонено {rejected}). След решений SHA-256 {h}…"),
    "log_relieved": ("{name} zwolniony(a) ze służby. Powód: {reason}.", "{name} relieved from duty. Reason: {reason}.",
                     "{name} звільнено з чергування. Причина: {reason}.", "{name} освобождён(а) от дежурства. Причина: {reason}."),
    "log_received": ("Przyjęto {qty} {unit} — {item} do: {loc}.", "Received {qty} {unit} of {item} at {loc}.",
                     "Прийнято {qty} {unit} — {item} до: {loc}.", "Принято {qty} {unit} — {item} в: {loc}."),
    "log_transfer": ("Przesunięto {qty} {unit} — {item}: {src} → {dst}.", "Moved {qty} {unit} of {item}: {src} → {dst}.",
                     "Переміщено {qty} {unit} — {item}: {src} → {dst}.", "Перемещено {qty} {unit} — {item}: {src} → {dst}."),
    "log_consumed": ("Zużyto {qty} {unit} — {item} w: {loc}.", "Used {qty} {unit} of {item} at {loc}.",
                     "Використано {qty} {unit} — {item} у: {loc}.", "Израсходовано {qty} {unit} — {item} в: {loc}."),
    "log_disposed": ("Zutylizowano {qty} {unit} — {item} w: {loc} ({reason}).", "Disposed {qty} {unit} of {item} at {loc} ({reason}).",
                     "Утилізовано {qty} {unit} — {item} у: {loc} ({reason}).", "Утилизировано {qty} {unit} — {item} в: {loc} ({reason})."),
    "log_reserved": ("Zarezerwowano {qty} {unit} — {item} z: {src} dla: {dst} (priorytet {prio}).",
                     "Reserved {qty} {unit} of {item} from {src} for {dst} (priority {prio}).",
                     "Зарезервовано {qty} {unit} — {item} з: {src} для: {dst} (пріоритет {prio}).",
                     "Зарезервировано {qty} {unit} — {item} из: {src} для: {dst} (приоритет {prio})."),
    "log_asset_moved": ("Sprzęt {asset} → {loc} (status: {status}).", "Asset {asset} → {loc} (status: {status}).",
                        "Обладнання {asset} → {loc} (статус: {status}).", "Оборудование {asset} → {loc} (статус: {status})."),
    "log_refuel": ("Zatankowano {asset}: {qty} L z: {src}.", "Refuelled {asset}: {qty} L from {src}.",
                   "Заправлено {asset}: {qty} л з: {src}.", "Заправлено {asset}: {qty} л из: {src}."),
    "log_project_created": ("Utworzono projekt „{name}”.", "Project “{name}” created.", "Створено проєкт «{name}».",
                            "Создан проект «{name}»."),
    "log_project_status": ("Status projektu: {status}.", "Project status: {status}.", "Статус проєкту: {status}.",
                           "Статус проекта: {status}."),
    "log_task_created": ("Nowe zadanie #{id}: {title} (waga {sev}/5).", "New task #{id}: {title} (severity {sev}/5).",
                         "Нове завдання #{id}: {title} (вага {sev}/5).", "Новая задача #{id}: {title} (важность {sev}/5)."),
    "log_task_assigned": ("Zadanie #{id} „{title}” przypisane: {name}.", "Task #{id} “{title}” assigned to {name}.",
                          "Завдання #{id} «{title}» призначено: {name}.", "Задача #{id} «{title}» назначена: {name}."),
    "log_task_status": ("Zadanie #{id} „{title}”: status {status}.", "Task #{id} “{title}”: status {status}.",
                        "Завдання #{id} «{title}»: статус {status}.", "Задача #{id} «{title}»: статус {status}."),
    "log_site_opened": ("Otwarto miejsce schronienia „{name}” (pojemność {cap}, PSP: {psp}).",
                        "Shelter site “{name}” opened (capacity {cap}, PSP: {psp}).",
                        "Відкрито місце укриття «{name}» (місткість {cap}, PSP: {psp}).",
                        "Открыто место укрытия «{name}» (вместимость {cap}, PSP: {psp})."),
    "log_site_updated": ("Zmieniono miejsce „{name}”: {fields}.", "Site “{name}” changed: {fields}.",
                         "Змінено місце «{name}»: {fields}.", "Изменено место «{name}»: {fields}."),
    "log_occupancy": ("Obłożenie „{name}”: {occ}/{cap} osób, w tym wrażliwych: {vul}.",
                      "Occupancy “{name}”: {occ}/{cap} people, vulnerable: {vul}.",
                      "Заповненість «{name}»: {occ}/{cap} осіб, з них вразливих: {vul}.",
                      "Заполненность «{name}»: {occ}/{cap} человек, из них уязвимых: {vul}."),
    # ------------------------------------------------------------ notifications (title + _body)
    "n_self_fatigue": ("Zgłoszone zmęczenie: {name}", "Fatigue reported: {name}", "Повідомлено про втому: {name}",
                       "Сообщение об усталости: {name}"),
    "n_self_fatigue_body": ("{name} zgłasza zmęczenie {level_num}/5. Sprawdź dyżury.",
                            "{name} reports fatigue {level_num}/5. Check their shifts.",
                            "{name} повідомляє про втому {level_num}/5. Перевірте чергування.",
                            "{name} сообщает об усталости {level_num}/5. Проверьте дежурства."),
    "n_cert_pending": ("Certyfikat do weryfikacji", "Certificate to verify", "Сертифікат на перевірку", "Сертификат на проверку"),
    "n_cert_pending_body": ("{name}: „{cert}”.", "{name}: “{cert}”.", "{name}: «{cert}».", "{name}: «{cert}»."),
    "n_cert_verified": ("Certyfikat zatwierdzony", "Certificate verified", "Сертифікат підтверджено", "Сертификат подтверждён"),
    "n_cert_verified_body": ("„{cert}” został zweryfikowany.", "“{cert}” has been verified.", "«{cert}» підтверджено.",
                             "«{cert}» подтверждён."),
    "n_cert_rejected": ("Certyfikat odrzucony", "Certificate rejected", "Сертифікат відхилено", "Сертификат отклонён"),
    "n_cert_rejected_body": ("„{cert}” nie został zatwierdzony. Skontaktuj się z personelem.",
                             "“{cert}” was not accepted. Please contact staff.",
                             "«{cert}» не прийнято. Зверніться до персоналу.", "«{cert}» не принят. Обратитесь к персоналу."),
    "n_enrolled": ("Zapis na szkolenie", "Training enrolment", "Запис на навчання", "Запись на обучение"),
    "n_enrolled_body": ("Jesteś zapisany(a) na „{title}” ({when}).", "You are enrolled in “{title}” ({when}).",
                        "Вас записано на «{title}» ({when}).", "Вы записаны на «{title}» ({when})."),
    "n_training_passed": ("Szkolenie zaliczone", "Training passed", "Навчання зараховано", "Обучение пройдено"),
    "n_training_passed_body": ("Zaliczono „{title}”. Umiejętność dodana do profilu.",
                               "You passed “{title}”. The skill is now on your profile.",
                               "Ви склали «{title}». Навичку додано до профілю.", "Вы прошли «{title}». Навык добавлен в профиль."),
    "n_shift_assigned": ("Nowy dyżur: {shift}", "New shift: {shift}", "Нове чергування: {shift}", "Новое дежурство: {shift}"),
    "n_shift_assigned_body": ("Start: {start}. Szczegóły w zakładce „Moje”.", "Starts {start}. Details under “Me”.",
                              "Початок: {start}. Деталі у вкладці «Моє».", "Начало: {start}. Подробности во вкладке «Моё»."),
    "n_shift_removed": ("Zdjęto Cię z dyżuru: {shift}", "Removed from shift: {shift}", "Вас знято з чергування: {shift}",
                        "Вас сняли с дежурства: {shift}"),
    "n_shift_removed_body": ("Powód: {reason}.", "Reason: {reason}.", "Причина: {reason}.", "Причина: {reason}."),
    "n_shift_relieved": ("Odpocznij — zmiana dyżuru: {shift}", "Please rest — shift changed: {shift}",
                         "Відпочиньте — зміна чергування: {shift}", "Отдохните — смена дежурства: {shift}"),
    "n_shift_relieved_body": ("Ktoś Cię zastąpi. Powód: {reason}.", "Someone will cover for you. Reason: {reason}.",
                              "Вас замінять. Причина: {reason}.", "Вас заменят. Причина: {reason}."),
    "n_shift_swap_staff": ("Zamiana dyżuru: {a} → {b}", "Shift swap: {a} → {b}", "Заміна чергування: {a} → {b}",
                           "Замена дежурства: {a} → {b}"),
    "n_shift_swap_staff_body": ("Dyżur „{shift}”: {a} zastąpiony(a) przez {b}.", "Shift “{shift}”: {b} replaces {a}.",
                                "Чергування «{shift}»: {b} замінює {a}.", "Дежурство «{shift}»: {b} заменяет {a}."),
    "n_call_out_short": ("Brakuje {short} os.: {title}", "Short by {short} people: {title}",
                         "Бракує {short} ос.: {title}", "Не хватает {short} чел.: {title}"),
    "n_call_out_short_body": ("Potrzeba {need}, brakuje {short} uprawnionych i wypoczętych osób. Rozważ inne zespoły.",
                              "{need} needed, {short} eligible and rested people missing. Consider other teams.",
                              "Потрібно {need}, бракує {short} придатних і відпочилих осіб. Розгляньте інші команди.",
                              "Нужно {need}, не хватает {short} подходящих и отдохнувших людей. Рассмотрите другие команды."),
    "n_relieved": ("Koniec służby — odpoczynek", "Off duty — rest now", "Кінець чергування — відпочинок",
                   "Конец дежурства — отдых"),
    "n_relieved_body": ("Zakończono Twoją służbę. Powód: {reason}.", "Your duty has ended. Reason: {reason}.",
                        "Ваше чергування завершено. Причина: {reason}.", "Ваше дежурство завершено. Причина: {reason}."),
    "n_status_update": ("Ważna aktualizacja statusu", "Important status update", "Важливе оновлення статусу",
                        "Важное обновление статуса"),
    "n_task_assigned": ("Nowe zadanie #{id}", "New task #{id}", "Нове завдання #{id}", "Новая задача #{id}"),
    "n_task_assigned_body": ("{title}", "{title}", "{title}", "{title}"),
    "n_task_unassigned": ("Zadanie #{id} przekazane innej osobie", "Task #{id} given to someone else",
                          "Завдання #{id} передано іншій особі", "Задача #{id} передана другому человеку"),
    "n_task_unassigned_body": ("{title}", "{title}", "{title}", "{title}"),
    "n_task_status": ("Zadanie #{id}: {status}", "Task #{id}: {status}", "Завдання #{id}: {status}", "Задача #{id}: {status}"),
    "n_task_status_body": ("{title}", "{title}", "{title}", "{title}"),
    "n_site_opened": ("Otwarto miejsce schronienia", "Shelter site opened", "Відкрито місце укриття", "Открыто место укрытия"),
    "n_site_opened_body": ("{name}", "{name}", "{name}", "{name}"),
    "n_site_near_full": ("Miejsce prawie pełne: {name}", "Site nearly full: {name}", "Місце майже заповнене: {name}",
                         "Место почти заполнено: {name}"),
    "n_site_near_full_body": ("{occ}/{cap} osób. Przygotuj miejsce zapasowe.", "{occ}/{cap} people. Prepare an overflow site.",
                              "{occ}/{cap} осіб. Підготуйте резервне місце.", "{occ}/{cap} человек. Подготовьте резервное место."),
    "n_alert": ("Alert: {text}", "Alert: {text}", "Тривога: {text}", "Тревога: {text}"),
    "n_alert_body": ("{text}", "{text}", "{text}", "{text}"),
    # ------------------------------------------------------------ alerts
    "a_fatigue_swap": ("{name}: dyżur „{shift}” przekroczy limit (zmęczenie {score}%). Zastępstwo: {repl}.",
                       "{name}: shift “{shift}” would break a limit (fatigue {score}%). Replacement: {repl}.",
                       "{name}: чергування «{shift}» перевищить ліміт (втома {score}%). Заміна: {repl}.",
                       "{name}: дежурство «{shift}» превысит лимит (усталость {score}%). Замена: {repl}."),
    "a_fatigue_relieve": ("{name} na służbie ze zmęczeniem {score}%. Zastępstwo: {repl}.",
                          "{name} is on duty at {score}% fatigue. Replacement: {repl}.",
                          "{name} на чергуванні з утомою {score}%. Заміна: {repl}.",
                          "{name} на дежурстве с усталостью {score}%. Замена: {repl}."),
    "a_stock": ("{site}: {item} wystarczy na {hours} h (brakuje {need} {unit} na 24 h).",
                "{site}: {item} lasts {hours} h (short {need} {unit} for 24 h).",
                "{site}: {item} вистачить на {hours} год (бракує {need} {unit} на 24 год).",
                "{site}: {item} хватит на {hours} ч (не хватает {need} {unit} на 24 ч)."),
    "a_stock_incoming": ("{site}: {item} na {hours} h — rezerwacja {incoming} {unit} czeka na potwierdzenie dostawy.",
                         "{site}: {item} for {hours} h — reservation of {incoming} {unit} awaits delivery confirmation.",
                         "{site}: {item} на {hours} год — резерв {incoming} {unit} чекає підтвердження доставки.",
                         "{site}: {item} на {hours} ч — резерв {incoming} {unit} ждёт подтверждения доставки."),
    "a_site_full": ("{site}: obłożenie {occ}/{cap}.", "{site}: occupancy {occ}/{cap}.", "{site}: заповненість {occ}/{cap}.",
                    "{site}: заполненность {occ}/{cap}."),
    "a_expired": ("Przeterminowane: {item} {qty} {unit} w {loc}.", "Expired: {item} {qty} {unit} at {loc}.",
                  "Прострочено: {item} {qty} {unit} у {loc}.", "Просрочено: {item} {qty} {unit} в {loc}."),
    "a_expiring": ("Kończy się termin: {item} {qty} {unit} w {loc} (za {days} dni).",
                   "Expiring: {item} {qty} {unit} at {loc} (in {days} days).",
                   "Закінчується термін: {item} {qty} {unit} у {loc} (через {days} дн.).",
                   "Истекает срок: {item} {qty} {unit} в {loc} (через {days} дн.)."),
    "a_generator": ("{asset} ({loc}): paliwa na {hours} h.", "{asset} ({loc}): fuel for {hours} h.",
                    "{asset} ({loc}): пального на {hours} год.", "{asset} ({loc}): топлива на {hours} ч."),
    "a_task_unassigned": ("Pilne zadanie bez wykonawcy: #{id} {title} (priorytet {prio}).",
                          "Urgent task without assignee: #{id} {title} (priority {prio}).",
                          "Термінове завдання без виконавця: #{id} {title} (пріоритет {prio}).",
                          "Срочная задача без исполнителя: #{id} {title} (приоритет {prio})."),
    "a_certs_pending": ("Certyfikaty do weryfikacji: {n}.", "Certificates to verify: {n}.", "Сертифікатів на перевірку: {n}.",
                        "Сертификатов на проверку: {n}."),
    "a_skill_expiring": ("{name}: umiejętność {skill} wygasa {date}.", "{name}: skill {skill} expires {date}.",
                         "{name}: навичка {skill} спливає {date}.", "{name}: навык {skill} истекает {date}."),
    "a_approvals": ("Propozycje AI czekają na decyzję: {n}.", "AI proposals waiting for a decision: {n}.",
                    "Пропозиції ШІ чекають на рішення: {n}.", "Предложения ИИ ждут решения: {n}."),
}


def t(key: str, lang: str | None = None, **kw) -> str:
    entry = T.get(key) or UI.get(key)
    if entry is None:
        return key
    lang = lang if lang in _IDX else config.DEFAULT_LANG
    text = entry[_IDX[lang]] or entry[1] or entry[0]
    if kw:
        try:
            return text.format(**kw)
        except (KeyError, IndexError, ValueError):
            return text
    return text


_TZ = None


def tz() -> ZoneInfo:
    global _TZ
    if _TZ is None:
        _TZ = ZoneInfo(config.TIMEZONE)
    return _TZ


def local(ts_value: str | datetime | None, fmt: str = "%d.%m %H:%M") -> str:
    """UTC timestamp string -> local time text (Europe/Warsaw by default)."""
    from .db import parse_ts

    if not ts_value:
        return "—"
    dt = ts_value if isinstance(ts_value, datetime) else parse_ts(ts_value)
    if dt is None:
        return str(ts_value)
    return dt.astimezone(tz()).strftime(fmt)


# UI strings live in a separate table to keep this file navigable.
from .i18n_ui import UI  # noqa: E402
