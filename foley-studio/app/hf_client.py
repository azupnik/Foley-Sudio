"""Wywołania Hugging Face Spaces przez gradio_client.

Nazwy Space'ów, endpointów i kolejność argumentów są w app/spaces_config.py.
"""
from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import Any

from .spaces_config import AUTO_MATCH_KEYWORDS, SPACES, SpaceSpec

log = logging.getLogger("foley.hf")

MEDIA_EXT = {".mp4", ".mov", ".webm", ".mkv", ".m4v", ".wav", ".flac", ".mp3", ".ogg", ".m4a", ".aac"}

_clients: dict[tuple[str, str | None], Any] = {}
_api_info: dict[tuple[str, str | None], dict] = {}
_lock = threading.Lock()


class SpaceError(RuntimeError):
    pass


def _import_gradio_client():
    try:
        from gradio_client import Client, handle_file  # noqa: F401
        return Client, handle_file
    except ImportError as exc:  # pragma: no cover
        raise SpaceError("Brak pakietu gradio_client. Uruchom: pip install -r requirements.txt") from exc


def get_client(spec: SpaceSpec, token: str | None):
    Client, _ = _import_gradio_client()
    key = (spec.space_id, token)
    with _lock:
        if key in _clients:
            return _clients[key]
    try:
        try:
            client = Client(spec.space_id, token=token, verbose=False)   # gradio_client >= 1.0
        except TypeError:
            client = Client(spec.space_id, hf_token=token, verbose=False)  # starsze wersje
    except Exception as exc:  # noqa: BLE001
        raise SpaceError(f"Nie udało się połączyć ze Space {spec.space_id}: {exc}") from exc
    with _lock:
        _clients[key] = client
    return client


def reset_clients() -> None:
    """Po zmianie tokenu — tworzymy klientów od nowa."""
    with _lock:
        _clients.clear()
        _api_info.clear()


def view_api_text(model_key: str, token: str | None) -> str:
    spec = SPACES[model_key]
    client = get_client(spec, token)
    try:
        text = client.view_api(print_info=False, return_format="str")
    except TypeError:
        text = None
    if not text:
        import contextlib
        import io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            client.view_api()
        text = buf.getvalue()
    header = (f"Space: {spec.space_id}\nEndpoint w konfiguracji: {spec.api_name}\n"
              f"ARGS w konfiguracji: {spec.args}\n\n")
    return header + str(text)


def _endpoint_params(spec: SpaceSpec, client, token: str | None) -> list[dict] | None:
    key = (spec.space_id, token)
    with _lock:
        info = _api_info.get(key)
    if info is None:
        try:
            info = client.view_api(print_info=False, return_format="dict") or {}
        except Exception as exc:  # noqa: BLE001
            log.warning("view_api() nie zadziałało dla %s: %s", spec.space_id, exc)
            return None
        with _lock:
            _api_info[key] = info
    endpoints = info.get("named_endpoints", {}) or {}
    if spec.api_name not in endpoints:
        available = ", ".join(endpoints.keys()) or "(brak)"
        raise SpaceError(
            f"Space {spec.space_id} nie ma endpointu {spec.api_name}. Dostępne: {available}. "
            f"Zaktualizuj api_name w app/spaces_config.py.")
    return endpoints[spec.api_name].get("parameters", [])


VIDEO_FORMATS = ("dict", "file")
_video_fmt_ok: dict[str, str] = {}   # space_id -> format, który zadziałał


def guess_video_format(param: dict | None) -> str:
    """Format wejścia wideo na podstawie view_api():
       "dict" = {"video": plik, "subtitles": None}  (gr.Video w Gradio 4/5)
       "file" = sam plik (handle_file)              (gr.File, część Space'ów na Gradio 6)"""
    if not param:
        return "dict"
    comp = (param.get("component") or "").lower()
    if comp in ("file", "uploadbutton"):
        return "file"
    py_type = str((param.get("python_type") or {}).get("type", ""))
    schema = json.dumps(param.get("type") or {})
    if "subtitles" in py_type or "subtitles" in schema:
        return "dict"
    low = py_type.strip().lower()
    if low in ("filepath", "str") or low.startswith("dict(path"):
        return "file"
    return "dict"


def _video_payload(path: Path, fmt: str, handle_file):
    if fmt == "file":
        return handle_file(str(path))
    return {"video": handle_file(str(path)), "subtitles": None}


def _value_for(key: Any, values: dict, video_fmt: str, handle_file):
    if isinstance(key, tuple) and len(key) == 2 and key[0] == "const":
        return key[1]
    if key == "video":
        return _video_payload(values["video"], video_fmt, handle_file)
    return values[key]


def _video_param(spec: SpaceSpec, params: list[dict] | None) -> dict | None:
    if not params:
        return None
    if len(params) == len(spec.args) and "video" in spec.args:
        return params[spec.args.index("video")]
    return next((p for p in params if "video" in f"{p.get('parameter_name')} {p.get('label')}".lower()), None)


def _build_call(spec: SpaceSpec, params: list[dict] | None, values: dict, handle_file,
                video_fmt: str):
    """Zwraca (args, kwargs) do client.predict."""
    # 1) Konfiguracja z spaces_config.ARGS, jeśli pasuje do API (albo API nieznane)
    if params is None or len(params) == len(spec.args):
        return [_value_for(key, values, video_fmt, handle_file) for key in spec.args], {}

    # 2) Liczba parametrów się zmieniła — dopasowanie po nazwach
    kwargs, unmatched = {}, []
    used: set[str] = set()
    for p in params:
        name = p.get("parameter_name") or ""
        label = (p.get("label") or "")
        hay = f"{name} {label}".lower()
        matched = None
        for vkey, words in AUTO_MATCH_KEYWORDS:
            if vkey in used:
                continue
            if any(w in hay for w in words):
                matched = vkey
                break
        if matched and name:
            used.add(matched)
            kwargs[name] = _value_for(matched, values, video_fmt, handle_file)
        elif not p.get("parameter_has_default"):
            unmatched.append(f"{name or '?'} ({label}, {p.get('component')})")
    if "video" not in used or unmatched:
        raise SpaceError(
            f"API Space'a {spec.space_id}{spec.api_name} zmieniło się "
            f"({len(params)} parametrów, w konfiguracji {len(spec.args)}). "
            f"Popraw ARGS w app/spaces_config.py. Aktualne parametry:\n{describe_params(params)}")
    log.warning("ARGS z konfiguracji nie pasują do %s — używam dopasowania po nazwach: %s",
                spec.api_name, list(kwargs))
    return [], kwargs


def describe_params(params: list[dict]) -> str:
    return "\n".join(
        f"  {i + 1}. {p.get('parameter_name')} — {p.get('label')} [{p.get('component')}] "
        f"typ={(p.get('python_type') or {}).get('type')!r} domyślnie={p.get('parameter_default')!r}"
        for i, p in enumerate(params))


def _collect_media(obj: Any, out: list[Path]) -> None:
    if obj is None:
        return
    if isinstance(obj, (str, Path)):
        p = Path(str(obj))
        try:
            if p.suffix.lower() in MEDIA_EXT and p.exists():
                out.append(p)
        except OSError:
            pass
        return
    if isinstance(obj, dict):
        for k in ("video", "path", "value", "name"):
            if k in obj:
                _collect_media(obj[k], out)
        return
    if isinstance(obj, (list, tuple)):
        for item in obj:
            _collect_media(item, out)


GENERIC_ERROR = "upstream gradio app has raised an exception"


def generate(model_key: str, *, video_path: Path, prompt: str, negative_prompt: str,
             seed: int | None, steps: int, cfg: float, duration: float,
             token: str | None) -> Path:
    """Wysyła niemy fragment do Space'a i zwraca ścieżkę do pobranego wyniku (mp4/wav)."""
    _, handle_file = _import_gradio_client()
    spec = SPACES[model_key]
    client = get_client(spec, token)
    params = _endpoint_params(spec, client, token)
    values = {
        "video": video_path,
        "prompt": prompt or "",
        "negative_prompt": negative_prompt or "",
        "seed": int(seed) if seed is not None else -1,
        "steps": int(steps),
        "cfg": float(cfg),
        "duration": round(float(duration), 2),
        "num_samples": 1,
    }

    # Kolejność prób formatu wideo: wymuszony w spaces_config → ten, który już zadziałał →
    # zgadnięty z view_api() → drugi format (tylko gdy Space zwróci ogólny błąd).
    if spec.video_format in VIDEO_FORMATS:
        formats = [spec.video_format]
    else:
        first = _video_fmt_ok.get(spec.space_id) or guess_video_format(_video_param(spec, params))
        formats = [first] + [f for f in VIDEO_FORMATS if f != first]

    errors: list[str] = []
    for attempt, fmt in enumerate(formats):
        args, kwargs = _build_call(spec, params, values, handle_file, fmt)
        try:
            # ▼▼▼ WYWOŁANIE ENDPOINTU (api_name z spaces_config.py) ▼▼▼
            result = client.predict(*args, api_name=spec.api_name, **kwargs)
        except Exception as exc:  # noqa: BLE001
            msg = str(exc) or exc.__class__.__name__
            low = msg.lower()
            log.warning("%s (format wideo %s) — błąd: %s", spec.space_id, fmt, msg)
            if "quota" in low or "zerogpu" in low or ("gpu" in low and "exceed" in low):
                raise SpaceError(f"{spec.label}: {msg} — wyczerpany limit GPU. Sprawdź, czy "
                                 "HF_TOKEN jest ustawiony (konto PRO ma większy limit).") from exc
            errors.append(f"[format wideo „{fmt}”] {msg}")
            if GENERIC_ERROR in low and attempt + 1 < len(formats):
                continue  # spróbuj drugiego formatu
            raise SpaceError(
                f"{spec.label}: " + " | ".join(errors) +
                f"\n\nSpace zgłosił błąd wewnętrzny. Sprawdź: (1) czy Space działa w przeglądarce "
                f"(https://huggingface.co/spaces/{spec.space_id}) z tym plikiem: {video_path}; "
                f"(2) uruchom: python diagnose_space.py {spec.key} — pokaże aktualne API "
                f"i sprawdzi oba formaty wideo.") from exc
        _video_fmt_ok[spec.space_id] = fmt
        found: list[Path] = []
        _collect_media(result, found)
        if not found:
            raise SpaceError(f"{spec.label}: Space zwrócił nieoczekiwany wynik: {str(result)[:400]}")
        return found[0]
    raise SpaceError(f"{spec.label}: " + " | ".join(errors))
