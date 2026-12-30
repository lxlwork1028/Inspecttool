r"""Build a self-contained green portable Windows x64 zip package for InspectTool.

Layout inside zip:
  InspectTool-v<VERSION>-windows-x64-portable/
    runtime/python/           # Relocatable CPython 3.12 + all dependencies in Lib/site-packages
    app/                      # Backend & offline frontend source
    docs/                     # HELP.md & INSTALL.md
    portable/                 # portable_inspector.py
    templates/                # Excel & Word templates
    data/.gitkeep             # Clean empty data dir (never bundles customer secrets/logs)
    data/inspect/tools/.gitkeep
    launcher.py
    start.bat                 # Automatically uses runtime\python\python.exe (zero install)
    install.bat
    VERSION / README.md / CHANGELOG.md / requirements.txt
    使用说明.txt
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DIST_DIR = BASE_DIR / "dist"
VERSION = (BASE_DIR / "VERSION").read_text(encoding="utf-8").strip() if (BASE_DIR / "VERSION").exists() else "0.3.0"
FOLDER_NAME = f"InspectTool-v{VERSION}-windows-x64-portable"

SKIP_DIR_NAMES = {"__pycache__", ".pytest_cache", ".venv", "venv", ".git", "log", ".tools", ".python312", "dist"}
SKIP_SUFFIXES = {".pyc", ".pyo", ".tmp", ".bak", ".log"}

USAGE_TXT = f"""InspectTool v{VERSION} Windows 绿色免安装便携版
========================================================

一、使用步骤（全程离线，无需安装 Python）
1. 将本压缩包完整解压到任意目录（如 D:\\InspectTool，建议路径不要太深）。
2. 双击运行 start.bat，等待几秒后浏览器会自动打开：
     http://127.0.0.1:8999
   （若 8999 端口被占用，启动器会自动顺延并提示实际地址。）
3. 首次打开页面时，请为内置管理员账号 admin 设置登录密码（至少 6 位）。

二、版本升级（保留原有数据）
- 本便携包不包含 data\\ 与 log\\ 业务数据，也不包含 .master.key 主密钥。
- 升级时只需停止旧服务，将新版本压缩包内的文件解压覆盖到原目录即可；
  原有客户清单、历史报告、用户账号和加密密钥都会完整保留。

三、其他说明
- 默认仅本机访问（127.0.0.1:8999）。如需局域网访问，可在「系统与模版设置」中将监听地址改为 0.0.0.0 并重启服务。
- 详细说明请查看 docs\\INSTALL.md（安装部署）与 docs\\HELP.md（功能使用）。
- 本工具为单实例设计，请勿同时双开读写同一 data\\ 目录。
- 作者：lxlwork1028  |  © 2026 lxlwork1028. All Rights Reserved.
"""


def _locate_base_python(explicit: str = "") -> Path:
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    candidates.extend([
        Path(sys.base_prefix),
        BASE_DIR.parent / "devtools" / "python" / "cpython-3.12-windows-x86_64-none",
    ])
    for cand in candidates:
        if (cand / "python.exe").is_file() and (cand / "Lib").is_dir():
            return cand.resolve()
    raise FileNotFoundError("未找到可用的基础 CPython 3.12 目录，请通过 --python-dir 指定")


def _locate_uv(explicit: str = "") -> Path | None:
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    found = shutil.which("uv")
    if found:
        candidates.append(Path(found))
    candidates.extend([
        BASE_DIR.parent / "devtools" / "uv" / "uv.exe",
        Path.home() / ".local" / "bin" / "uv.exe",
    ])
    for cand in candidates:
        if cand.is_file():
            return cand.resolve()
    return None


def _copy_filtered_tree(src: Path, dst: Path) -> int:
    count = 0
    for item in src.rglob("*"):
        if not item.is_file():
            continue
        rel = item.relative_to(src)
        if any(part in SKIP_DIR_NAMES for part in rel.parts):
            continue
        if item.suffix.lower() in SKIP_SUFFIXES:
            continue
        target = dst / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item, target)
        count += 1
    return count


def main() -> int:
    parser = argparse.ArgumentParser(description="Build InspectTool Windows portable zip package")
    parser.add_argument("--python-dir", default="", help="Base CPython 3.12 directory (default: sys.base_prefix)")
    parser.add_argument("--uv", default="", help="Path to uv.exe (optional)")
    parser.add_argument("--out", default=str(DIST_DIR / f"{FOLDER_NAME}.zip"), help="Output zip path")
    parser.add_argument("--compress-level", type=int, default=6, help="ZIP deflate level (0-9)")
    args = parser.parse_args()

    t0 = time.monotonic()
    base_py = _locate_base_python(args.python_dir)
    uv_exe = _locate_uv(args.uv)
    out_zip = Path(args.out).resolve()
    out_zip.parent.mkdir(parents=True, exist_ok=True)

    print(f"Building {FOLDER_NAME}.zip")
    print(f"  Base Python : {base_py}")
    print(f"  uv          : {uv_exe or '(fallback to pip)'}")

    with tempfile.TemporaryDirectory(prefix="inspecttool_winbuild_") as tmp_root:
        pkg_dir = Path(tmp_root) / FOLDER_NAME
        py_dst = pkg_dir / "runtime" / "python"
        py_dst.mkdir(parents=True, exist_ok=True)

        # 1. Copy clean base CPython runtime (exclude existing third-party site-packages & tests)
        print("[1/4] Copying relocatable CPython 3.12 runtime ...")
        def _ignore_py(cur_dir: str, names: list[str]) -> set[str]:
            p = Path(cur_dir)
            ignored: set[str] = set()
            for n in names:
                if n in {"__pycache__", "test", "tests", "idlelib", "turtledemo"}:
                    ignored.add(n)
                elif p.name == "Lib" and n == "site-packages":
                    ignored.add(n)
                elif n.endswith((".pyc", ".pyo")):
                    ignored.add(n)
            return ignored

        shutil.copytree(base_py, py_dst, dirs_exist_ok=True, ignore=_ignore_py)
        site_packages = py_dst / "Lib" / "site-packages"
        site_packages.mkdir(parents=True, exist_ok=True)
        py_exe = py_dst / "python.exe"

        # 2. Install requirements directly into portable runtime/python/Lib/site-packages
        #    (NO .venv, NO hardcoded absolute paths in pyvenv.cfg!)
        print("[2/4] Installing requirements into runtime/python/Lib/site-packages ...")
        req_file = BASE_DIR / "requirements.txt"
        if uv_exe is not None:
            cmd = [
                str(uv_exe), "pip", "install",
                "--python", str(py_exe),
                "--system",
                "--break-system-packages",
                "--no-compile",
                "-r", str(req_file),
            ]
        else:
            cmd = [
                str(py_exe), "-m", "pip", "install",
                "--no-warn-script-location",
                "--disable-pip-version-check",
                "--break-system-packages",
                "-r", str(req_file),
            ]
        proc = subprocess.run(cmd, capture_output=False)
        if proc.returncode != 0:
            raise RuntimeError(f"Dependency install failed (exit {proc.returncode})")

        # Quick sanity check inside the staged portable Python
        chk = subprocess.run(
            [str(py_exe), "-c", "import fastapi, uvicorn, pydantic, httpx, paramiko, pyghmi, openpyxl, docx, matplotlib, bcrypt, cryptography; print('STAGED_DEPS_OK')"],
            capture_output=True, text=True,
        )
        if chk.returncode != 0 or "STAGED_DEPS_OK" not in chk.stdout:
            raise RuntimeError(f"Staged runtime import check failed:\n{chk.stderr}\n{chk.stdout}")

        # 3. Copy application files (strictly NO customer data, logs, secrets, or .git)
        print("[3/4] Staging application source, docs, and templates ...")
        for fname in ("launcher.py", "start.bat", "install.bat", "VERSION", "README.md", "CHANGELOG.md", "requirements.txt"):
            src = BASE_DIR / fname
            if src.is_file():
                shutil.copy2(src, pkg_dir / fname)
        for dname in ("app", "templates", "portable"):
            src = BASE_DIR / dname
            if src.is_dir():
                _copy_filtered_tree(src, pkg_dir / dname)
        for doc_name in ("HELP.md", "INSTALL.md", "log_formats.md"):
            src = BASE_DIR / "docs" / doc_name
            if src.is_file():
                (pkg_dir / "docs").mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, pkg_dir / "docs" / doc_name)

        # Ensure clean empty data directory markers (no real data!)
        (pkg_dir / "data" / "inspect" / "tools").mkdir(parents=True, exist_ok=True)
        (pkg_dir / "data" / ".gitkeep").write_text("", encoding="utf-8")
        (pkg_dir / "data" / "inspect" / "tools" / ".gitkeep").write_text("", encoding="utf-8")
        (pkg_dir / "log").mkdir(parents=True, exist_ok=True)
        (pkg_dir / "使用说明.txt").write_text(USAGE_TXT, encoding="utf-8", newline="\r\n")

        # 4. Compress into portable zip
        print(f"[4/4] Compressing to {out_zip} ...")
        if out_zip.exists():
            out_zip.unlink()
        file_count = 0
        with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=args.compress_level) as zf:
            for item in sorted(pkg_dir.rglob("*")):
                if item.is_file():
                    arc = f"{FOLDER_NAME}/{item.relative_to(pkg_dir).as_posix()}"
                    zf.write(item, arcname=arc)
                    file_count += 1

    size_mb = out_zip.stat().st_size / (1024 * 1024)
    print(f"DONE: {out_zip} ({file_count} files, {size_mb:.2f} MB) in {time.monotonic() - t0:.1f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
