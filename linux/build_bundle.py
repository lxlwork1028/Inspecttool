"""Pack d:\\Inspecttool into a single self-contained Ubuntu 22.04 offline installer tarball."""

from __future__ import annotations

import io
import tarfile
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
LINUX_DIR = BASE_DIR / "linux"
VERSION = (BASE_DIR / "VERSION").read_text(encoding="utf-8").strip() if (BASE_DIR / "VERSION").exists() else "0.2.6"
FOLDER_NAME = f"inspecttool-ubuntu2204-offline-v{VERSION}"
OUT_PATH = LINUX_DIR / f"{FOLDER_NAME}.tar.gz"

EXEC_NAMES = {"install.sh", "start.sh", "stop.sh", "status.sh", "portable_inspector.py"}
SKIP_DIR_NAMES = {"__pycache__", ".pytest_cache", ".venv", "venv", ".git", "log"}
SKIP_SUFFIXES = {".pyc", ".pyo", ".tmp"}


def _add_file(tf: tarfile.TarFile, src: Path, arc_rel: str, *, force_lf: bool = False, mode: int | None = None) -> None:
    data = src.read_bytes()
    if force_lf:
        data = data.replace(b"\r\n", b"\n")
    ti = tarfile.TarInfo(name=f"{FOLDER_NAME}/{arc_rel}")
    ti.size = len(data)
    ti.mtime = int(src.stat().st_mtime)
    if mode is not None:
        ti.mode = mode
    elif src.name in EXEC_NAMES:
        ti.mode = 0o755
    else:
        ti.mode = 0o644
    tf.addfile(ti, io.BytesIO(data))


def _add_stream_file(tf: tarfile.TarFile, src: Path, arc_rel: str, mode: int = 0o644) -> None:
    ti = tarfile.TarInfo(name=f"{FOLDER_NAME}/{arc_rel}")
    ti.size = src.stat().st_size
    ti.mtime = int(src.stat().st_mtime)
    ti.mode = mode
    with src.open("rb") as fh:
        tf.addfile(ti, fh)


def _add_tree(tf: tarfile.TarFile, root: Path, prefix: str) -> int:
    count = 0
    if not root.exists():
        return count
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        if any(part in SKIP_DIR_NAMES for part in p.relative_to(root).parts):
            continue
        if p.suffix.lower() in SKIP_SUFFIXES:
            continue
        rel = f"{prefix}/{p.relative_to(root).as_posix()}"
        if p.suffix in {".sh", ".py"}:
            _add_file(tf, p, rel, force_lf=True, mode=0o755 if p.name in EXEC_NAMES else 0o644)
        else:
            _add_stream_file(tf, p, rel, mode=0o644)
        count += 1
    return count


def main() -> int:
    t0 = time.monotonic()
    # Remove any older version tarballs? Keep only current build clean
    if OUT_PATH.exists():
        OUT_PATH.unlink()

    counts: dict[str, int] = {}
    with tarfile.open(OUT_PATH, mode="w:gz", compresslevel=1) as tf:
        # 1. Installer & ops scripts (force LF + executable)
        for fname in ("install.sh", "start.sh", "stop.sh", "status.sh"):
            p = LINUX_DIR / fname
            if p.is_file():
                _add_file(tf, p, fname, force_lf=True, mode=0o755)
        for fname in ("inspecttool.service.tpl", "README_Ubuntu部署说明.txt", "requirements_linux.txt"):
            p = LINUX_DIR / fname
            if p.is_file():
                _add_file(tf, p, fname, force_lf=True, mode=0o644)

        # 2. App source & shared assets (excludes customer data/ & log/ & portable/runtime/)
        for fname in ("launcher.py", "requirements.txt", "VERSION", "CHANGELOG.md"):
            p = BASE_DIR / fname
            if p.is_file():
                _add_file(tf, p, fname, force_lf=(fname.endswith(".py")), mode=0o644)

        counts["app"] = _add_tree(tf, BASE_DIR / "app", "app")
        counts["templates"] = _add_tree(tf, BASE_DIR / "templates", "templates")
        counts["tools"] = _add_tree(tf, BASE_DIR / "data" / "inspect" / "tools", "data/inspect/tools")
        counts["docs"] = _add_tree(tf, BASE_DIR / "docs", "docs")
        # Include portable_inspector.py only (exclude heavy Windows/Linux duplicate runtimes inside portable/runtime)
        pi_py = BASE_DIR / "portable" / "portable_inspector.py"
        if pi_py.is_file():
            _add_file(tf, pi_py, "portable/portable_inspector.py", force_lf=True, mode=0o755)

        # 3. Offline Linux runtime, wheels, fonts, optional debs
        counts["runtime"] = _add_tree(tf, LINUX_DIR / "runtime", "runtime")
        counts["wheels"] = _add_tree(tf, LINUX_DIR / "wheels", "wheels")
        counts["fonts"] = _add_tree(tf, LINUX_DIR / "fonts", "fonts")
        counts["debs"] = _add_tree(tf, LINUX_DIR / "debs", "debs")

    mb = OUT_PATH.stat().st_size / 1024 / 1024
    print(f"BUILT: {OUT_PATH} ({mb:.2f} MB) in {time.monotonic() - t0:.1f}s")
    print("COUNTS:", counts)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
