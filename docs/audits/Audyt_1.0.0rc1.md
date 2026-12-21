# Audyt implementacji dpg-navigator 1.0.0rc1

Data: 2026-12-20. Stan: `main` = `f8a5a6b` (tag `v1.0.0rc1`). Zakres: cały pakiet
`dpg_navigator/` (~10 tys. linii), testy, paczka, workflowy CI i publikacji.

Metoda: pięć niezależnych przeglądów obszarów (współbieżność i cykl życia,
potok podglądów, silnik HTML/Chrome, system plików/VFS/archiwa/loadery, publiczne
API/UI/dokumentacja), każdy z czytaniem całych plików i skryptami potwierdzającymi.
Najpoważniejsze ustalenia sprawdziłem dodatkowo sam w kodzie i testami na
prawdziwym DearPyGui i Chrome (oznaczenie **[potwierdzone]**). Pozostałe zostały
potwierdzone skryptem przez audytora obszaru (**[skrypt audytora]**) albo tylko
czytaniem kodu (**[kod]**). Skrypty leżą w katalogu tymczasowym sesji
(`scratchpad/audit-*`, `scratchpad/verify`).

## Werdykt

**Nie wydawać 1.0.0 z obecnego kodu.** Bramki jakości są zielone, ale audyt znalazł
błędy, które trzeba poprawić przed zamrożeniem API: jedną lukę bezpieczeństwa
(wyciek skrótu NTLM), dwa błędy łamiące podstawowe działanie (zamarznięta tabela
po `set_frame_callback` hosta, ucięty podgląd HTML/Markdown/Word przy domyślnej
szerokości), nieprawdziwą deklarację bezpieczeństwa w README (CSP) oraz kilka
decyzji o kontrakcie API, których nie da się zmienić po 1.0 bez łamania SemVer.

Zalecenie: poprawki z sekcji A i B w kilku PR-ach, potem **1.0.0rc2**, krótki okres
testów (1–2 tygodnie) i 1.0.0. Sekcję C można rozłożyć na rc2 i 1.0.x.

## Bramki jakości (wszystkie zielone)

| Sprawdzenie | Wynik |
|---|---|
| `ruff check`, `ruff format --check` | czysto (84 pliki) |
| `mypy` | brak błędów (41 plików) |
| `pytest` + pokrycie | 968 passed, 12 skipped; pokrycie 87,25% (próg 75%) |
| Integracja (prawdziwe DPG, Windows) | 24 passed; raz 1 niestabilny test (patrz C-29) |
| `python -m build` + `twine check` (twine 7.0.0) | PASSED dla wheel i sdist |
| Zawartość wheel | tylko pakiet, `py.typed`, ikony, licencja; bez testów i plików audytu |
| Instalacja wheel w czystym venv | import OK, `__version__ = 1.0.0rc1`, 16 nazw w `__all__` |
| `pip-audit` | brak znanych podatności |
| Workflowy | akcje przypięte do SHA, minimalne uprawnienia, OIDC, bramka CI i zgodność tagu z wersją przed publikacją |

## A. Blokery przed 1.0

**A-1. Członek ZIP o nazwie UNC powoduje połączenie Windows z obcym hostem (wyciek NTLM).** **[potwierdzone]**
`vfs/_archive.py:223` (też `:322`). Gałąź ZIP buduje ścieżkę z surowego
`info.filename`, a nie ze znormalizowanego `internal_path`. `os.path.join(root, "//host/share/x")`
odrzuca `root`, więc `os.path.realpath()` otwiera `\\host\share\x` zanim zadziała
blokada ZipSlip. Scenariusz: użytkownik otwiera spreparowany ZIP i zaznacza
członka (OK, dwuklik, klik w tabeli podglądu archiwum) → Windows wysyła
uwierzytelnienie NTLM do obcego hosta. Test ze szpiegiem `realpath` pokazał
wywołanie na ścieżce UNC przed „ZipSlip attempt blocked”.
Poprawka: odrzucać nazwy z `os.path.splitdrive(name)[0]` lub `os.path.isabs(name)`,
liczyć `target`/`dest` z `internal_path`; test regresyjny.

**A-2. `dpg.set_frame_callback` w aplikacji hosta trwale zatrzymuje odświeżanie dialogu.** **[potwierdzone]**
`_dialog.py:558-570` (`_ensure_ui_pump`), ten sam wzorzec w `_html.py:1049-1056`.
`_sidebar_poll_armed` kasuje tylko sama pętla; jeśli host zajmie numer klatki
(DPG trzyma jeden callback na klatkę), pętla nie wykona się nigdy, flaga zostaje
`True`, a `_ensure_ui_pump` od razu wraca. Samonaprawa w `arm_frame_callback`
nigdy nie jest osiągana. Na prawdziwym DPG: dialog utworzony przed startem (jak w
README), host woła `dpg.set_frame_callback(1, …)` (popularny idiom), po nawigacji
do podfolderu tabela zostaje stara (`pending_listing=True`); bez wywołania hosta
działa. Skutek: po pierwszej nawigacji dialog wygląda na zamarznięty (brak
listingu, wyszukiwania, dalszych wierszy, rozmiarów, podglądów w tle).
Poprawka: nie ufać samej fladze (zawsze wołać idempotentne `arm_frame_callback`,
które samo wykrywa utraconą klatkę) i uzbrajać pompę z punktów wejścia na wątku
DPG (klik, szukanie, klawisze, `show()`), albo napędzać ją `item_visible_handler`
okna. Test integracyjny z „kradzieżą” klatki.

**A-3. Podgląd HTML/Markdown/Word ucina prawą część treści przy domyślnej szerokości panelu.** **[potwierdzone]**
`_html.py:1370` (`chrome_w = max(content_w, 100)`), przycięcie w `:1339`. Pełny
Chrome w trybie `--headless=new` składa stronę na co najmniej ~500 px, a zrzut
jest przycinany do żądanej szerokości. Domyślne `preview_width=300` daje
`content_w=280`. Pomiar na prawdziwym Chrome: tekst wyśrodkowany x=208–279
(ucięty), wyrównany do prawej — brak; przy 600 px wszystko na miejscu. Zwykłe
akapity łamią się na ~500 px, więc ucina się koniec każdej linii. CI tego nie
łapie (Linux + chrome-headless-shell nie ma tego minimum).
Dodatkowo `_OVERSCAN=20` (`:139`, `:1327`) ucina prawdziwą treść, bo
`--hide-scrollbars` nie zostawia paska.
Poprawka: `chrome_w = max(content_w, 500)` i skalowanie w dół w
`_get_scaled_doc`; overscan 0 lub przycinanie do szerokości okna; test na
szerokości 280.

**A-4. CSP trybu bezpiecznego nigdy nie działa — deklaracja w README jest nieprawdziwa.** **[potwierdzone]**
`_html.py:1324-1328` z `:627-633`. `Html2Image.screenshot(html_str=…)` zawsze
opakowuje dokument we własny szablon `<html><head>…</head><body>{dokument}</body>`,
więc nasze `<!doctype>` i `<meta http-equiv="Content-Security-Policy">` trafiają
do `<body>`, gdzie Chrome ich nie stosuje (strona renderuje się też w trybie
quirks). Audytor potwierdził `--dump-dom`: wstrzyknięty skrypt wykonuje się w
pliku zapisanym przez html2image, a w tym samym dokumencie bez opakowania jest
blokowany. Jedyną barierą jest dziś sanitizer (nie znaleziono obejścia na 44
payloadach), ale README obiecuje dwie warstwy.
Poprawka: zapisywać plik samemu (`hti.load_str` + `hti.screenshot_loaded_file`);
test, że plik ładowany przez Chrome zaczyna się od `<!doctype html>`.

**A-5. Kontrakt API do ustalenia przed zamrożeniem.** **[potwierdzone w kodzie]**
Po 1.0 każda z tych zmian byłaby łamiąca albo przynajmniej sporna:
- **Pola logiczne `DialogConfig` nie są walidowane** (`_types.py:125-188`).
  `trusted_html_preview="false"` jest niepustym napisem, więc **włącza** tryb
  zaufany (skrypty i sieć w podglądzie `.html`); podobnie `modal="no"`,
  `allow_drag="False"`. README twierdzi, że złe wartości dają `TypeError`.
  Poprawka: `isinstance(v, bool)` dla każdego pola logicznego.
- **`FileDialog(...)` po cichu gubi argumenty** (`_dialog.py:165-174`):
  `FileDialog(config=cfg, modal=False)` ignoruje `modal`; `FileDialog(cb, cfg)`
  odrzuca `cfg` i bierze domyślne; `FileDialog("nie-funkcja")` przechodzi i
  wybucha dopiero przy OK. Poprawka: `TypeError` przy mieszaniu `config` z
  kwargs i dla niewywoływalnego callbacku.
- **Tryby zwracają więcej, niż obiecuje README** (README:191, „OPEN_FILES …
  returns files; OPEN_DIRS … returns folders only”): Ctrl+klik/Ctrl+A na
  folderze w `OPEN_FILES` zwraca folder (`_dialog.py:815-834`,
  `_keyboard.py:156-165`); wpisana nazwa jest zwracana bez sprawdzenia istnienia
  i typu (`_filesystem.py:286-294`); `OPEN_DIRS` bez zaznaczenia woła
  `callback([])`, nawet gdy użytkownik wszedł do szukanego folderu; folder w
  archiwum w `OPEN_DIRS` kończy się błędem „Could not extract”.
  Niezdokumentowane: Anuluj/Esc/zamknięcie okna nie wołają callbacku.
- **Nazwa pliku zostaje w polu po nawigacji** (`_dialog.py:865`, `:889-901`):
  klik `a.txt`, wejście do `sub`, OK → callback dostaje nieistniejące
  `…\sub\a.txt`; ponowne otwarcie dialogu i OK zwraca to samo.
  **[skrypt audytora, potwierdzone w kodzie]**
- **`SelectionCallback` wymaga parametru o nazwie `paths`** (`_types.py:30-33`):
  mypy odrzuca `def on_select(selected_files: list[str]) -> None` (wzorzec z
  README). Poprawka: `def __call__(self, paths: list[str], /) -> None`.
  **[skrypt audytora]**

Decyzja dla opiekuna: dopasować kod do README (zalecane: filtrować wynik według
trybu, `OPEN_DIRS` bez zaznaczenia zwraca bieżący folder, sprawdzać istnienie
wpisanej nazwy, czyścić pole nazwy przy nawigacji) albo opisać obecne
zachowanie w README jako kontrakt.

**A-6. Obrazy w PPTX dekodowane bez łącznego limitu.** **[kod; skrypt audytora]**
`renderers/document.py:643-656`, `:730-736`. Każdy obraz jest dekodowany do
float RGBA (do ~78 MiB sztuka), bez limitu liczby ani sumy pikseli; ten sam
obraz użyty N razy jest dekodowany N razy. Pomiar audytora: plik 46 KB z 20
odwołaniami do jednego PNG 1000×8000 → 879 MiB; 200 odwołań to ~9 GB (brak
pamięci po jednym kliknięciu). Kłóci się z deklarowanymi limitami
anty-bombowymi. Poprawka: budżet pikseli (np. 32 MP), dekodowanie każdego bloba
raz, placeholder dla reszty.

## B. Ważne przed 1.0 (tanie, a dotyczą bezpieczeństwa lub cyklu życia)

**B-1. Sanitizer HTML działa w czasie kwadratowym.** **[potwierdzone]**
`_html.py:606-618`. Zagnieżdżone `<div>`: 10 KiB 0,09 s, 21 KiB 0,21 s, 42 KiB
0,88 s (×2 rozmiar → ×4 czas); dla dopuszczalnych 2 MiB to dziesiątki minut na
jedynym wątku podglądu, bez anulowania. Poprawka: liniowy wstępny skan
(`html.parser`) z limitem liczby tagów i głębokości.

**B-2. `fd.destroy()` po `dpg.destroy_context()` zabija proces (segfault).** **[potwierdzone]**
Kolejność w README jest poprawna, ale odwrotna (np. `destroy_context()` wewnątrz
bloku `with FileDialog(...)`) kończy się naruszeniem pamięci całej aplikacji. Po
`destroy()` także `show()`/`hide()` rzucają surowy błąd DPG. Poprawka: wyraźne
zdanie w README („wywołaj `destroy()` przed `destroy_context()`”), decyzja, czy
`__enter__`/`__exit__` są publiczne, `RuntimeError` lub brak efektu po `destroy()`.

**B-3. Tekstura podglądu obrazu nie jest zwalniana.** **[potwierdzone w kodzie]**
`renderers/image.py:417-426`, `_preview.py:563-565`. `ImageRenderer.clear()` i
`PreviewPanel.destroy()` nie usuwają `_preview_tex_{tag}` (do 64 MiB, przez STB
nawet 1 GiB); rejestr tekstur jest elementem głównym, więc `FileDialog.destroy()`
go nie sprząta. Każda tekstura/font tworzy też nowy rejestr, którego nikt nie
usuwa (`image.py:331`, `document.py:730`, `_pdf.py:211`, `font.py:155`).

**B-4. Podgląd SQLite zmienia katalog użytkownika i źle pokazuje kolumny.** **[potwierdzone w kodzie; skrypt audytora]**
`_preview_sqlite.py:69, 95-105`. Dla bazy w trybie WAL `mode=ro` zostawia pliki
`-shm`/`-wal` obok bazy (z `immutable=1` nie). `PRAGMA table_info` pomija kolumny
generowane, a `SELECT *` je zwraca → wartości pod złymi nagłówkami. Komórki są
w całości ładowane do pamięci przed obcięciem (BLOB-y, `zeroblob`). Ścieżki UNC
dają „invalid uri authority”.

**B-5. Wyodrębnianie z archiwów: nadpisywanie i brak limitu pracy.** **[skrypt audytora]**
`vfs/_archive.py:203-205, 322, 364`, `_dialog.py:911-915`. Wszystkie członki
archiwum trafiają do jednego drzewa, więc nazwy różniące się wielkością liter
(np. `xt_TCPMSS.c`/`xt_tcpmss.c`) nadpisują się na NTFS — obie zwrócone ścieżki
mają tę samą treść. W solidnym 7z dotarcie do małego pliku dekompresuje wszystko
przed nim (1 GiB zer → 5,2 s, liniowo), a przy wyborze dzieje się to synchronicznie
w callbacku DPG. Poprawka: osobny podkatalog na członek; limit „bajtów przed
członkiem”; ekstrakcja jako zadanie w tle.

**B-6. Nieudany podgląd `.xlsx` blokuje plik w Windows.** **[skrypt audytora]**
`_preview_spreadsheet.py:60-63`. openpyxl nie zamyka ZipFile przy błędzie;
plik jest zablokowany (WinError 32) aż do pełnego GC. Poprawka: własne
`with open(path, "rb")` wokół ładowania.

**B-7. Pula wątków: wątek, który przeżył shutdown, zjada sygnały stopu.** **[skrypt audytora]**
`_job_manager.py:103-106` z `:233-234`, `:263-264`. Gdy shutdown przekroczy 2 s
(wolny podgląd przy zamykaniu ostatniego dialogu), kolejny `destroy()` blokuje
wątek przez pełne 2 s i zostawia 9 żywych wątków; przy dialogu tworzonym na każde
użycie wątki się mnożą. Poprawka: po każdym zadaniu `if generation !=
cls._pool_generation: return`.

## C. Do poprawy w rc2 lub 1.0.x

Interfejs i klawiatura:
- C-1. Fokus klawiatury to indeks wiersza; po sortowaniu/F5 Enter otwiera inny folder niż podświetlony (`_dialog.py:748-807`, `_keyboard.py:280-293`). [skrypt audytora]
- C-2. Pole wyszukiwania i `state.search_query` rozjeżdżają się: filtr, F5, Odśwież i nowy folder kasują wyszukiwanie, a tekst zostaje w polu; nawigacja też go nie czyści (`_dialog.py:959-962`, `dialog/_state.py:90`). [dwóch audytorów]
- C-3. Enter na separatorze „-- Subfolders --” idzie do folderu nadrzędnego (`_keyboard.py:288-289`).
- C-4. Strzałki Góra/Dół działają podczas pisania w polu nazwy i nadpisują wpisaną nazwę (`_keyboard.py:167-179`).
- C-5. Sortowanie malejące stawia pliki nad folderami; nowy listing nie jest sortowany według aktywnego nagłówka (`_dialog.py:773-805`).
- C-6. Okno błędu dialogu niemodalnego przed startem pętli renderowania rzuca wyjątek (`split_frame`, `_dialog.py:980-1005`).
- C-7. `~` nie jest rozwijane, `default_path=pathlib.Path(...)` daje `ValueError`.
- C-8. Typ ładunku przeciągania `ws_<tag>` przekracza 32 znaki przy długich tagach; ImGui go ucina i upuszczenie nie działa (niepotwierdzone w GUI) (`_dialog.py:223`).
- C-9. `file_filter` nie jest sprawdzany względem `DEFAULT_FILTER_LIST` przy `filter_list=None`; przy `multi_selection=False` Ctrl+klik podświetla drugi wiersz; dwuklik `.jar/.apk/.whl` wchodzi do archiwum, Enter zwraca plik.
- C-10. Cele pętli UI nie są przycinane, a nieudany konstruktor zostaje zarejestrowany (`_dialog.py:597-602`, `254-256`).
- C-11. Zduplikowane zadania rozmiarów folderów i nieograniczony cache rozmiarów (tylko `show_dir_size=True`).

Podglądy:
- C-12. Tekst UTF-8 > 256 KiB pokazuje się jako krzaki cp1250, gdy granica fragmentu przetnie znak; kodowanie jest zapamiętywane dla kolejnych stron; UTF-16-BE na stronie 2 dekodowane jako LE (`_preview.py:79-107`, `:538-549`). [potwierdzone w kodzie]
- C-13. Ukrycie i ponowne pokazanie panelu zostawia podgląd poprzedniego pliku (`_preview.py:227-233`, `:302`).
- C-14. Przejście klawiaturą na „..” nie anuluje trwającego ładowania (`_keyboard.py:247`: `clear()` zamiast `update(None)`).
- C-15. GIF omija limit 8192 px / 67 MP (sprawdzany jest ekran logiczny, nie płótno po `Image.open`) (`_preview_limits.py:113-130`, `:180-194`).
- C-16. Ścieżka STB bez limitu rozmiaru i na wątku DPG pod `dpg.mutex()`; używana przy instalacji bez numpy i gdy Pillow odrzuci obcięty JPEG (`image.py:258-307`).
- C-17. Obrazy 16-bitowe w skali szarości i float renderują się białe/czarne (`_preview_limits.py:302`).
- C-18. Orientacja EXIF ignorowana (zdjęcia pionowe leżą).
- C-19. Routing: członki archiwów routowane po nazwie wyświetlanej (`[a.zip] Makefile` → brak podglądu); `.bashrc` bez podglądu mimo komentarza; `.hdr/.pic` nigdy; `.dat` zawsze jako SQLite.
- C-20. Podgląd pliku podczas przeglądania wnętrza archiwum zawsze kończy się „Cannot read file” (ścieżka wirtualna trafia prosto do rendererów).
- C-21. Klik członka w tabeli podglądu archiwum: limit 256 KiB dla wszystkiego (obraz 1,2 MB → „Could not extract”), nieopisany w README.
- C-22. pdfium bez globalnej serializacji między dokumentami; prefetch nie podbija generacji (niepotwierdzone).

HTML:
- C-23. Tryb bezpieczny pokazuje treść `<title>`, `<style>` i `<script>` jako tekst (`_html.py:610-617`, `strip=True`).
- C-24. Tryb zaufany: `<base href>` wstawiany po `<link>`/`<script src>`, więc względne zasoby w `<head>` się nie ładują; `"<base" in lower` łapie też `<basefont>`.
- C-25. Word z obrazami > ~1,5 MB: HTML z mammoth przekracza 2 MiB → „Content too large”, bez awaryjnego podglądu tekstu.
- C-26. Linux/macOS: każdy render uruchamia `chrome --version` bez timeoutu i poza śledzeniem procesów (`_html.py:1029`).
- C-27. Anulowany render loguje fałszywy ERROR; render zaufany nie jest przycinany (8000 px wysokości); szczyt pamięci przycinania ~612 MiB dla 4010×8000; nierozpoznany format osadzonego obrazu jest przepuszczany; nieudane wyszukanie Chrome nie jest zapamiętywane. README: tryb zaufany może zająć 2×30 s, nie 30 s.

System plików:
- C-28. ZIP-y z Windows `tar.exe` (`./`, `./plik`) pokazują się puste; członek `x//y.txt` przerywa listing (`vfs/_archive.py:111-157`).
- C-29. Test integracyjny `test_rows_are_equally_tall_and_the_last_one_can_be_scrolled_to` raz nie przeszedł w pełnym przebiegu (3/3 przy osobnym uruchomieniu) — niestabilny `pump(5)` po `set_y_scroll`.
- C-30. Złącza (junctions) Windows są podążane przez indeks i liczenie rozmiarów (pętla dała 12 trafień dla 3 plików); `is_symlink()` ich nie wykrywa.
- C-31. ZIP w ZIP-ie, uszkodzone i szyfrowane nagłówkowo archiwa otwierają się jako pusty folder bez komunikatu.
- C-32. Linux: ścieżka archiwum spoza UTF-8 → `UnicodeEncodeError` (`archive_path.encode()` zamiast `os.fsencode`); `_get_session_temp_dir` nie jest bezpieczne wątkowo.

CI:
- C-33. Zadanie budujące paczkę do publikacji używa `cache: pip` (zalecane wyłączenie cache w workflowie publikacji).

## Co sprawdzono i jest poprawne

- Kolejność blokad `_entries_lock` → `_ui_lock`, liść `_lock` w `_frame_callback`; żaden wątek roboczy nie woła DPG (listing, rozmiary, dyski, podglądy, HTML, prefetch PDF).
- Liczniki generacji i bilety wyszukiwania; kolejka „ostatni wygrywa” podglądów, porzucanie kolejki przy anulowaniu; `submit()` w wyścigu z `shutdown()`; czas monotoniczny wszędzie.
- `destroy()` idempotentne, licznik instancji, ponowne tworzenie dialogu po zniszczeniu ostatniego, sprzątanie zasobów współdzielonych.
- Sanitizer: 44 payloady (srcset, link, meta refresh, base, svg/math href, style, @import, image-set, media/iframe/srcdoc, formaction, zakodowane `javascript:`, komentarze/CDATA/noscript/template, mXSS) — nic nie przechodzi; flaga trusted dociera tylko do `.html/.htm`.
- Chrome: lista argumentów bez powłoki, losowe nazwy, `--no-sandbox` tylko z `DPG_CHROME_NO_SANDBOX=1`, timeout 30 s, zabijanie drzewa procesów, brak pozostałości po renderach; rozmiar bufora `memmove` zgodny.
- ZipSlip (`../`, ścieżki absolutne, inne dyski), linki symboliczne w 7z, limity rozmiaru przed i w trakcie zapisu, szyfrowane archiwa odrzucane, bomby XML w docx/pptx/xlsx, zamykanie plików, `trusted_schema=OFF` i cytowanie identyfikatorów w SQLite.
- Wszystkie 22 pola `DialogConfig` opisane z poprawnymi domyślnymi; `__all__` zgodne z README; unikalne tagi i typy ładunku; równa wysokość wierszy tabeli; ładunek przeciągania `[full_path]`; przykłady i `demo.py` zgodne z API; paczka bez testów i audytów; CHANGELOG rc1 zgodny z kodem.
