"""
╔══════════════════════════════════════════════════════════════════════════════╗
║  KONFIGURACJA HUGGING FACE SPACES  —  TU AKTUALIZUJESZ ENDPOINTY I PARAMETRY  ║
╚══════════════════════════════════════════════════════════════════════════════╝

Każdy model to jeden wpis `SpaceSpec`. Jeśli twórcy Space'a zmienią API:

  1. W aplikacji: Ustawienia → „Pokaż API” przy danym modelu (albo w Pythonie:
        from gradio_client import Client
        Client("hkchengrex/MMAudio").view_api()
     ) — zobaczysz aktualną nazwę endpointu i listę parametrów w kolejności.
  2. Popraw poniżej:
        • SPACE_ID   – identyfikator Space'a ("właściciel/nazwa"),
        • API_NAME   – nazwa endpointu (zaczyna się od "/"),
        • ARGS       – lista argumentów W TEJ SAMEJ KOLEJNOŚCI co w view_api().

Dostępne klucze wartości w ARGS (aplikacja podstawia je automatycznie):
    "video"            – wycięty niemy fragment (mp4); dla komponentu Video wysyłany
                         jako {"video": handle_file(...), "subtitles": None}
    "prompt"           – Twój opis dźwięku (może być pusty)
    "negative_prompt"  – czego unikać (np. "music, speech")
    "seed"             – ziarno losowania (różne dla każdego wariantu)
    "steps"            – liczba kroków
    "cfg"              – guidance / CFG strength
    "duration"         – długość fragmentu w sekundach
    "num_samples"      – ile próbek na jedno wywołanie (aplikacja wysyła 1)
    Format pliku wideo ustawia pole video_format ("auto" / "dict" / "file").
    ("const", wartość) – stała wartość wpisana na sztywno

Zabezpieczenie: przed wywołaniem aplikacja pobiera view_api() Space'a. Jeśli liczba
parametrów nie zgadza się z ARGS, próbuje dopasować je po nazwach (seed, step, guidance…),
a gdy to się nie uda — pokazuje w UI czytelny błąd z aktualną listą parametrów.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class SpaceSpec:
    key: str
    label: str
    space_id: str
    api_name: str
    args: list[Any]
    supports_seed: bool
    supports_negative_prompt: bool
    default_steps: int
    default_cfg: float
    default_negative_prompt: str = ""
    recommended_max_duration: float = 10.0
    notes: str = ""
    # Jak wysyłać plik wideo: "auto" (wykryj z view_api, przy ogólnym błędzie spróbuj drugiego),
    # "dict" = {"video": plik, "subtitles": None} (gr.Video, Gradio 4/5), "file" = sam plik.
    video_format: str = "auto"
    extra: dict = field(default_factory=dict)


# ─────────────────────────────────────────────────────────────────────────────
# MMAudio  —  https://huggingface.co/spaces/hkchengrex/MMAudio
# ─────────────────────────────────────────────────────────────────────────────
MMAUDIO = SpaceSpec(
    key="mmaudio",
    label="MMAudio (large_44k_v2)",
    # ▼▼▼ SPACE / ENDPOINT ▼▼▼
    space_id="hkchengrex/MMAudio",
    api_name="/video_to_audio",
    # ▼▼▼ KOLEJNOŚĆ ARGUMENTÓW ENDPOINTU /video_to_audio ▼▼▼
    args=[
        "video",            # Video
        "prompt",           # Prompt
        "negative_prompt",  # Negative prompt (domyślnie w Space: "music")
        "seed",             # Seed (-1 = losowy)
        "steps",            # Num steps (domyślnie 25)
        "cfg",              # Guidance Strength (domyślnie 4.5)
        "duration",         # Duration (sec) (domyślnie 8 — ZAWSZE ustawiamy na długość fragmentu)
    ],
    # ▲▲▲ ─────────────────────────────────────────── ▲▲▲
    supports_seed=True,
    supports_negative_prompt=True,
    default_steps=25,
    default_cfg=4.5,
    default_negative_prompt="music",
    recommended_max_duration=8.0,
    notes="Uczony na klipach 8 s. Dłuższe fragmenty działają, ale jakość spada.",
)

# ─────────────────────────────────────────────────────────────────────────────
# HunyuanVideo-Foley  —  https://huggingface.co/spaces/tencent/HunyuanVideo-Foley
# ─────────────────────────────────────────────────────────────────────────────
HUNYUAN = SpaceSpec(
    key="hunyuan",
    label="HunyuanVideo-Foley XXL",
    # ▼▼▼ SPACE / ENDPOINT ▼▼▼
    space_id="tencent/HunyuanVideo-Foley",
    api_name="/process_inference",
    # ▼▼▼ KOLEJNOŚĆ ARGUMENTÓW ENDPOINTU /process_inference ▼▼▼
    # (Space nie ma parametru seed — każde wywołanie losuje inaczej, więc warianty i tak się różnią.
    #  Jeśli view_api() pokaże dodatkowy "negative prompt", dopisz "negative_prompt" we właściwym miejscu.)
    args=[
        "video",            # Video
        "prompt",           # Text prompt
        "cfg",              # Guidance scale (domyślnie 4.5)
        "steps",            # Inference steps (domyślnie 50)
        "num_samples",      # Sample nums (1)
    ],
    # ▲▲▲ ─────────────────────────────────────────── ▲▲▲
    supports_seed=False,
    supports_negative_prompt=False,
    default_steps=50,
    default_cfg=4.5,
    recommended_max_duration=10.0,
    notes="Brak parametru seed w Space — różnorodność wariantów wynika z losowości modelu.",
)


SPACES: dict[str, SpaceSpec] = {s.key: s for s in (MMAUDIO, HUNYUAN)}


# Słowa kluczowe do automatycznego dopasowania parametrów po nazwie/etykiecie,
# używane tylko wtedy, gdy ARGS nie zgadza się z view_api(). Kolejność ma znaczenie
# ("negative" sprawdzamy przed "prompt").
AUTO_MATCH_KEYWORDS: list[tuple[str, tuple[str, ...]]] = [
    ("video", ("video",)),
    ("negative_prompt", ("negative", "neg_")),
    ("prompt", ("prompt", "text")),
    ("seed", ("seed",)),
    ("steps", ("step",)),
    ("cfg", ("guidance", "cfg")),
    ("duration", ("duration", "length")),
    ("num_samples", ("sample",)),
]
