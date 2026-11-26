"""Foley Studio — lokalna aplikacja do uzupełniania dźwięku w fragmentach wideo za pomocą AI."""
from __future__ import annotations

import hashlib
import json
import logging
import random
import re
import shutil
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import config, elevenlabs_client, gemini_client, hf_client, media
from .spaces_config import SPACES
from .store import export_pool, generation_pool, jobs, new_id, projects

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("foley")

ALLOWED_EXT = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi"}
MIN_SEGMENT = 1.0  # s — MMAudio przyjmuje duration >= 1
EL = "elevenlabs"  # klucz modelu ElevenLabs (nie jest Space'em na Hugging Face)
EL_PREROLL = 0.3   # s zapasu w generowanym dźwięku przed atakiem (pliki ElevenLabs mają ciszę na początku)


def _model_label(key: str) -> str:
    return elevenlabs_client.LABEL if key == EL else SPACES[key].label


@asynccontextmanager
async def lifespan(_app: FastAPI):
    projects.mark_interrupted()
    ff = media.check_ffmpeg()
    if not ff["ffmpeg"] or not ff["ffprobe"]:
        log.error("Nie znaleziono ffmpeg/ffprobe w PATH — zobacz README (instalacja FFmpeg).")
    if not config.get_hf_token():
        log.warning("Brak HF_TOKEN — ustaw go w .env albo w Ustawieniach aplikacji.")
    log.info("Foley Studio: http://%s:%s", config.HOST, config.PORT)
    yield


app = FastAPI(title="Foley Studio", lifespan=lifespan)


# ---------------------------------------------------------------------------
# Modele żądań
# ---------------------------------------------------------------------------
class TokenRequest(BaseModel):
    token: str = ""
    persist: bool = False


class GenerateRequest(BaseModel):
    model: str
    start: float
    end: float
    prompt: str = ""
    negative_prompt: str | None = None
    num_variants: int = Field(3, ge=1, le=8)
    seed: int | None = None
    steps: int | None = Field(None, ge=1, le=200)
    cfg: float | None = Field(None, ge=0.0, le=30.0)
    # tylko ElevenLabs:
    marker: float | None = None          # czas w filmie [s], w który ma trafić atak dźwięku
    influence: float | None = Field(None, ge=0.0, le=1.0)   # None = kolejne warianty 0.3 / 0.6 / 0.9
    sound_duration: float | None = Field(None, ge=0.5, le=30.0)
    loop: bool = False                   # tło zapętlone (np. deszcz, szum)


class SuggestRequest(BaseModel):
    start: float
    end: float
    n: int = Field(3, ge=1, le=5)


class MixParams(BaseModel):
    mode: str = Field("replace", pattern="^(replace|mix)$")
    fade_ms: float = Field(40, ge=0, le=2000)
    original_db_in_mix: float = Field(-6, ge=-60, le=12)


class PreviewRequest(MixParams):
    gain_db: float = Field(0, ge=-40, le=24)


class OriginalPreviewRequest(BaseModel):
    start: float
    end: float


class ExportItem(BaseModel):
    variant_id: str
    gain_db: float = Field(0, ge=-40, le=24)


class ExportRequest(MixParams):
    items: list[ExportItem] = Field(..., min_length=1)


# ---------------------------------------------------------------------------
# Pomocnicze
# ---------------------------------------------------------------------------
def _load(pid: str) -> dict:
    try:
        return projects.load(pid)
    except KeyError:
        raise HTTPException(404, "Nie ma takiego projektu.") from None


def _variant(p: dict, vid: str) -> dict:
    for v in p["variants"]:
        if v["id"] == vid:
            return v
    raise HTTPException(404, "Nie ma takiego wariantu.")


def _source(p: dict) -> Path:
    return projects.dir(p["id"]) / p["source"]


def _safe_stem(name: str) -> str:
    stem = Path(name).stem
    return re.sub(r"[^\w\-]+", "_", stem, flags=re.UNICODE).strip("_")[:60] or "film"


def _tc(t: float) -> str:
    m, s = divmod(t, 60)
    return f"{int(m):02d}m{s:05.2f}s".replace(".", "_")


_segment_locks: dict[str, threading.Lock] = {}
_segment_locks_guard = threading.Lock()


def _ensure_segment(p: dict, start: float, end: float) -> Path:
    """Niemy fragment [start, end] (cache na dysku)."""
    d = projects.dir(p["id"]) / "segments"
    path = d / f"seg_{round(start * 1000)}_{round(end * 1000)}.mp4"
    with _segment_locks_guard:
        lock = _segment_locks.setdefault(str(path), threading.Lock())
    with lock:
        if not path.exists():
            tmp = path.with_name(path.stem + ".part.mp4")
            media.cut_silent_segment(_source(p), tmp, start, end, p["info"])
            tmp.replace(path)
    return path


# ---------------------------------------------------------------------------
# Generowanie wariantów (w tle)
# ---------------------------------------------------------------------------
def _run_variant(pid: str, vid: str) -> None:
    p = projects.load(pid)
    v = next(x for x in p["variants"] if x["id"] == vid)
    projects.update_variant(pid, vid, status="running", started=time.time())
    t0 = time.time()
    try:
        wav_rel = f"variants/{vid}.wav"
        wav = projects.dir(pid) / wav_rel
        extra = {}
        if v["model"] == EL:
            extra = _run_elevenlabs(pid, v, wav)
        else:
            seg = _ensure_segment(p, v["start"], v["end"])
            result = hf_client.generate(
                v["model"], video_path=seg, prompt=v["prompt"], negative_prompt=v["negative_prompt"],
                seed=v["seed"], steps=v["steps"], cfg=v["cfg"], duration=v["end"] - v["start"],
                token=config.get_hf_token())
            media.extract_audio_wav(result, wav, v["end"] - v["start"])
        lufs = media.loudness_lufs(wav)
        projects.update_variant(pid, vid, status="done", wav=wav_rel, lufs=lufs,
                                elapsed=round(time.time() - t0, 1), error=None, **extra)
        log.info("Wariant %s gotowy (%.1f s)", vid, time.time() - t0)
    except Exception as exc:  # noqa: BLE001
        log.exception("Wariant %s nie powiódł się", vid)
        projects.update_variant(pid, vid, status="error", error=str(exc),
                                elapsed=round(time.time() - t0, 1))


def _el_duration(v: dict) -> float:
    """Długość generowanego dźwięku: podana ręcznie albo od znacznika do końca fragmentu (+ zapas)."""
    if v.get("sound_duration"):
        return elevenlabs_client.clamp_duration(v["sound_duration"])
    seg_len = v["end"] - v["start"]
    if v.get("marker") is not None:
        return elevenlabs_client.clamp_duration(v["end"] - v["marker"] + EL_PREROLL)
    return elevenlabs_client.clamp_duration(seg_len)


def _run_elevenlabs(pid: str, v: dict, wav: Path) -> dict:
    """ElevenLabs → mp3 → WAV o długości fragmentu, z atakiem dźwięku dokładnie na znaczniku."""
    raw = projects.dir(pid) / "variants" / f"{v['id']}_elevenlabs.mp3"
    elevenlabs_client.generate(v["prompt"], _el_duration(v), v["influence"], v.get("loop", False), raw)
    seg_len = v["end"] - v["start"]
    attack = None
    if v.get("marker") is not None:
        attack = media.find_attack(raw)
        offset = (v["marker"] - v["start"]) - (attack or 0.0)
    else:
        offset = 0.0
    media.place_audio(raw, wav, seg_len, offset)
    return {"attack_in_file": attack, "lufs_peak": media.max_momentary_lufs(wav)}


def _queue_batch(pid: str, params: dict) -> dict:
    batch_id = new_id("b")
    n = params["num_variants"]
    label = _model_label(params["model"])
    influences = [None] * n
    if params["model"] == EL:
        seeds = [None] * n
        base_inf = params.get("influence")
        influences = [base_inf] * n if base_inf is not None else \
            [elevenlabs_client.INFLUENCES[i % len(elevenlabs_client.INFLUENCES)] for i in range(n)]
    elif SPACES[params["model"]].supports_seed:
        base = params.get("seed")
        seeds = [base + i for i in range(n)] if base is not None else \
            [random.randint(0, 999_999) for _ in range(n)]
    else:
        seeds = [None] * n

    created = []

    def _add(d):
        batch_no = 1 + max((b["no"] for b in d["batches"]), default=0)
        batch = {"id": batch_id, "no": batch_no, "created": time.time(), **params}
        d["batches"].append(batch)
        for i, seed in enumerate(seeds):
            v = {
                "id": new_id("v"), "batch_id": batch_id, "batch_no": batch_no, "index": i + 1,
                "model": params["model"], "model_label": label,
                "start": params["start"], "end": params["end"],
                "prompt": params["prompt"], "negative_prompt": params["negative_prompt"],
                "seed": seed, "steps": params["steps"], "cfg": params["cfg"],
                "status": "queued", "error": None, "wav": None, "lufs": None,
                "created": time.time(),
            }
            if params["model"] == EL:
                v.update(influence=influences[i], marker=params.get("marker"),
                         sound_duration=params.get("sound_duration"), loop=params.get("loop", False))
            d["variants"].append(v)
            created.append(v)

    projects.update(pid, _add)
    for v in created:
        generation_pool.submit(_run_variant, pid, v["id"])
    return {"batch_id": batch_id, "variants": [v["id"] for v in created]}


# ---------------------------------------------------------------------------
# API: status i ustawienia
# ---------------------------------------------------------------------------
@app.get("/api/status")
def status():
    try:
        import gradio_client  # noqa: F401
        gc_version = getattr(gradio_client, "__version__", "?")
    except ImportError:
        gc_version = None
    return {
        "ffmpeg": media.check_ffmpeg(),
        "gradio_client": gc_version,
        "hf_token_set": bool(config.get_hf_token()),
        "hf_token_masked": config.mask_token(config.get_hf_token()),
        "preview_padding": config.PREVIEW_PADDING_SEC,
        "min_segment": MIN_SEGMENT,
        "models": [{
            "key": s.key, "kind": "hf", "label": s.label, "space_id": s.space_id, "api_name": s.api_name,
            "supports_seed": s.supports_seed, "supports_negative_prompt": s.supports_negative_prompt,
            "default_steps": s.default_steps, "default_cfg": s.default_cfg,
            "default_negative_prompt": s.default_negative_prompt,
            "recommended_max_duration": s.recommended_max_duration, "notes": s.notes,
            "available": True,
        } for s in SPACES.values()] + [{
            "key": EL, "kind": "elevenlabs", "label": elevenlabs_client.LABEL,
            "space_id": "api.elevenlabs.io", "api_name": "/v1/sound-generation",
            "supports_seed": False, "supports_negative_prompt": False,
            "default_steps": None, "default_cfg": None, "default_negative_prompt": "",
            "recommended_max_duration": elevenlabs_client.MAX_DURATION,
            "notes": ("Nie widzi obrazu — dźwięk powstaje z opisu (wymagany). Ustaw znacznik na klatce "
                      "kontaktu, a atak dźwięku wyląduje dokładnie w tym miejscu."),
            "available": elevenlabs_client.available(),
        }],
        "elevenlabs_key_set": elevenlabs_client.available(),
        "gemini": {"available": gemini_client.available(), "model": config.GEMINI_MODEL,
                   "fallback": config.GEMINI_FALLBACK_MODELS},
    }


@app.post("/api/settings/token")
def set_token(req: TokenRequest):
    config.set_hf_token(req.token, persist=req.persist)
    hf_client.reset_clients()
    return {"hf_token_set": bool(config.get_hf_token()),
            "hf_token_masked": config.mask_token(config.get_hf_token()),
            "persisted": req.persist}


@app.get("/api/spaces/{model_key}/api")
def space_api(model_key: str):
    if model_key not in SPACES:
        raise HTTPException(404, "Nieznany model.")
    try:
        return {"text": hf_client.view_api_text(model_key, config.get_hf_token())}
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"Nie udało się pobrać API: {exc}") from exc


# ---------------------------------------------------------------------------
# API: projekty
# ---------------------------------------------------------------------------
@app.get("/api/projects")
def list_projects():
    return projects.list()


@app.post("/api/projects")
def upload(file: UploadFile = File(...)):
    ext = Path(file.filename or "").suffix.lower()
    if ext not in ALLOWED_EXT:
        raise HTTPException(400, f"Nieobsługiwany format {ext or '(brak)'}. "
                                 f"Dozwolone: {', '.join(sorted(ALLOWED_EXT))}")
    pid = new_id("p")
    d = projects.dir(pid)
    d.mkdir(parents=True, exist_ok=True)
    src = d / f"source{ext}"
    try:
        with src.open("wb") as fh:
            shutil.copyfileobj(file.file, fh, length=4 * 1024 * 1024)
        info = media.probe(src)
        media.make_browser_preview(src, d / "preview.mp4", info)
    except Exception as exc:  # noqa: BLE001
        shutil.rmtree(d, ignore_errors=True)
        raise HTTPException(400, f"Nie udało się przetworzyć pliku: {exc}") from exc

    data = {
        "id": pid, "name": file.filename, "created": time.time(),
        "source": src.name, "preview": "preview.mp4", "info": info,
        "batches": [], "variants": [], "exports": [],
    }
    projects.create(data)
    return data


@app.get("/api/projects/{pid}")
def get_project(pid: str):
    return _load(pid)


@app.delete("/api/projects/{pid}")
def delete_project(pid: str):
    _load(pid)
    shutil.rmtree(projects.dir(pid), ignore_errors=True)
    return {"ok": True}


@app.get("/api/projects/{pid}/loudness")
def window_loudness(pid: str, start: float, end: float, context: float = 3.0):
    """Głośność oryginału wokół fragmentu (do dopasowania poziomu wariantu)."""
    p = _load(pid)
    if not p["info"]["has_audio"]:
        return {"lufs": None, "around": None}
    total = p["info"]["duration"]
    src = _source(p)
    inside = media.loudness_lufs(src, start, end - start)
    w0, w1 = max(0.0, start - context), min(total, end + context)
    around = media.loudness_lufs(src, w0, w1 - w0)
    return {"lufs": inside, "around": around}


# ---------------------------------------------------------------------------
# API: generowanie
# ---------------------------------------------------------------------------
@app.post("/api/projects/{pid}/generate")
def generate(pid: str, req: GenerateRequest):
    p = _load(pid)
    if req.model not in SPACES and req.model != EL:
        raise HTTPException(400, "Nieznany model.")
    total = p["info"]["duration"]
    start, end = max(0.0, req.start), min(total, req.end)
    if round(end - start, 3) < MIN_SEGMENT:  # np. 4.52-3.52 w float daje 0.9999999
        raise HTTPException(400, f"Fragment musi mieć co najmniej {MIN_SEGMENT:.0f} s.")
    if end - start > 60:
        raise HTTPException(400, "Fragment jest za długi (max 60 s; modele są uczone na ~8-10 s).")
    if req.model == EL:
        return _queue_batch(pid, _elevenlabs_params(req, start, end))
    if not config.get_hf_token():
        log.warning("Generowanie bez HF_TOKEN — użyty zostanie anonimowy limit GPU.")
    spec = SPACES[req.model]
    params = {
        "model": req.model, "start": round(start, 3), "end": round(end, 3),
        "prompt": req.prompt.strip(),
        "negative_prompt": (req.negative_prompt if req.negative_prompt is not None
                            else spec.default_negative_prompt).strip(),
        "num_variants": req.num_variants, "seed": req.seed,
        "steps": req.steps or spec.default_steps,
        "cfg": req.cfg if req.cfg is not None else spec.default_cfg,
    }
    return _queue_batch(pid, params)


def _elevenlabs_params(req: GenerateRequest, start: float, end: float) -> dict:
    if not elevenlabs_client.available():
        raise HTTPException(400, "Brak ELEVENLABS_API_KEY w pliku .env — dopisz klucz i uruchom serwer ponownie.")
    prompt = req.prompt.strip()
    if not prompt:
        raise HTTPException(400, "ElevenLabs nie widzi obrazu — wpisz opis dźwięku (albo użyj podpowiedzi Gemini).")
    if end - start > elevenlabs_client.MAX_DURATION:
        raise HTTPException(400, f"Dla ElevenLabs fragment może mieć najwyżej {elevenlabs_client.MAX_DURATION:.0f} s.")
    marker = req.marker
    if marker is not None and not (start - 1e-3 <= marker <= end + 1e-3):
        raise HTTPException(400, "Znacznik akcentu musi leżeć wewnątrz zaznaczonego fragmentu.")
    return {
        "model": EL, "start": round(start, 3), "end": round(end, 3), "prompt": prompt,
        "negative_prompt": "", "num_variants": req.num_variants, "seed": None, "steps": None, "cfg": None,
        "marker": None if marker is None else round(min(max(marker, start), end), 3),
        "influence": req.influence, "sound_duration": req.sound_duration, "loop": req.loop,
    }


@app.post("/api/projects/{pid}/batches/{bid}/regenerate")
def regenerate(pid: str, bid: str):
    """Nowa pula propozycji z tymi samymi ustawieniami i fragmentem, nowe ziarna."""
    p = _load(pid)
    batch = next((b for b in p["batches"] if b["id"] == bid), None)
    if batch is None:
        raise HTTPException(404, "Nie ma takiej serii.")
    params = {k: batch[k] for k in ("model", "start", "end", "prompt", "negative_prompt",
                                    "num_variants", "steps", "cfg")}
    params["seed"] = None
    if batch["model"] == EL:
        params.update({k: batch.get(k) for k in ("marker", "influence", "sound_duration")})
        params["loop"] = batch.get("loop", False)
    return _queue_batch(pid, params)


# ---------------------------------------------------------------------------
# API: podpowiedź opisu dźwięku (Gemini ogląda niemy fragment)
# ---------------------------------------------------------------------------
@app.post("/api/projects/{pid}/suggest")
def suggest(pid: str, req: SuggestRequest):
    p = _load(pid)
    if not gemini_client.available():
        raise HTTPException(400, "Brak GEMINI_API_KEY w pliku .env — dopisz klucz i uruchom serwer ponownie.")
    total = p["info"]["duration"]
    start, end = max(0.0, req.start), min(total, req.end)
    if round(end - start, 3) < MIN_SEGMENT:  # np. 4.52-3.52 w float daje 0.9999999
        raise HTTPException(400, f"Fragment musi mieć co najmniej {MIN_SEGMENT:.0f} s.")
    if end - start > 60:
        raise HTTPException(400, "Fragment jest za długi na podpowiedź (max 60 s).")
    seg = _ensure_segment(p, round(start, 3), round(end, 3))
    try:
        res = gemini_client.suggest(seg, end - start, req.n)
    except gemini_client.GeminiError as exc:
        raise HTTPException(502, str(exc)) from exc
    entry = {"created": time.time(), "start": round(start, 3), "end": round(end, 3), **res}
    projects.update(pid, lambda d: d.setdefault("suggestions", []).append(entry))
    return entry


@app.post("/api/projects/{pid}/variants/{vid}/retry")
def retry_variant(pid: str, vid: str):
    p = _load(pid)
    v = _variant(p, vid)
    if v["status"] in ("queued", "running"):
        raise HTTPException(409, "Wariant jest w trakcie generowania.")
    projects.update_variant(pid, vid, status="queued", error=None)
    generation_pool.submit(_run_variant, pid, vid)
    return {"ok": True}


@app.delete("/api/projects/{pid}/variants/{vid}")
def delete_variant(pid: str, vid: str):
    p = _load(pid)
    v = _variant(p, vid)
    if v["status"] in ("queued", "running"):
        raise HTTPException(409, "Nie można usunąć wariantu w trakcie generowania.")

    def _rm(d):
        d["variants"] = [x for x in d["variants"] if x["id"] != vid]
    projects.update(pid, _rm)
    if v.get("wav"):
        (projects.dir(pid) / v["wav"]).unlink(missing_ok=True)
    (projects.dir(pid) / "variants" / f"{vid}_elevenlabs.mp3").unlink(missing_ok=True)
    return {"ok": True}


@app.get("/api/projects/{pid}/variants/{vid}/wav")
def download_wav(pid: str, vid: str):
    p = _load(pid)
    v = _variant(p, vid)
    if v["status"] != "done" or not v.get("wav"):
        raise HTTPException(409, "Wariant nie jest gotowy.")
    seed = f"_seed{v['seed']}" if v.get("seed") is not None else ""
    name = (f"{_safe_stem(p['name'])}_{v['model']}_{_tc(v['start'])}-{_tc(v['end'])}"
            f"_s{v['batch_no']}w{v['index']}{seed}.wav")
    return FileResponse(projects.dir(pid) / v["wav"], media_type="audio/wav", filename=name)


# ---------------------------------------------------------------------------
# API: podgląd zsynchronizowany z obrazem
# ---------------------------------------------------------------------------
@app.post("/api/projects/{pid}/variants/{vid}/preview")
def preview_variant(pid: str, vid: str, req: PreviewRequest):
    p = _load(pid)
    v = _variant(p, vid)
    if v["status"] != "done":
        raise HTTPException(409, "Wariant nie jest gotowy.")
    key = hashlib.sha1(json.dumps(req.model_dump(), sort_keys=True).encode()).hexdigest()[:10]
    rel = f"previews/{vid}_{key}.mp4"
    out = projects.dir(pid) / rel
    w0 = max(0.0, v["start"] - config.PREVIEW_PADDING_SEC)
    w1 = min(p["info"]["duration"], v["end"] + config.PREVIEW_PADDING_SEC)
    if not out.exists():
        placement = media.Placement(projects.dir(pid) / v["wav"], v["start"], v["end"], req.gain_db)
        settings = media.MixSettings(req.mode, req.fade_ms, req.original_db_in_mix)
        try:
            w0, w1 = media.render_window_preview(_source(p), out, p["info"], v["start"], v["end"],
                                                 placement, settings, config.PREVIEW_PADDING_SEC)
        except media.FFmpegError as exc:
            raise HTTPException(500, str(exc)) from exc
    return {"url": f"/media/{pid}/{rel}", "window_start": w0, "window_end": w1,
            "segment_start": v["start"], "segment_end": v["end"]}


@app.post("/api/projects/{pid}/preview-original")
def preview_original(pid: str, req: OriginalPreviewRequest):
    p = _load(pid)
    rel = f"previews/orig_{round(req.start * 1000)}_{round(req.end * 1000)}.mp4"
    out = projects.dir(pid) / rel
    w0 = max(0.0, req.start - config.PREVIEW_PADDING_SEC)
    w1 = min(p["info"]["duration"], req.end + config.PREVIEW_PADDING_SEC)
    if not out.exists():
        try:
            w0, w1 = media.render_window_preview(_source(p), out, p["info"], req.start, req.end,
                                                 None, media.MixSettings(), config.PREVIEW_PADDING_SEC)
        except media.FFmpegError as exc:
            raise HTTPException(500, str(exc)) from exc
    return {"url": f"/media/{pid}/{rel}", "window_start": w0, "window_end": w1,
            "segment_start": req.start, "segment_end": req.end}


# ---------------------------------------------------------------------------
# API: eksport całego filmu
# ---------------------------------------------------------------------------
@app.post("/api/projects/{pid}/export")
def export(pid: str, req: ExportRequest):
    p = _load(pid)
    placements = []
    for item in req.items:
        v = _variant(p, item.variant_id)
        if v["status"] != "done":
            raise HTTPException(409, f"Wariant {item.variant_id} nie jest gotowy.")
        placements.append(media.Placement(projects.dir(pid) / v["wav"], v["start"], v["end"],
                                          item.gain_db))
    try:
        media.check_overlaps(placements)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    settings = media.MixSettings(req.mode, req.fade_ms, req.original_db_in_mix)

    job = jobs.create("export", project_id=pid)

    def _do():
        stamp = time.strftime("%Y%m%d_%H%M%S")
        stem = projects.dir(pid) / "exports" / f"{_safe_stem(p['name'])}_foley_{stamp}"
        out = media.export_full(_source(p), stem, placements, settings, p["info"])
        entry = {"file": out.name, "created": time.time(),
                 "items": [i.model_dump() for i in req.items], "mix": req.model_dump(exclude={"items"})}
        projects.update(pid, lambda d: d["exports"].append(entry))
        return {"file": out.name, "url": f"/api/projects/{pid}/exports/{out.name}"}

    jobs.run(export_pool, job, _do)
    return {"job_id": job["id"]}


@app.get("/api/jobs/{jid}")
def get_job(jid: str):
    job = jobs.get(jid)
    if job is None:
        raise HTTPException(404, "Nie ma takiego zadania.")
    return job


@app.get("/api/projects/{pid}/exports/{name}")
def download_export(pid: str, name: str):
    _load(pid)
    if "/" in name or "\\" in name or name.startswith("."):
        raise HTTPException(400, "Zła nazwa pliku.")
    path = projects.dir(pid) / "exports" / name
    if not path.exists():
        raise HTTPException(404, "Nie ma takiego pliku.")
    return FileResponse(path, filename=name)


# ---------------------------------------------------------------------------
# Pliki statyczne
# ---------------------------------------------------------------------------
app.mount("/media", StaticFiles(directory=str(config.PROJECTS_DIR)), name="media")
app.mount("/", StaticFiles(directory=str(config.STATIC_DIR), html=True), name="static")
