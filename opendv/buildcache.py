"""The build cache: one compiled model per target, shared by `run` and `regress`.

A build lives in <project>/sim/_build/<target>/<settings>/<sources>/:
- <settings> hashes what goes into the compile besides the sources: the Verilator command line
  (file list path, build args, parameters, waves, code coverage), the toplevel, and the Verilator,
  cocotb and cache-format versions.
- <sources> hashes the contents of every file the compile read, as Verilator recorded it in
  Vtop__ver.d: the file lists, the sources and every `include. So a header edit counts, and
  a new file shows up through the file list that names it.

A build is reused when its settings match and every file it read still has the same contents.
Otherwise a new one is compiled in a temporary folder and renamed into place, so a reader never
sees a half-built model. One compile at a time runs per target and settings: a second caller
waits for it, then reuses it. Each user holds a shared lock on the build while using it; only
the newest KEEP builds per settings are kept, and a build in use is never removed.
"""

import fcntl
import functools
import hashlib
import json
import os
import shutil
import subprocess
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from . import config

FORMAT = 1  # bump when the cache layout or key changes
KEEP = 2    # builds kept per (target, settings): the current one and the one before
MANIFEST = "opendv_build.json"


@dataclass
class Build:
    """A compiled model ready to simulate. Keep it open (`with`) while simulating from it."""
    dir: Path
    reused: bool
    secs: float  # compile time; 0 when reused
    _lock: object = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.release()

    def release(self):
        if self._lock:
            self._lock.close()
            self._lock = None


@functools.lru_cache(maxsize=1)
def _tool_versions() -> dict:
    import cocotb

    v = subprocess.run(["verilator", "--version"], capture_output=True, text=True).stdout.strip()
    root = subprocess.run(["verilator", "--getenv", "VERILATOR_ROOT"], capture_output=True, text=True).stdout.strip()
    return {"verilator": v, "verilator_root": root, "cocotb": cocotb.__version__}


def settings(project: config.Project, target: config.Target, *, code_cov: bool, waves: bool) -> dict:
    from .simulator import verilator_args

    v = _tool_versions()
    return {"format": FORMAT, "toplevel": target.toplevel, "parameters": target.parameters,
            "args": verilator_args(project, target, code_cov=code_cov, waves=waves),
            "verilator": v["verilator"], "cocotb": v["cocotb"]}


def _digest(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()[:16]


def _file_hash(p: str) -> str | None:
    try:
        return hashlib.sha256(Path(p).read_bytes()).hexdigest()
    except OSError:
        return None


def recorded_inputs(bdir: Path) -> list[str]:
    """The files Verilator read for the build in `bdir` (from Vtop__ver.d), less its own
    outputs and Verilator's own installation (its version is in the settings)."""
    text = (bdir / "Vtop__ver.d").read_text()
    deps = text.split(":", 1)[1].replace("\\\n", " ").split() if ":" in text else []
    root = _tool_versions()["verilator_root"]
    skip = [str(bdir) + os.sep] + ([root.rstrip(os.sep) + os.sep] if root else [])
    return sorted({d for d in deps if not any(d.startswith(s) for s in skip)})


def _sources_key(hashes: dict) -> str:
    return _digest(hashes)


def _still_valid(bdir: Path, want: dict) -> bool:
    try:
        m = json.loads((bdir / MANIFEST).read_text())
    except (OSError, ValueError):
        return False
    if m.get("settings") != want:
        return False
    return all(_file_hash(p) == h for p, h in m["inputs"].items())


def _lock(bdir: Path, mode: int):
    """Open and lock <bdir>/.lock; None if non-blocking and taken, or the build is gone."""
    try:
        f = open(bdir / ".lock", "a")
    except OSError:
        return None
    try:
        fcntl.flock(f, mode)
    except BlockingIOError:
        f.close()
        return None
    return f


def _newest_first(sdir: Path) -> list[Path]:
    found = []
    for d in sdir.iterdir() if sdir.is_dir() else []:
        if d.is_dir() and not d.name.startswith(".") and (d / MANIFEST).exists():
            found.append(((d / MANIFEST).stat().st_mtime, d))
    return [d for _, d in sorted(found, reverse=True)]


def _prune(sdir: Path):
    for d in _newest_first(sdir)[KEEP:]:
        f = _lock(d, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if f is None:  # in use: leave it for a later prune
            continue
        trash = sdir / f".trash-{uuid.uuid4().hex[:8]}"
        try:
            d.rename(trash)
        except OSError:
            f.close()
            continue
        f.close()
        shutil.rmtree(trash, ignore_errors=True)
    for t in sdir.glob(".trash-*"):  # left behind by an interrupted prune
        shutil.rmtree(t, ignore_errors=True)


def cache_dir(project: config.Project, target: config.Target) -> Path:
    return project.sim_dir / "_build" / target.name


def _find(sdir: Path, want: dict) -> "Build | None":
    """The newest still-valid build in `sdir`, locked shared; None if there is none."""
    for d in _newest_first(sdir):
        f = _lock(d, fcntl.LOCK_SH)
        if f is None:
            continue
        if (d / MANIFEST).exists() and _still_valid(d, want):
            os.utime(d / MANIFEST)  # most recently used
            return Build(d, True, 0.0, f)
        f.close()
    return None


def get(project: config.Project, target: config.Target, *, code_cov: bool, waves: bool,
        rebuild: bool = False, build_only_if_missing: bool = True) -> tuple[Build | None, str | None]:
    """A build of `target` with these settings: reused if still valid, else compiled.
    Returns (build, None), or (None, error text). With build_only_if_missing=False, no
    compile happens: a missing or stale build is an error (`regress --skip-build`).
    One compile at a time per target and settings: a second caller waits, then reuses it."""
    want = settings(project, target, code_cov=code_cov, waves=waves)
    sdir = cache_dir(project, target) / _digest(want)
    if not rebuild and (b := _find(sdir, want)):
        return b, None
    if not build_only_if_missing:
        return None, (f"no up-to-date build of {target.name} with these settings in {cache_dir(project, target)}; "
                      "run without --skip-build")
    sdir.mkdir(parents=True, exist_ok=True)
    with open(sdir / ".build.lock", "a") as bl:
        try:
            fcntl.flock(bl, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(f"  waiting for another compile of {target.name} to finish", flush=True)
            fcntl.flock(bl, fcntl.LOCK_EX)
            if not rebuild and (b := _find(sdir, want)):
                return b, None
        return _compile(project, target, sdir, want, code_cov=code_cov, waves=waves, rebuild=rebuild)


def _compile(project, target, sdir: Path, want: dict, *, code_cov: bool, waves: bool,
             rebuild: bool) -> tuple[Build | None, str | None]:
    from .simulator import build_target

    tmp = sdir / f".tmp-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    _, secs, err = build_target(project, target, tmp, code_cov=code_cov, waves=waves)
    if err:
        failed = sdir / "last_failed"
        shutil.rmtree(failed, ignore_errors=True)
        tmp.rename(failed)
        return None, err + f"\n(build log: {failed / 'build.log'})"
    inputs = {p: _file_hash(p) for p in recorded_inputs(tmp)}
    (tmp / MANIFEST).write_text(json.dumps({"settings": want, "inputs": inputs, "secs": round(secs, 1),
                                            "built": time.strftime("%Y-%m-%d %H:%M:%S")}, indent=2))
    final = sdir / _sources_key(inputs)
    if final.exists() and rebuild:  # --rebuild: replace the same-sources build, unless it is in use
        ex = _lock(final, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if ex is not None:
            trash = sdir / f".trash-{uuid.uuid4().hex[:8]}"
            final.rename(trash)
            ex.close()
            shutil.rmtree(trash, ignore_errors=True)
    try:
        tmp.rename(final)
    except OSError:  # the same sources were built by another process (or are in use): keep that build
        shutil.rmtree(tmp, ignore_errors=True)
    f = _lock(final, fcntl.LOCK_SH)
    _prune(sdir)
    return Build(final, False, secs, f), None
