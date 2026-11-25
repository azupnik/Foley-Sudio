"""Konfiguracja aplikacji: ścieżki, zmienne środowiskowe, token Hugging Face."""
from __future__ import annotations

import os
import threading
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
ENV_PATH = BASE_DIR / ".env"
load_dotenv(ENV_PATH)

# Katalog na projekty (wgrane filmy, wycięte fragmenty, warianty audio, eksporty)
DATA_DIR = Path(os.getenv("FOLEY_DATA_DIR", str(BASE_DIR / "data"))).resolve()
PROJECTS_DIR = DATA_DIR / "projects"
PROJECTS_DIR.mkdir(parents=True, exist_ok=True)

STATIC_DIR = BASE_DIR / "static"

# Ścieżki do FFmpeg / FFprobe (domyślnie z PATH)
FFMPEG = os.getenv("FFMPEG_BIN", "ffmpeg")
FFPROBE = os.getenv("FFPROBE_BIN", "ffprobe")

# Ile generacji naraz wysyłać do Hugging Face (ZeroGPU i tak kolejkuje; 1 = najbezpieczniej)
MAX_PARALLEL_GENERATIONS = max(1, int(os.getenv("MAX_PARALLEL_GENERATIONS", "1")))

# Ile sekund kontekstu przed/po fragmencie pokazywać w podglądzie wariantu
PREVIEW_PADDING_SEC = float(os.getenv("PREVIEW_PADDING_SEC", "2.0"))

# Maks. wysokość (px) wideo wysyłanego do modelu i używanego w podglądach
SEGMENT_MAX_HEIGHT = int(os.getenv("SEGMENT_MAX_HEIGHT", "720"))
PREVIEW_MAX_HEIGHT = int(os.getenv("PREVIEW_MAX_HEIGHT", "720"))

# Stała liczba klatek fragmentu wysyłanego do modelu (nagrania z telefonu mają zmienne FPS)
SEGMENT_FPS = int(os.getenv("SEGMENT_FPS", "25"))

# Częstotliwość próbkowania, w której pracuje miks (wynik eksportu też)
MIX_SAMPLE_RATE = 48000

# Bitrate audio w eksporcie (AAC). Wideo jest kopiowane bez rekompresji.
EXPORT_AUDIO_BITRATE = os.getenv("EXPORT_AUDIO_BITRATE", "256k")

HOST = os.getenv("HOST", "127.0.0.1")
PORT = int(os.getenv("PORT", "8000"))

# ElevenLabs Sound Effects (tekst → dźwięk) i Gemini (podpowiedź opisu dźwięku) — klucze z .env
ELEVENLABS_API_KEY = (os.getenv("ELEVENLABS_API_KEY") or "").strip() or None
ELEVENLABS_MODEL = os.getenv("ELEVENLABS_MODEL", "eleven_text_to_sound_v3")
GEMINI_API_KEY = (os.getenv("GEMINI_API_KEY") or "").strip() or None
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.8-flash")
# Gdy główny model jest przeciążony (503), ma wyczerpany limit (429) albo jest niedostępny,
# próbujemy kolejnych z listy (po przecinku):
GEMINI_FALLBACK_MODELS = [m.strip() for m in os.getenv(
    "GEMINI_FALLBACK_MODELS", "gemini-3.5-flash-lite,gemini-flash-lite-latest").split(",") if m.strip()]

# ---------------------------------------------------------------------------
# Token Hugging Face: z .env albo ustawiany z UI (w pamięci, opcjonalnie zapis do .env)
# ---------------------------------------------------------------------------
_token_lock = threading.Lock()
_hf_token: str | None = (os.getenv("HF_TOKEN") or "").strip() or None


def get_hf_token() -> str | None:
    with _token_lock:
        return _hf_token


def set_hf_token(token: str | None, persist: bool = False) -> None:
    global _hf_token
    token = (token or "").strip() or None
    with _token_lock:
        _hf_token = token
    if persist:
        _write_env_value("HF_TOKEN", token or "")


def mask_token(token: str | None) -> str | None:
    if not token:
        return None
    return token[:5] + "…" + token[-4:] if len(token) > 12 else "…"


def _write_env_value(key: str, value: str) -> None:
    lines: list[str] = []
    if ENV_PATH.exists():
        lines = ENV_PATH.read_text(encoding="utf-8").splitlines()
    out, found = [], False
    for line in lines:
        if line.strip().startswith(f"{key}="):
            out.append(f"{key}={value}")
            found = True
        else:
            out.append(line)
    if not found:
        out.append(f"{key}={value}")
    ENV_PATH.write_text("\n".join(out) + "\n", encoding="utf-8")
