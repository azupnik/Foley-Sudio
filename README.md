# Foley Studio

Lokalna aplikacja webowa do uzupełniania brakującego dźwięku (Foley / video-to-audio) w wybranych
fragmentach filmu za pomocą modeli AI na Hugging Face Spaces (MMAudio, HunyuanVideo-Foley)
oraz ElevenLabs Sound Effects (dźwięk z opisu), z podpowiedzią opisu od Gemini.

Zaznaczasz fragment → aplikacja wycina go **bez dźwięku** → wysyła do modelu → dostajesz kilka
propozycji → odsłuchujesz każdą **zsynchronizowaną z obrazem** → eksportujesz cały film, w którym
wybrana propozycja jest wklejona w zaznaczony przedział. Reszta filmu zostaje nienaruszona.

## Struktura projektu

```
Foley-Studio/
├── run.py                  # uruchomienie serwera (python run.py)
├── diagnose_space.py       # test Space'a: aktualne API + próba w obu formatach wideo
├── requirements.txt
├── .env.example            # szablon konfiguracji → skopiuj jako .env (klucze HF, ElevenLabs, Gemini)
├── app/
│   ├── main.py             # FastAPI: wszystkie endpointy REST
│   ├── config.py           # ustawienia, ścieżki, klucze z .env
│   ├── spaces_config.py    # ◀◀ NAZWY SPACES, ENDPOINTÓW I KOLEJNOŚĆ ARGUMENTÓW
│   ├── hf_client.py        # wywołania gradio_client (+ autodopasowanie, gdy API się zmieni)
│   ├── elevenlabs_client.py # ElevenLabs Sound Effects (tekst → dźwięk)
│   ├── gemini_client.py    # podpowiedź opisu dźwięku (Gemini ogląda niemy fragment)
│   ├── media.py            # FFmpeg: podgląd, wycinanie, atak dźwięku, miks, eksport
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
cd Foley-Studio
python -m venv .venv
# Windows:            .venv\Scripts\activate
# macOS / Linux:      source .venv/bin/activate
pip install -r requirements.txt
```

### 4. Klucze w pliku `.env`

Skopiuj `.env.example` jako `.env` (Windows: `copy .env.example .env`, macOS / Linux:
`cp .env.example .env`) i uzupełnij klucze. Plik `.env` jest w `.gitignore`, więc nie trafia do repozytorium.

| Klucz | Do czego | Skąd |
|---|---|---|
| `HF_TOKEN` | MMAudio i HunyuanVideo-Foley (limit GPU Twojego konta) | https://huggingface.co/settings/tokens → **Create new token** (zwykle wystarczy typ *Read*) |
| `ELEVENLABS_API_KEY` | źródło ElevenLabs Sound Effects | https://elevenlabs.io/app/settings/api-keys (klucz z uprawnieniem *Sound Effects*) |
| `GEMINI_API_KEY` | przycisk „Podpowiedz opis (Gemini)” | https://aistudio.google.com/apikey |

Bez `ELEVENLABS_API_KEY` źródło ElevenLabs jest wyłączone, a bez `GEMINI_API_KEY` przycisk podpowiedzi.
Po zmianie `.env` uruchom serwer ponownie.

Token Hugging Face możesz też wkleić w aplikacji: **⚙ Ustawienia → Hugging Face token** (zaznacz
„zapisz w .env”, żeby został po restarcie). Z tokenem generowanie liczy się do limitu GPU Twojego
konta (ZeroGPU). Bez tokenu Space'y działają na bardzo małym anonimowym limicie.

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
   zaznaczenie, `Spacja` = play/pauza, `M` = znacznik akcentu (dla ElevenLabs). `Shift` + przeciąganie
   po osi = nowe zaznaczenie.
3. **Wygeneruj**: wybierz źródło dźwięku, opis, liczbę propozycji i kliknij *Generuj*. Warianty
   pojawiają się na bieżąco.
   - **MMAudio / HunyuanVideo-Foley** widzą obraz fragmentu, opis jest opcjonalny
     (np. `creaky wooden door opening slowly`).
   - **ElevenLabs** nie widzi obrazu, więc opis jest wymagany. Ustaw **znacznik akcentu** na klatce
     kontaktu (`M` albo *⌖ teraz*): atak dźwięku (pierwsze przekroczenie progu −12 dB od szczytu)
     wyląduje dokładnie na znaczniku. Bez znacznika dźwięk zaczyna się razem z fragmentem. Kolejne
     propozycje mają prompt influence 0.3 / 0.6 / 0.9 (można wpisać jedną wartość). *Tło (zapętlone)*
     służy do ciągłych dźwięków (deszcz, szum, silnik).
   - **💡 Podpowiedz opis (Gemini)**: Gemini ogląda zaznaczony fragment bez dźwięku i proponuje
     3 opisy (akcent albo tło, przybliżony moment zdarzenia). Kliknięcie propozycji wstawia opis,
     a przycisk z czasem przewija film i ustawia znacznik. Ten czas trzeba sprawdzić na klatce, bo
     Gemini potrafi się pomylić o kilkaset ms. Pod przyciskiem widać, który model odpowiedział.
4. **Odsłuchaj**: *▶ Z obrazem* renderuje krótki klip (fragment ± 2 s) z podłożonym wariantem.
   *▶ Oryginał w tym oknie* pozwala porównać z oryginałem. Suwak *Głośność* i link *dopasuj do
   otoczenia* ustawiają poziom wariantu (modele często generują dużo głośniej niż oryginał). Dla
   akcentów z ElevenLabs *dopasuj do otoczenia* ustawia szczyt uderzenia (głośność chwilowa)
   6 dB nad otoczeniem; to punkt startowy do poprawienia suwakiem.
5. **Generuj ponownie** przy serii = nowa pula z tymi samymi ustawieniami i nowymi ziarnami.
6. **Eksport**: zaznacz *Do eksportu* przy wybranym wariancie (możesz wybrać po jednym wariancie
   dla kilku różnych fragmentów), ustaw tryb (*Zastąp* / *Zmiksuj z AI*) i kliknij
   *Eksportuj cały film*. *⬇ WAV* pobiera sam wariant.

## Gdzie są endpointy (do aktualizacji)

Space'y Hugging Face są w **`app/spaces_config.py`** — miejsca oznaczone `▼▼▼ SPACE / ENDPOINT ▼▼▼`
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

Pozostałe usługi:

| Usługa | Gdzie w kodzie | Endpoint | Model (zmiana w `.env`) |
|---|---|---|---|
| ElevenLabs Sound Effects | `app/elevenlabs_client.py` | `POST https://api.elevenlabs.io/v1/sound-generation` (text, duration_seconds, prompt_influence, loop, model_id) | `ELEVENLABS_MODEL`, domyślnie `eleven_text_to_sound_v3` |
| Gemini | `app/gemini_client.py` | `POST .../v1beta/models/{model}:generateContent` (wideo 10 FPS + prompt, odpowiedź JSON) | `GEMINI_MODEL`, domyślnie `gemini-3.8-flash`; zapasowe w `GEMINI_FALLBACK_MODELS` |

## Co dokładnie dzieje się z plikiem

- **Do modelu** idzie tylko zaznaczony fragment: bez dźwięku, H.264, maks. 720p, stałe 25 fps
  (HDR jest mapowany do SDR). Ustawienia w `.env`: `SEGMENT_MAX_HEIGHT`, `SEGMENT_FPS`.
  Ten sam fragment dostaje Gemini przy podpowiedzi opisu. Do ElevenLabs idzie tylko opis.
- **ElevenLabs**: wygenerowany dźwięk jest przesuwany tak, żeby jego atak trafił w znacznik,
  a potem docinany do długości fragmentu (WAV 48 kHz stereo, jak wyniki pozostałych modeli).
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
- **ElevenLabs**: krótkie opisy z materiałem i charakterem działają lepiej (np. `metal car crash,
  steel crunching` zamiast `landing onto concrete`, które często brzmi jak worek z piaskiem).
  Pliki ElevenLabs mają zwykle kilkadziesiąt–kilkaset ms ciszy przed uderzeniem, dlatego do
  znacznika dosuwany jest atak, a nie początek pliku.
- **Gemini**: darmowy klucz ma dzienny limit zapytań na model, a modele bywają przeciążone (503).
  Wtedy aplikacja od razu próbuje modeli z `GEMINI_FALLBACK_MODELS`.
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
| ElevenLabs wyszarzony / przycisk Gemini nieaktywny | Brak `ELEVENLABS_API_KEY` / `GEMINI_API_KEY` w `.env` — dopisz i uruchom serwer ponownie. |
| „ElevenLabs odrzucił klucz (401)” | Sprawdź `ELEVENLABS_API_KEY` i czy klucz ma uprawnienie *Sound Effects*. |
| „Gemini jest teraz niedostępny po stronie Google” | Modele przeciążone (503) albo wyczerpany dzienny limit (429). Spróbuj za chwilę albo zmień `GEMINI_MODEL` / `GEMINI_FALLBACK_MODELS` w `.env`. |
| „Znacznik akcentu musi leżeć wewnątrz zaznaczonego fragmentu” | Przesuń znacznik (`M` na właściwej klatce) albo zmień zaznaczenie. |
