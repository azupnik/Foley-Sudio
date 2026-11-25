"""ElevenLabs Sound Effects (tekst → dźwięk) — trzecie źródło obok modeli video-to-audio.

ElevenLabs nie widzi obrazu: generuje dźwięk z opisu, a w czasie ustawia go człowiek
(znacznik akcentu na klatce kontaktu, patrz media.find_attack / media.place_audio).
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import config

URL = "https://api.elevenlabs.io/v1/sound-generation?output_format=mp3_44100_128"
MIN_DURATION = 0.5
MAX_DURATION = 30.0
# Jak w sprintach 6-7: kolejne warianty z różnym prompt influence (0.3 swobodniej, 0.9 dosłowniej).
INFLUENCES = (0.3, 0.6, 0.9)
LABEL = "ElevenLabs Sound Effects (tekst → dźwięk)"


class ElevenLabsError(RuntimeError):
    pass


def available() -> bool:
    return bool(config.ELEVENLABS_API_KEY)


def clamp_duration(seconds: float) -> float:
    return round(min(MAX_DURATION, max(MIN_DURATION, seconds)), 2)


def generate(text: str, duration: float, influence: float, loop: bool, dst: Path) -> Path:
    """Generuje dźwięk i zapisuje mp3 w `dst`."""
    key = config.ELEVENLABS_API_KEY
    if not key:
        raise ElevenLabsError("Brak ELEVENLABS_API_KEY w pliku .env (uruchom serwer ponownie po dopisaniu).")
    body = json.dumps({
        "text": text,
        "duration_seconds": clamp_duration(duration),
        "prompt_influence": round(float(influence), 2),
        "loop": bool(loop),
        "model_id": config.ELEVENLABS_MODEL,
    }).encode("utf-8")

    last = ""
    for attempt in range(4):
        req = urllib.request.Request(URL, data=body, method="POST",
                                     headers={"xi-api-key": key, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=180) as r:
                audio = r.read()
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp = dst.with_name(dst.name + ".part")
            tmp.write_bytes(audio)
            tmp.replace(dst)
            return dst
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:300]
            last = f"HTTP {exc.code}: {detail}"
            if exc.code in (429, 500, 502, 503, 504) and attempt < 3:
                time.sleep(5 * (attempt + 1))
                continue
            if exc.code in (401, 403):
                raise ElevenLabsError(f"ElevenLabs odrzucił klucz ({exc.code}) — sprawdź ELEVENLABS_API_KEY "
                                      f"w .env i uprawnienie „Sound Effects” klucza. {detail}") from exc
            raise ElevenLabsError(f"ElevenLabs: {last}") from exc
        except urllib.error.URLError as exc:
            last = str(exc)
            time.sleep(3 * (attempt + 1))
    raise ElevenLabsError(f"ElevenLabs: {last}")
