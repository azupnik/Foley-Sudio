"""Diagnostyka Space'a Hugging Face.

Użycie:
    python diagnose_space.py mmaudio              # test na wygenerowanym klipie 3 s
    python diagnose_space.py hunyuan
    python diagnose_space.py mmaudio sciezka.mp4  # test na własnym pliku (np. z data/projects/.../segments)

Pokazuje: wersję gradio_client, aktualne parametry endpointu (z typami) i wynik wywołania
w obu formatach przekazywania wideo ("dict" i "file"). Wynik wklej do spaces_config.py
(pole video_format / args), jeśli trzeba.
"""
from __future__ import annotations

import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

from app import config, hf_client
from app.spaces_config import SPACES


def make_test_clip() -> Path:
    out = Path(tempfile.gettempdir()) / "foley_diag_clip.mp4"
    subprocess.run([config.FFMPEG, "-y", "-v", "error", "-f", "lavfi", "-i",
                    "testsrc2=s=640x360:r=25:d=3", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-movflags", "+faststart", str(out)], check=True)
    return out


def main() -> None:
    if len(sys.argv) < 2 or sys.argv[1] not in SPACES:
        print(f"Użycie: python diagnose_space.py [{'|'.join(SPACES)}] [plik.mp4]")
        sys.exit(1)
    spec = SPACES[sys.argv[1]]
    video = Path(sys.argv[2]) if len(sys.argv) > 2 else make_test_clip()
    token = config.get_hf_token()

    import gradio_client
    from gradio_client import handle_file
    print(f"gradio_client: {getattr(gradio_client, '__version__', '?')}")
    print(f"Space:         {spec.space_id}   endpoint: {spec.api_name}")
    print(f"HF_TOKEN:      {'ustawiony ' + config.mask_token(token) if token else 'BRAK'}")
    print(f"Plik:          {video}\n")

    client = hf_client.get_client(spec, token)
    try:
        params = hf_client._endpoint_params(spec, client, token)
    except hf_client.SpaceError as exc:
        print("BŁĄD:", exc)
        sys.exit(2)
    print(f"Parametry endpointu ({len(params)}), w konfiguracji ARGS ({len(spec.args)}): {spec.args}")
    print(hf_client.describe_params(params))
    vparam = hf_client._video_param(spec, params)
    print(f"\nWykryty format wideo: {hf_client.guess_video_format(vparam)}\n")

    dur = 3.0
    values = {"video": video, "prompt": "", "negative_prompt": spec.default_negative_prompt,
              "seed": 1, "steps": spec.default_steps, "cfg": spec.default_cfg,
              "duration": dur, "num_samples": 1}
    for fmt in hf_client.VIDEO_FORMATS:
        print(f"── Próba z formatem wideo „{fmt}” ──")
        args, kwargs = hf_client._build_call(spec, params, values, handle_file, fmt)
        shown = [a if not isinstance(a, dict) else {k: ("<plik>" if k == "video" else v)
                                                       for k, v in a.items()} for a in args]
        print("argumenty:", shown or kwargs)
        t0 = time.time()
        try:
            result = client.predict(*args, api_name=spec.api_name, **kwargs)
            print(f"OK po {time.time() - t0:.1f} s. Wynik: {result!r}\n")
            print(f"➜ Ustaw w app/spaces_config.py: video_format=\"{fmt}\" (albo zostaw \"auto\").")
            return
        except Exception as exc:  # noqa: BLE001
            print(f"BŁĄD po {time.time() - t0:.1f} s: {exc.__class__.__name__}: {exc}")
            traceback.print_exc(limit=2)
            print()
    print("Oba formaty zawiodły. Otwórz Space w przeglądarce i sprawdź, czy działa z tym samym plikiem:")
    print(f"  https://huggingface.co/spaces/{spec.space_id}")
    print("Jeśli w przeglądarce też jest błąd, problem jest po stronie Space'a (można go zduplikować na swoje konto).")


if __name__ == "__main__":
    main()
