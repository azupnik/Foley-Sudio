"""Proste przechowywanie projektów (JSON na dysku) i zadań w tle."""
from __future__ import annotations

import json
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

from . import config


def new_id(prefix: str = "") -> str:
    return prefix + uuid.uuid4().hex[:10]


# ---------------------------------------------------------------------------
# Projekty
# ---------------------------------------------------------------------------
class ProjectStore:
    def __init__(self, root: Path):
        self.root = root
        self._locks: dict[str, threading.RLock] = {}
        self._global = threading.Lock()

    def _lock(self, pid: str) -> threading.RLock:
        with self._global:
            return self._locks.setdefault(pid, threading.RLock())

    def dir(self, pid: str) -> Path:
        if not pid.isalnum():
            raise KeyError(pid)
        return self.root / pid

    def _file(self, pid: str) -> Path:
        return self.dir(pid) / "project.json"

    def create(self, data: dict) -> dict:
        pid = data["id"]
        d = self.dir(pid)
        for sub in ("segments", "variants", "previews", "exports"):
            (d / sub).mkdir(parents=True, exist_ok=True)
        self.save(data)
        return data

    def load(self, pid: str) -> dict:
        f = self._file(pid)
        if not f.exists():
            raise KeyError(pid)
        with self._lock(pid):
            return json.loads(f.read_text(encoding="utf-8"))

    def save(self, data: dict) -> None:
        pid = data["id"]
        with self._lock(pid):
            tmp = self._file(pid).with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self._file(pid))

    def update(self, pid: str, fn: Callable[[dict], Any]) -> dict:
        with self._lock(pid):
            data = self.load(pid)
            fn(data)
            self.save(data)
            return data

    def update_variant(self, pid: str, vid: str, **fields) -> dict:
        def _apply(d):
            for v in d["variants"]:
                if v["id"] == vid:
                    v.update(fields)
        return self.update(pid, _apply)

    def list(self) -> list[dict]:
        out = []
        for f in sorted(self.root.glob("*/project.json"), key=lambda p: p.stat().st_mtime, reverse=True):
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
                out.append({"id": d["id"], "name": d["name"], "created": d["created"],
                            "duration": d["info"]["duration"],
                            "variants": len(d.get("variants", []))})
            except Exception:  # noqa: BLE001
                continue
        return out

    def mark_interrupted(self) -> None:
        """Po restarcie serwera zadania 'queued/running' już się nie wykonają."""
        for f in self.root.glob("*/project.json"):
            pid = f.parent.name
            try:
                def _fix(d):
                    for v in d.get("variants", []):
                        if v.get("status") in ("queued", "running"):
                            v["status"] = "error"
                            v["error"] = "Przerwane (restart serwera). Użyj „Generuj ponownie”."
                self.update(pid, _fix)
            except Exception:  # noqa: BLE001
                continue


projects = ProjectStore(config.PROJECTS_DIR)


# ---------------------------------------------------------------------------
# Zadania w tle (generowanie i eksport)
# ---------------------------------------------------------------------------
generation_pool = ThreadPoolExecutor(max_workers=config.MAX_PARALLEL_GENERATIONS,
                                     thread_name_prefix="gen")
export_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="export")


class JobRegistry:
    def __init__(self):
        self._jobs: dict[str, dict] = {}
        self._lock = threading.Lock()

    def create(self, kind: str, **meta) -> dict:
        job = {"id": new_id("j"), "kind": kind, "status": "queued", "created": time.time(),
               "error": None, "result": None, **meta}
        with self._lock:
            self._jobs[job["id"]] = job
        return job

    def get(self, jid: str) -> dict | None:
        with self._lock:
            j = self._jobs.get(jid)
            return dict(j) if j else None

    def set(self, jid: str, **fields) -> None:
        with self._lock:
            if jid in self._jobs:
                self._jobs[jid].update(fields)

    def run(self, pool: ThreadPoolExecutor, job: dict, fn: Callable[[], Any]) -> None:
        def _wrapped():
            self.set(job["id"], status="running", started=time.time())
            try:
                res = fn()
                self.set(job["id"], status="done", result=res, finished=time.time())
            except Exception as exc:  # noqa: BLE001
                traceback.print_exc()
                self.set(job["id"], status="error", error=str(exc), finished=time.time())
        pool.submit(_wrapped)


jobs = JobRegistry()
