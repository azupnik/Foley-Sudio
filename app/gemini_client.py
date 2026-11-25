"""Gemini jako podpowiedź opisu dźwięku dla zaznaczonego fragmentu.

Gemini dostaje tylko niemy fragment (ten sam, który idzie do modeli video-to-audio) i proponuje,
jaki dźwięk tam pasuje: gotowy prompt po angielsku + typ (akcent / tło) + przybliżony moment.
Nie wstawia niczego w czasie — w sprincie 7 jego czasy były niedokładne (mediana ok. 0,7 s),
więc moment jest tylko wskazówką; znacznik ustawia człowiek na klatce.
"""
from __future__ import annotations

import base64
import json
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import config

API = "https://generativelanguage.googleapis.com"
INLINE_LIMIT = 14 * 1024 * 1024   # większe pliki idą przez Files API

PROMPT = (
    "To jest krótki fragment filmu bez dźwięku, długość {dur:.1f} s. Ktoś chce dodać do niego brakujący "
    "dźwięk: efekt (Foley) albo tło. Zaproponuj {n} najlepiej pasujące dźwięki, od najważniejszego. "
    "Dla każdego podaj: "
    "prompt - krótki opis dźwięku po angielsku (5-15 słów) dla generatora efektów dźwiękowych, z materiałem "
    "i charakterem dźwięku (np. \"heavy wooden door slamming shut, deep low thud\"); "
    "typ - \"akcent\" (pojedyncze zdarzenie: uderzenie, stuknięcie, kliknięcie, krok) albo \"tlo\" "
    "(ciągły dźwięk: wiatr, deszcz, szum wnętrza, silnik); "
    "moment - dla akcentu czas w sekundach od początku fragmentu, w którym na obrazie następuje kontakt "
    "albo zdarzenie, dla tła null; "
    "opis - jedno krótkie zdanie po polsku: co widać i dlaczego ten dźwięk. "
    "Nie proponuj muzyki ani mowy. "
    "Odpowiedz tylko JSON-em w formacie: "
    "{{\"scena\": \"jedno zdanie po polsku\", \"propozycje\": "
    "[{{\"prompt\": \"...\", \"typ\": \"akcent\", \"moment\": 1.2, \"opis\": \"...\"}}]}}"
)


class GeminiError(RuntimeError):
    pass


def available() -> bool:
    return bool(config.GEMINI_API_KEY)


def _http(url: str, data: bytes | None = None, headers: dict | None = None, method: str | None = None,
          timeout: float = 180) -> tuple[int, dict, bytes]:
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()
    except Exception as exc:  # noqa: BLE001
        return 0, {}, str(exc).encode()


def _video_part(video: Path, key: str) -> dict:
    data = video.read_bytes()
    meta = {"videoMetadata": {"fps": 10}}   # domyślnie Gemini ogląda 1 kl./s i gubi szybkie zdarzenia (sprint 2)
    if len(data) <= INLINE_LIMIT:
        return {"inlineData": {"mimeType": "video/mp4", "data": base64.b64encode(data).decode()}, **meta}
    # Files API (jak w skryptach sprintu 7)
    st, h, b = _http(f"{API}/upload/v1beta/files", method="POST",
                     data=json.dumps({"file": {"display_name": video.name}}).encode(),
                     headers={"x-goog-api-key": key, "X-Goog-Upload-Protocol": "resumable",
                              "X-Goog-Upload-Command": "start",
                              "X-Goog-Upload-Header-Content-Length": str(len(data)),
                              "X-Goog-Upload-Header-Content-Type": "video/mp4",
                              "Content-Type": "application/json"})
    up = {k.lower(): v for k, v in h.items()}.get("x-goog-upload-url")
    if not up:
        raise GeminiError(f"Gemini: nie udało się rozpocząć wysyłania pliku ({st}): {b[:200]!r}")
    st, h, b = _http(up, data=data, method="POST",
                     headers={"Content-Length": str(len(data)), "X-Goog-Upload-Offset": "0",
                              "X-Goog-Upload-Command": "upload, finalize"}, timeout=600)
    f = json.loads(b)["file"]
    for _ in range(60):
        if f.get("state") != "PROCESSING":
            break
        time.sleep(3)
        _, _, b = _http(f"{API}/v1beta/{f['name']}", headers={"x-goog-api-key": key})
        f = json.loads(b)
    return {"fileData": {"mimeType": "video/mp4", "fileUri": f["uri"]}, **meta}


def _error_text(body: bytes) -> str:
    try:
        err = json.loads(body).get("error", {})
        return f"{err.get('status', '')}: {err.get('message', '')}"[:200]
    except (ValueError, AttributeError):
        return body[:200].decode("utf-8", "replace")


def _parse(text: str) -> dict:
    text = text.strip().strip("`")
    text = re.sub(r"^json\s*", "", text, flags=re.I)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, flags=re.S)
        if m:
            return json.loads(m.group(0))
        raise


def _normalize(raw: dict, duration: float) -> tuple[str, list[dict]]:
    scene = str(raw.get("scena") or raw.get("scene") or "").strip()
    out = []
    for s in raw.get("propozycje") or raw.get("suggestions") or []:
        prompt = str(s.get("prompt") or "").strip()
        if not prompt:
            continue
        kind = "tlo" if str(s.get("typ") or "").lower().startswith("t") else "akcent"
        moment = s.get("moment")
        try:
            moment = None if moment is None or kind == "tlo" else round(min(duration, max(0.0, float(moment))), 2)
        except (TypeError, ValueError):
            moment = None
        out.append({"prompt": prompt, "kind": kind, "moment": moment, "why": str(s.get("opis") or "").strip()})
    return scene, out


def suggest(video: Path, duration: float, n: int = 3) -> dict:
    key = config.GEMINI_API_KEY
    if not key:
        raise GeminiError("Brak GEMINI_API_KEY w pliku .env (uruchom serwer ponownie po dopisaniu).")
    part = _video_part(video, key)
    models = [config.GEMINI_MODEL] + [m for m in config.GEMINI_FALLBACK_MODELS if m != config.GEMINI_MODEL]

    errors = []
    codes: dict[str, int] = {}   # ostatni kod HTTP dla każdego modelu
    t0 = time.time()
    for mi, model in enumerate(models):
        last_model = mi == len(models) - 1
        gen_cfg = {"responseMimeType": "application/json", "thinkingConfig": {"thinkingLevel": "LOW"}}
        for attempt in range(3):
            body = {"contents": [{"parts": [part, {"text": PROMPT.format(dur=duration, n=n)}]}],
                    "generationConfig": gen_cfg}
            st, _, b = _http(f"{API}/v1beta/models/{model}:generateContent", method="POST",
                             data=json.dumps(body).encode(),
                             headers={"x-goog-api-key": key, "Content-Type": "application/json"})
            if st == 200:
                resp = json.loads(b)
                try:
                    parts = resp["candidates"][0]["content"]["parts"]
                except (KeyError, IndexError):
                    errors.append(f"{model}: pusta odpowiedź ({str(resp)[:200]})")
                    break
                text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
                try:
                    scene, sugg = _normalize(_parse(text), duration)
                except (json.JSONDecodeError, AttributeError) as exc:
                    errors.append(f"{model}: nie udało się odczytać JSON ({exc}): {text[:200]}")
                    break
                return {"model": model, "scene": scene, "suggestions": sugg,
                        "elapsed": round(time.time() - t0, 1)}
            msg = _error_text(b)
            if st == 400 and "thinking" in msg.lower() and "thinkingConfig" in gen_cfg:
                gen_cfg = {"responseMimeType": "application/json"}   # model bez thinkingLevel
                continue
            errors.append(f"{model}: HTTP {st} {msg}")
            codes[model] = st
            # przeciążony / limit: od razu następny model; czekamy i ponawiamy tylko na ostatnim
            if st in (429, 500, 503) and last_model and attempt < 2:
                time.sleep(4 * (attempt + 1))
                continue
            break
    if codes and all(c in (429, 500, 503) for c in codes.values()):
        why = {503: "przeciążony", 500: "błąd serwera", 429: "wyczerpany limit"}
        raise GeminiError("Gemini jest teraz niedostępny po stronie Google — spróbuj za chwilę. "
                          + ", ".join(f"{m}: {why[c]} ({c})" for m, c in codes.items())
                          + ". Model zmienisz w .env (GEMINI_MODEL, GEMINI_FALLBACK_MODELS).")
    raise GeminiError("Gemini nie odpowiedział: " + " | ".join(errors))
