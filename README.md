# Foley Studio

Lokalna aplikacja webowa do uzupełniania brakującego dźwięku (Foley / video-to-audio) w wybranych
fragmentach filmu za pomocą modeli AI na Hugging Face Spaces (MMAudio, HunyuanVideo-Foley).

Zaznaczasz fragment → aplikacja wycina go **bez dźwięku** → wysyła do modelu → dostajesz kilka
propozycji → odsłuchujesz każdą **zsynchronizowaną z obrazem** → eksportujesz cały film, w którym
wybrana propozycja jest wklejona w zaznaczony przedział. Reszta filmu zostaje nienaruszona.

## Struktura projektu

```
foley-studio/
├── run.py                  # uruchomienie serwera (python run.py)
├── diagnose_space.py       # test Space'a: aktualne API + próba w obu formatach wideo
├── requirements.txt
├── .env.example            # szablon konfiguracji → skopiuj jako .env
├── app/
│   ├── main.py             # FastAPI: wszystkie endpointy REST
│   ├── config.py           # ustawienia, ścieżki, HF_TOKEN
│   ├── spaces_config.py    # ◀◀ NAZWY SPACES, ENDPOINTÓW I KOLEJNOŚĆ ARGUMENTÓW
│   ├── hf_client.py        # wywołania gradio_client (+ autodopasowanie, gdy API się zmieni)
│   ├── media.py            # FFmpeg: podgląd, wycinanie, miks, eksport
│   └── store.py            # projekty (JSON na dysku) i zadania w tle
├── static/
│   ├── index.html          # interfejs
│   ├── style.css
│   └── app.js
└── data/                   # tworzony automatycznie: projekty, warianty, eksporty
```

## Uruchomienie krok po kroku

### 1. Python 3.10 lub nowszy
Sprawdź: `python --version` (na Windowsie może to być `py --version`).

### 2. FFmpeg (musi być w PATH: `ffmpeg` i `ffprobe`)

| System | Instalacja |
|---|---|
| **Windows** | `winget install Gyan.FFmpeg` (albo `choco install ffmpeg`). Zamknij i otwórz ponownie terminal. |
| **macOS** | `brew install ffmpeg` |
| **Ubuntu / Debian** | `sudo apt update && sudo apt install ffmpeg` |

Sprawdź: `ffmpeg -version` i `ffprobe -version`. Potrzebny FFmpeg 5.0 lub nowszy.
Jeśli nie chcesz dodawać go do PATH, wpisz pełne ścieżki w `.env` (`FFMPEG_BIN`, `FFPROBE_BIN`).

### 3. Środowisko i biblioteki

```bash
cd foley-studio
python -m venv .venv
# Windows:            .venv\Scripts\activate
# macOS / Linux:      source .venv/bin/activate
pip install -r requirements.txt
```

### 4. Token Hugging Face (`HF_TOKEN`)

1. Wejdź na https://huggingface.co/settings/tokens → **Create new token** (zwykle wystarczy typ *Read*).
2. Skopiuj `.env.example` jako `.env` i wklej token:
   ```
   HF_TOKEN=hf_twójtoken
   ```
   **Albo** wklej go w aplikacji: **⚙ Ustawienia → Hugging Face token** (zaznacz „zapisz w .env”, żeby
   został po restarcie).

Z tokenem generowanie liczy się do limitu GPU Twojego konta (ZeroGPU). Bez tokenu Space'y działają
na bardzo małym anonimowym limicie.

### 5. Start

```bash
python run.py
```
Otwórz **http://127.0.0.1:8000**.

## Jak używać

1. **Wgraj film** (MP4, MOV, MKV, WEBM). Pliki z telefonu (HEVC, HDR, zmienne FPS) są automatycznie
   konwertowane do lekkiej kopii podglądowej; oryginał zostaje bez zmian.
2. **Zaznacz fragment**: przeciągnij fioletowe uchwyty na osi czasu, wpisz czasy ręcznie albo użyj
   skrótów: `I` = początek, `O` = koniec, `←`/`→` = klatka, `Shift`+strzałki = 1 s, `P` = odtwórz
   zaznaczenie, `Spacja` = play/pauza. `Shift` + przeciąganie po osi = nowe zaznaczenie.
3. **Wygeneruj**: wybierz model, opcjonalnie wpisz opis (np. `creaky wooden door opening slowly`),
   liczbę propozycji i kliknij *Generuj*. Warianty pojawiają się na bieżąco.
4. **Odsłuchaj**: *▶ Z obrazem* renderuje krótki klip (fragment ± 2 s) z podłożonym wariantem.
   *▶ Oryginał w tym oknie* pozwala porównać z oryginałem. Suwak *Głośność* i link *dopasuj do
   otoczenia* ustawiają poziom wariantu (modele często generują dużo głośniej niż oryginał).
5. **Generuj ponownie** przy serii = nowa pula z tymi samymi ustawieniami i nowymi ziarnami.
6. **Eksport**: zaznacz *Do eksportu* przy wybranym wariancie (możesz wybrać po jednym wariancie
   dla kilku różnych fragmentów), ustaw tryb (*Zastąp* / *Zmiksuj z AI*) i kliknij
   *Eksportuj cały film*. *⬇ WAV* pobiera sam wariant.

## Gdzie są endpointy Spaces (do aktualizacji)

Wszystko w **`app/spaces_config.py`** — miejsca oznaczone `▼▼▼ SPACE / ENDPOINT ▼▼▼`
i `▼▼▼ KOLEJNOŚĆ ARGUMENTÓW ▼▼▼`:

| Model | `space_id` | `api_name` | argumenty |
|---|---|---|---|
| MMAudio | `hkchengrex/MMAudio` | `/video_to_audio` | video, prompt, negative_prompt, seed, steps, cfg, duration |
| HunyuanVideo-Foley | `tencent/HunyuanVideo-Foley` | `/process_inference` | video, prompt, cfg, steps, num_samples |

Aktualne API Space'a zobaczysz w aplikacji: **⚙ Ustawienia → Pokaż API**. Jeśli liczba parametrów
się zmieni, aplikacja najpierw spróbuje dopasować je po nazwach (seed, steps, guidance…), a jeśli
to się nie uda, pokaże przy wariancie błąd z listą aktualnych parametrów — wtedy popraw `args`.
Samo wywołanie jest w `app/hf_client.py` (komentarz `▼▼▼ WYWOŁANIE ENDPOINTU ▼▼▼`).

Jeśli Space Hunyuana dostanie parametr *negative prompt*, dopisz `"negative_prompt"` w `args`
i ustaw `supports_negative_prompt=True`, a pole pojawi się w interfejsie.

## Co dokładnie dzieje się z plikiem

- **Do modelu** idzie tylko zaznaczony fragment: bez dźwięku, H.264, maks. 720p, stałe 25 fps
  (HDR jest mapowany do SDR). Ustawienia w `.env`: `SEGMENT_MAX_HEIGHT`, `SEGMENT_FPS`.
- **Eksport**: obraz jest kopiowany bez rekompresji (`-c:v copy`, bit w bit taki sam). Oryginalne
  audio poza fragmentami ma niezmieniony poziom; w fragmencie jest wyciszane (tryb *Zastąp*) albo
  ściszane o ustawioną liczbę dB (tryb *Zmiksuj*), z przenikaniem na brzegach (domyślnie 40 ms).
- Ścieżka audio w eksporcie jest kodowana ponownie (AAC 256 kb/s, 48 kHz stereo) — tego nie da
  się uniknąć, skoro zmieniamy jej fragment. Bitrate zmienisz w `EXPORT_AUDIO_BITRATE`.
- Eksport bierze pierwszą ścieżkę wideo i pierwszą audio. Dodatkowe ścieżki (np. dźwięk przestrzenny
  Apple APAC z iPhone'a, napisy) są pomijane, a dźwięk wielokanałowy (5.1) jest miksowany do stereo.
- MP4/MOV/M4V wychodzą w tym samym kontenerze, inne formaty jako MKV.

## Wskazówki

- **MMAudio** jest uczony na klipach 8 s — najlepiej działa na fragmentach 1–8 s. Ma parametr `seed`,
  więc ten sam seed + te same ustawienia dają powtarzalny wynik.
- **HunyuanVideo-Foley** w Space nie ma parametru seed — każde wywołanie losuje inaczej.
- Prompty po angielsku działają lepiej. Negative prompt `music` (domyślny w MMAudio) zapobiega
  dodawaniu podkładu muzycznego; dla scen z dialogiem dopisz `speech, talking`.
- Modele nie generują zrozumiałej mowy — aplikacja jest do efektów i tła, nie do dialogów.
- `MAX_PARALLEL_GENERATIONS=1` (domyślnie) wysyła warianty po kolei — tak jest najbezpieczniej dla
  limitu ZeroGPU (każde wywołanie rezerwuje GPU na określony czas).

## Rozwiązywanie problemów

| Objaw | Co zrobić |
|---|---|
| „Nie znaleziono FFmpeg” | Zainstaluj FFmpeg, otwórz nowy terminal, uruchom serwer ponownie (albo ustaw `FFMPEG_BIN`). |
| „exceeded your GPU quota” | Wyczerpany dzienny limit GPU. Sprawdź token w Ustawieniach; konto PRO ma większy limit. |
| „The upstream Gradio app has raised an exception…” | Space zgłosił błąd wewnętrzny. Aplikacja sama próbuje drugiego formatu wideo; jeśli to nie pomoże, uruchom `python diagnose_space.py mmaudio` (albo `hunyuan`) i sprawdź Space w przeglądarce z tym samym plikiem. |
| „nie ma endpointu …” / „API … zmieniło się” | ⚙ Ustawienia → Pokaż API i popraw `app/spaces_config.py`. |
| Space „sleeping” / długie czekanie | Space się wybudza albo jest kolejka — pierwsze wywołanie może trwać kilka minut. |
| Film nie odtwarza się w przeglądarce | Podgląd jest tworzony automatycznie; jeśli to zawiedzie, przekonwertuj plik do H.264 MP4. |
| Wariant „Przerwane (restart serwera)” | Zadania w kolejce nie przetrwają restartu — kliknij *Ponów*. |
