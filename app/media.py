"""Operacje FFmpeg / FFprobe: analiza pliku, podgląd, wycinanie fragmentu, miks i eksport.

Zasada eksportu: strumień wideo jest KOPIOWANY (-c:v copy), więc obraz zostaje bit w bit
taki sam. Ścieżka audio poza zaznaczonymi fragmentami ma głośność ×1.0 (oryginał), a w
fragmentach jest zastępowana (lub miksowana) dźwiękiem z AI, z krótkim przenikaniem na brzegach.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from . import config


class FFmpegError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# Narzędzia
# ---------------------------------------------------------------------------
def _run(cmd: list[str], timeout: float | None = None) -> subprocess.CompletedProcess:
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                          encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        tail = "\n".join(proc.stderr.strip().splitlines()[-15:])
        raise FFmpegError(f"Polecenie {Path(cmd[0]).name} zakończyło się błędem:\n{tail}")
    return proc


def check_ffmpeg() -> dict:
    """Zwraca wersje ffmpeg/ffprobe albo informację o braku."""
    out = {"ffmpeg": None, "ffprobe": None}
    for key, binary in (("ffmpeg", config.FFMPEG), ("ffprobe", config.FFPROBE)):
        if shutil.which(binary) is None and not Path(binary).exists():
            continue
        try:
            proc = subprocess.run([binary, "-version"], capture_output=True, text=True, timeout=10)
            out[key] = proc.stdout.splitlines()[0] if proc.stdout else "?"
        except Exception:  # noqa: BLE001
            pass
    return out


@lru_cache(maxsize=1)
def _has_filter(name: str) -> bool:
    try:
        proc = subprocess.run([config.FFMPEG, "-hide_banner", "-filters"],
                              capture_output=True, text=True, timeout=10)
        return re.search(rf"\s{re.escape(name)}\s", proc.stdout) is not None
    except Exception:  # noqa: BLE001
        return False


def _fmt(x: float) -> str:
    return f"{x:.6f}"


def _parse_rate(rate: str | None) -> float | None:
    if not rate or rate in ("0/0", "0"):
        return None
    try:
        if "/" in rate:
            num, den = rate.split("/")
            return float(num) / float(den) if float(den) else None
        return float(rate)
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# Analiza pliku
# ---------------------------------------------------------------------------
def probe(path: Path) -> dict:
    proc = _run([config.FFPROBE, "-v", "error", "-print_format", "json",
                 "-show_format", "-show_streams", str(path)], timeout=60)
    data = json.loads(proc.stdout or "{}")
    streams = data.get("streams", [])
    fmt = data.get("format", {})
    v = next((s for s in streams if s.get("codec_type") == "video"
              and not s.get("disposition", {}).get("attached_pic")), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if v is None:
        raise FFmpegError("Plik nie zawiera ścieżki wideo.")

    duration = None
    for candidate in (fmt.get("duration"), v.get("duration")):
        try:
            duration = float(candidate)
            break
        except (TypeError, ValueError):
            continue
    if not duration:
        raise FFmpegError("Nie udało się ustalić długości filmu.")

    fps = _parse_rate(v.get("avg_frame_rate")) or _parse_rate(v.get("r_frame_rate")) or 25.0
    transfer = v.get("color_transfer") or ""
    return {
        "duration": duration,
        "format": fmt.get("format_name"),
        "size_bytes": int(fmt.get("size", 0) or 0),
        "video": {
            "codec": v.get("codec_name"),
            "width": v.get("width"),
            "height": v.get("height"),
            "fps": round(fps, 3),
            "pix_fmt": v.get("pix_fmt"),
            "color_transfer": transfer,
            "hdr": transfer in ("arib-std-b67", "smpte2084"),
        },
        "audio": None if a is None else {
            "codec": a.get("codec_name"),
            "sample_rate": int(a.get("sample_rate", 0) or 0),
            "channels": a.get("channels"),
        },
        "has_audio": a is not None,
    }


# ---------------------------------------------------------------------------
# Filtry wideo (skalowanie + ewentualny tonemapping HDR -> SDR)
# ---------------------------------------------------------------------------
def _video_filters(info: dict, max_height: int, fps: int | None = None) -> str:
    parts: list[str] = []
    vinfo = info["video"]
    if vinfo.get("hdr") and _has_filter("zscale") and _has_filter("tonemap"):
        tin = vinfo["color_transfer"]
        parts.append(
            f"zscale=tin={tin}:min=bt2020nc:pin=bt2020:t=linear:npl=100,format=gbrpf32le,"
            "zscale=p=bt709,tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv"
        )
    parts.append(f"scale=-2:'trunc(min({max_height},ih)/2)*2'")
    if fps:
        parts.append(f"fps={fps}")
    parts.append("format=yuv420p")
    return ",".join(parts)


# ---------------------------------------------------------------------------
# Podgląd całego filmu dla przeglądarki
# ---------------------------------------------------------------------------
def make_browser_preview(src: Path, dst: Path, info: dict) -> None:
    """Przeglądarki nie odtwarzają HEVC/HDR/MOV z APAC itp. Jeśli plik jest już
    H.264 + AAC, tylko przepakowujemy (szybko); w innym wypadku robimy lekką kopię 720p."""
    v, a = info["video"], info["audio"]
    can_copy = (v["codec"] == "h264" and v.get("pix_fmt") in ("yuv420p", "yuvj420p")
                and not v.get("hdr") and (a is None or a["codec"] in ("aac", "mp3")))
    if can_copy:
        try:
            _run([config.FFMPEG, "-y", "-v", "error", "-i", str(src), "-map", "0:v:0", "-map", "0:a:0?",
                  "-c", "copy", "-movflags", "+faststart", str(dst)])
            return
        except FFmpegError:
            pass  # spróbujemy transkodować
    _run([config.FFMPEG, "-y", "-v", "error", "-i", str(src), "-map", "0:v:0", "-map", "0:a:0?",
          "-vf", _video_filters(info, config.PREVIEW_MAX_HEIGHT),
          "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
          "-c:a", "aac", "-b:a", "160k", "-ac", "2",
          "-movflags", "+faststart", str(dst)])


# ---------------------------------------------------------------------------
# Wycięcie fragmentu bez dźwięku (to idzie do modelu)
# ---------------------------------------------------------------------------
def cut_silent_segment(src: Path, dst: Path, start: float, end: float, info: dict) -> None:
    dur = end - start
    _run([config.FFMPEG, "-y", "-v", "error", "-ss", _fmt(start), "-i", str(src), "-t", _fmt(dur),
          "-map", "0:v:0", "-an",
          "-vf", _video_filters(info, config.SEGMENT_MAX_HEIGHT, config.SEGMENT_FPS),
          "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
          "-movflags", "+faststart", str(dst)])


def extract_audio_wav(src_media: Path, dst_wav: Path, max_duration: float) -> None:
    """Wyciąga dźwięk z wyniku modelu (mp4 lub plik audio) do WAV 48 kHz stereo."""
    _run([config.FFMPEG, "-y", "-v", "error", "-i", str(src_media), "-vn", "-map", "0:a:0",
          "-t", _fmt(max_duration), "-ac", "2", "-ar", str(config.MIX_SAMPLE_RATE),
          "-c:a", "pcm_s16le", str(dst_wav)])


def find_attack(path: Path, threshold_db: float = -12.0, sr: int = 16000,
                window: float = 0.005, hop: float = 0.001) -> float | None:
    """Czas ataku dźwięku w pliku [s]: pierwsze przekroczenie progu (szczyt obwiedni RMS 5 ms - 12 dB),
    tak jak w wersji FINAL ze sprintu 6. Pliki z ElevenLabs mają często kilkadziesiąt ms ciszy
    albo narastania przed uderzeniem, więc do znacznika dosuwamy atak, a nie początek pliku."""
    from array import array

    proc = subprocess.run([config.FFMPEG, "-v", "error", "-i", str(path), "-vn", "-ac", "1",
                           "-ar", str(sr), "-f", "f32le", "-"], capture_output=True, timeout=120)
    if proc.returncode != 0 or not proc.stdout:
        return None
    x = array("f")
    x.frombytes(proc.stdout[: len(proc.stdout) // 4 * 4])
    n, h = max(1, int(window * sr)), max(1, int(hop * sr))
    if len(x) < n:
        return None
    csum = [0.0]
    acc = 0.0
    for v in x:
        acc += v * v
        csum.append(acc)
    env = [(csum[i + n] - csum[i]) / n for i in range(0, len(x) - n + 1, h)]   # moc (RMS^2)
    peak = max(env)
    if peak <= 1e-10:   # cisza
        return None
    thr = peak * 10 ** (threshold_db / 10.0)   # próg w dziedzinie mocy
    k = next(i for i, e in enumerate(env) if e >= thr)
    return round(k * h / sr, 4)


def place_audio(src_media: Path, dst_wav: Path, seg_len: float, offset: float) -> None:
    """Dźwięk w oknie fragmentu: t=0 pliku źródłowego ląduje `offset` s od początku fragmentu
    (offset < 0 = obcięty początek pliku). Wynik: WAV 48 kHz stereo o długości dokładnie seg_len."""
    sr = config.MIX_SAMPLE_RATE
    chain = [f"aresample={sr}", "aformat=sample_fmts=fltp:channel_layouts=stereo"]
    if offset >= 0:
        chain.append(f"adelay=delays={round(offset * sr)}S:all=1")
    else:
        chain += [f"atrim=start={_fmt(-offset)}", "asetpts=PTS-STARTPTS", "afade=t=in:st=0:d=0.004"]
    chain += [f"apad=whole_dur={_fmt(seg_len)}", f"atrim=0:{_fmt(seg_len)}"]
    _run([config.FFMPEG, "-y", "-v", "error", "-i", str(src_media), "-vn", "-map", "0:a:0",
          "-af", ",".join(chain), "-c:a", "pcm_s16le", str(dst_wav)])


def max_momentary_lufs(path: Path, start: float | None = None,
                       duration: float | None = None) -> float | None:
    """Najwyższa głośność chwilowa (EBU R128 momentary, okno 400 ms) — „jak głośne jest uderzenie”.
    Zintegrowana głośność krótkiego akcentu w cichym fragmencie nic nie mówi o tym, jak głośno go słychać."""
    cmd = [config.FFMPEG, "-hide_banner", "-nostats"]
    if start is not None:
        cmd += ["-ss", _fmt(max(0.0, start))]
    cmd += ["-i", str(path)]
    if duration is not None:
        cmd += ["-t", _fmt(duration)]
    cmd += ["-map", "0:a:0", "-af", "ebur128=framelog=info", "-f", "null", "-"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120,
                              encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        return None
    vals = [float(m) for m in re.findall(r"\sM:\s*(-?\d+(?:\.\d+)?)", proc.stderr)]
    vals = [v for v in vals if v > -69.5]
    return round(max(vals), 1) if vals else None


def loudness_lufs(path: Path, start: float | None = None, duration: float | None = None,
                  stream: str = "0:a:0") -> float | None:
    """Zintegrowana głośność (EBU R128). None, jeśli brak dźwięku."""
    cmd = [config.FFMPEG, "-hide_banner", "-nostats"]
    if start is not None:
        cmd += ["-ss", _fmt(max(0.0, start))]
    cmd += ["-i", str(path)]
    if duration is not None:
        cmd += ["-t", _fmt(duration)]
    cmd += ["-map", stream, "-af", "ebur128=framelog=quiet", "-f", "null", "-"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120,
                              encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        return None
    matches = re.findall(r"I:\s+(-?[\d.]+|-inf)\s+LUFS", proc.stderr)
    if not matches or matches[-1] == "-inf":
        return None
    val = float(matches[-1])
    return None if val <= -69.5 else round(val, 1)


# ---------------------------------------------------------------------------
# Miks
# ---------------------------------------------------------------------------
@dataclass
class Placement:
    """Jeden wklejany dźwięk: plik WAV + przedział czasu w filmie."""
    wav: Path
    start: float           # sekundy (w osi czasu filmu)
    end: float
    gain_db: float = 0.0   # wzmocnienie dźwięku z AI


@dataclass
class MixSettings:
    mode: str = "replace"        # "replace" = wycisz oryginał w fragmencie, "mix" = dodaj na wierzch
    fade_ms: float = 40.0        # przenikanie na brzegach fragmentu
    original_db_in_mix: float = -6.0  # poziom oryginału w fragmencie w trybie "mix"


def check_overlaps(placements: list[Placement]) -> None:
    """Fragmenty mogą na siebie nachodzić (warstwy: np. tło na cały fragment + osobne uderzenia
    z ElevenLabs). Miks to sumuje, a oryginał jest wyciszany w sumie wszystkich fragmentów.
    Zostawione tylko sprawdzenie, czy każdy fragment ma sensowną długość."""
    for p in placements:
        if p.end - p.start <= 0:
            raise ValueError(f"Pusty fragment ({p.start:.2f}-{p.end:.2f} s).")


def _build_mix_filter(placements: list[Placement], settings: MixSettings, total: float,
                      offset: float, orig_label: str, first_new_input: int,
                      orig_channels: int = 2) -> str:
    """Buduje filter_complex. `offset` = czas filmu odpowiadający t=0 na wejściu
    (przy podglądzie okna wycinamy -ss, więc czasy przesuwamy)."""
    sr = config.MIX_SAMPLE_RATE
    norm = f"aresample={sr},aformat=sample_fmts=fltp:channel_layouts=stereo"

    # Obwiednia oryginału: 1 poza fragmentami, g wewnątrz, liniowe przejście o długości F.
    if settings.mode == "replace":
        g = 0.0
    else:
        g = 10 ** (settings.original_db_in_mix / 20.0)

    factors = []
    for p in placements:
        s, e = p.start - offset, p.end - offset
        f = max(0.001, min(settings.fade_ms / 1000.0, (e - s) / 2))
        env = f"clip(max(({_fmt(s + f)}-t)/{_fmt(f)},(t-{_fmt(e - f)})/{_fmt(f)}),0,1)"
        factors.append(f"({_fmt(g)}+(1-{_fmt(g)})*{env})")
    vol_expr = "*".join(factors) if factors else "1"

    # Mono oryginał kopiujemy do obu kanałów bez zmiany poziomu (domyślny upmix ściszałby o 3 dB).
    orig_norm = norm
    if orig_channels == 1:
        orig_norm = f"aresample={sr},pan=stereo|c0=c0|c1=c0,aformat=sample_fmts=fltp:channel_layouts=stereo"
    chains = [
        f"[{orig_label}]{orig_norm},asetpts=PTS-STARTPTS,apad=whole_dur={_fmt(total)},"
        f"asetnsamples=n=64:p=0,volume='{vol_expr}':eval=frame[orig]"
    ]
    mix_inputs = ["[orig]"]
    for i, p in enumerate(placements):
        s = p.start - offset
        d = p.end - p.start
        f = max(0.001, min(settings.fade_ms / 1000.0, d / 2))
        delay_samples = max(0, round(s * sr))
        chains.append(
            f"[{first_new_input + i}:a]{norm},atrim=0:{_fmt(d)},asetpts=PTS-STARTPTS,"
            f"afade=t=in:st=0:d={_fmt(f)},afade=t=out:st={_fmt(max(0.0, d - f))}:d={_fmt(f)},"
            f"volume={p.gain_db:.2f}dB,adelay=delays={delay_samples}S:all=1[n{i}]"
        )
        mix_inputs.append(f"[n{i}]")
    chains.append(
        f"{''.join(mix_inputs)}amix=inputs={len(mix_inputs)}:duration=first:"
        f"dropout_transition=0:normalize=0,atrim=0:{_fmt(total)}[aout]"
    )
    return ";".join(chains)


def _orig_channels(info: dict) -> int:
    a = info.get("audio")
    return int(a.get("channels") or 2) if a else 2


def _export_container(src: Path) -> tuple[str, list[str]]:
    ext = src.suffix.lower()
    if ext in (".mp4", ".m4v", ".mov"):
        return ext, ["-movflags", "+faststart"]
    return ".mkv", []


def export_full(src: Path, dst_stem: Path, placements: list[Placement], settings: MixSettings,
                info: dict) -> Path:
    """Cały film: wideo skopiowane bez zmian, audio = oryginał + wklejone fragmenty."""
    check_overlaps(placements)
    total = info["duration"]
    ext, extra = _export_container(src)
    dst = dst_stem.with_suffix(ext)

    cmd = [config.FFMPEG, "-y", "-v", "error", "-i", str(src)]
    for p in placements:
        cmd += ["-i", str(p.wav)]
    if info["has_audio"]:
        orig_label = "0:a:0"
    else:
        cmd += ["-f", "lavfi", "-t", _fmt(total), "-i",
                f"anullsrc=r={config.MIX_SAMPLE_RATE}:cl=stereo"]
        orig_label = f"{1 + len(placements)}:a"

    fc = _build_mix_filter(placements, settings, total, 0.0, orig_label, first_new_input=1,
                           orig_channels=_orig_channels(info))
    cmd += ["-filter_complex", fc, "-map", "0:v:0", "-map", "[aout]", "-c:v", "copy"]
    if info["video"]["codec"] == "hevc" and ext in (".mp4", ".m4v", ".mov"):
        cmd += ["-tag:v", "hvc1"]  # żeby HEVC otwierał się w QuickTime / na Apple
    cmd += ["-c:a", "aac", "-b:a", config.EXPORT_AUDIO_BITRATE, "-ar", str(config.MIX_SAMPLE_RATE),
            "-map_metadata", "0", "-t", _fmt(total), *extra, str(dst)]
    _run(cmd)
    return dst


def render_window_preview(src: Path, dst: Path, info: dict, start: float, end: float,
                          placement: Placement | None, settings: MixSettings,
                          padding: float) -> tuple[float, float]:
    """Krótki klip [start-padding, end+padding] z podłożonym wariantem (albo z oryginałem,
    gdy placement=None). Zwraca (początek okna, koniec okna) w czasie filmu."""
    total = info["duration"]
    w0 = max(0.0, start - padding)
    w1 = min(total, end + padding)
    wd = w1 - w0

    cmd = [config.FFMPEG, "-y", "-v", "error", "-ss", _fmt(w0), "-i", str(src)]
    vf = _video_filters(info, config.PREVIEW_MAX_HEIGHT)
    if placement is None:
        if info["has_audio"]:
            cmd += ["-t", _fmt(wd), "-map", "0:v:0", "-map", "0:a:0", "-vf", vf]
        else:
            cmd += ["-t", _fmt(wd), "-map", "0:v:0", "-vf", vf]
    else:
        cmd += ["-i", str(placement.wav)]
        if info["has_audio"]:
            orig_label = "0:a:0"
        else:
            cmd += ["-f", "lavfi", "-t", _fmt(wd), "-i",
                    f"anullsrc=r={config.MIX_SAMPLE_RATE}:cl=stereo"]
            orig_label = "2:a"
        fc = _build_mix_filter([placement], settings, wd, w0, orig_label, first_new_input=1,
                               orig_channels=_orig_channels(info))
        fc = f"[0:v:0]{vf}[vout];" + fc
        cmd += ["-filter_complex", fc, "-map", "[vout]", "-map", "[aout]", "-t", _fmt(wd)]
    cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
            "-c:a", "aac", "-b:a", "192k", "-ac", "2", "-movflags", "+faststart", str(dst)]
    _run(cmd)
    return w0, w1
