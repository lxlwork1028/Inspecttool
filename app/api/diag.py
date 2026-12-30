"""Diagnostic bundle import and live OOB/switch support log collection APIs (RBAC + threadpool)."""

from __future__ import annotations

import os
import shutil
import string
import tempfile
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.concurrency import run_in_threadpool

from app.logging_setup import safe_error_detail
from app.models import (
    DiagImportLocalRequest,
    DiagOOBCollectRequest,
    DiagSwitchCollectRequest,
    PortableKitExportRequest,
)
from app.services import auth, bundle_analyzer, diag_collect, portable_packager

router = APIRouter(tags=["diag"])


@router.post("/api/diag/import-upload")
async def import_diag_upload(
    request: Request,
    customer_name: str = Form(...),
    auto_analyze: bool = Form(True),
    use_ai: bool = Form(False),
    inspector_name: str = Form("运维工程师"),
    files: list[UploadFile] = File(...),
):
    auth.require_customer_access(request, customer_name)
    auth.require_perm(request, "can_inspect")
    if not files:
        raise HTTPException(status_code=400, detail="请至少选择一个诊断包或日志文件")
    tmp_dir = Path(tempfile.mkdtemp(prefix="inspecttool_diag_"))
    saved_paths: list[Path] = []
    seen_names: set[str] = set()
    try:
        for up in files:
            raw_name = Path(up.filename or "upload.log").name
            if not raw_name:
                continue
            # Avoid overwriting colliding filenames in the same upload batch (L9)
            dest_name = raw_name
            if dest_name in seen_names:
                p = Path(raw_name)
                dest_name = f"{p.stem}_{uuid.uuid4().hex[:6]}{p.suffix}"
            seen_names.add(dest_name)
            dest = tmp_dir / dest_name
            size = 0
            with dest.open("wb") as fh:
                while True:
                    chunk = await up.read(1024 * 1024)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > bundle_analyzer._MAX_UPLOAD_BYTES:
                        raise HTTPException(
                            status_code=413,
                            detail=f"文件 {raw_name} 超过 250 MB 浏览器上传上限，请改用「本地路径导入」方式处理大文件",
                        )
                    fh.write(chunk)
            saved_paths.append(dest)

        # Offload blocking bundle parsing from event loop (L4)
        result = await run_in_threadpool(
            bundle_analyzer.import_bundles_to_run,
            customer_name=customer_name,
            file_paths=saved_paths,
            auto_analyze=auto_analyze,
            use_ai=use_ai,
            inspector_name=inspector_name,
            copy_small_files=True,
        )
        return result
    except HTTPException:
        raise
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=safe_error_detail("导入分析失败", exc))
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


_FS_SKIP_NAMES = {"$recycle.bin", "system volume information"}


def _list_fs_roots() -> list[dict[str, str]]:
    if os.name == "nt":
        roots: list[dict[str, str]] = []
        try:
            import ctypes
            mask = ctypes.windll.kernel32.GetLogicalDrives()
            for idx, letter in enumerate(string.ascii_uppercase):
                if mask & (1 << idx):
                    p = f"{letter}:\\"
                    roots.append({"name": p, "path": p})
        except Exception:
            for letter in string.ascii_uppercase:
                p = f"{letter}:\\"
                if Path(p).exists():
                    roots.append({"name": p, "path": p})
        return roots
    return [{"name": "/", "path": "/"}]


def _list_fs_shortcuts() -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    home = Path.home()
    for label, cand in (("主目录", home), ("桌面", home / "Desktop"), ("下载", home / "Downloads")):
        try:
            if cand.is_dir():
                items.append({"name": label, "path": str(cand)})
        except OSError:
            continue
    return items


@router.get("/api/diag/fs/list")
def list_diag_local_fs(
    request: Request,
    path: str = Query("", max_length=1024),
    mode: str = Query("supported", pattern="^(supported|all|dir)$"),
    q: str = Query("", max_length=120),
    limit: int = Query(500, ge=1, le=2000),
):
    auth.require_perm(request, "can_inspect")
    roots = _list_fs_roots()
    shortcuts = _list_fs_shortcuts()
    raw_path = (path or "").strip()

    if not raw_path and os.name == "nt":
        entries = [
            {"name": r["name"], "path": r["path"], "is_dir": True, "size": 0, "mtime": ""}
            for r in roots
        ]
        return {
            "current_path": "",
            "parent_path": "",
            "roots": roots,
            "shortcuts": shortcuts,
            "entries": entries,
            "truncated": False,
            "total_count": len(entries),
        }

    target = Path(raw_path).expanduser() if raw_path else Path.home()
    try:
        resolved = target.resolve()
    except OSError as exc:
        raise HTTPException(status_code=400, detail=f"无效路径：{exc}")
    if not resolved.exists():
        raise HTTPException(status_code=404, detail=f"路径不存在：{resolved}")
    if not resolved.is_dir():
        resolved = resolved.parent

    parent_path = "" if resolved.parent == resolved else str(resolved.parent)
    q_low = q.strip().lower()
    allowed_exts = bundle_analyzer.ALLOWED_EXTENSIONS
    dirs: list[dict] = []
    files: list[dict] = []
    try:
        with os.scandir(resolved) as it:
            for entry in it:
                name = entry.name
                if name.lower() in _FS_SKIP_NAMES:
                    continue
                if q_low and q_low not in name.lower():
                    continue
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                except OSError:
                    continue
                if not is_dir:
                    if mode == "dir":
                        continue
                    ext = Path(name).suffix.lower()
                    if mode == "supported" and ext not in allowed_exts:
                        continue
                try:
                    st = entry.stat(follow_symlinks=False)
                    size = 0 if is_dir else int(st.st_size)
                    mtime = datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M")
                except OSError:
                    size = 0
                    mtime = ""
                item = {
                    "name": name,
                    "path": entry.path,
                    "is_dir": is_dir,
                    "size": size,
                    "mtime": mtime,
                }
                if is_dir:
                    dirs.append(item)
                else:
                    files.append(item)
    except PermissionError:
        raise HTTPException(status_code=403, detail=f"无权限访问目录：{resolved}")
    except OSError as exc:
        raise HTTPException(status_code=400, detail=f"无法读取目录：{exc}")

    dirs.sort(key=lambda x: x["name"].lower())
    files.sort(key=lambda x: x["name"].lower())
    combined = dirs + files
    total = len(combined)
    truncated = total > limit
    return {
        "current_path": str(resolved),
        "parent_path": parent_path,
        "roots": roots,
        "shortcuts": shortcuts,
        "entries": combined[:limit],
        "truncated": truncated,
        "total_count": total,
    }


@router.post("/api/diag/import-local")
def import_diag_local(payload: DiagImportLocalRequest, request: Request):
    auth.require_customer_access(request, payload.customer_name)
    auth.require_perm(request, "can_inspect")
    try:
        return bundle_analyzer.import_local_paths(
            customer_name=payload.customer_name,
            raw_paths=payload.paths,
            auto_analyze=payload.auto_analyze,
            use_ai=payload.use_ai,
            inspector_name=payload.inspector_name,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=safe_error_detail("本地导入分析失败", exc))


@router.post("/api/diag/collect-oob")
def collect_oob_diag(payload: DiagOOBCollectRequest, request: Request):
    auth.require_customer_access(request, payload.customer_name)
    auth.require_perm(request, "can_inspect")
    try:
        job = diag_collect.start_oob_collect_job(
            customer_name=payload.customer_name,
            device_ids=payload.device_ids,
            custom_action_uri=payload.custom_action_uri,
            custom_body=payload.custom_body,
            timeout=payload.timeout,
            include_plaintext_fallback=payload.include_plaintext_fallback,
            auto_analyze=payload.auto_analyze,
        )
        return {"job": job}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/diag/collect-switch")
def collect_switch_diag(payload: DiagSwitchCollectRequest, request: Request):
    auth.require_customer_access(request, payload.customer_name)
    auth.require_perm(request, "can_inspect")
    try:
        job = diag_collect.start_switch_collect_job(
            customer_name=payload.customer_name,
            device_ids=payload.device_ids,
            include_logfiles=payload.include_logfiles,
            timeout=payload.timeout,
            auto_analyze=payload.auto_analyze,
        )
        return {"job": job}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/api/diag/jobs/{job_id}")
def get_diag_job(job_id: str, request: Request):
    user = auth.require_user(request)
    job = diag_collect.get_diag_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="诊断采集任务不存在")
    if not auth.can_access_customer(user, job.get("customer_name", "")):
        raise HTTPException(status_code=403, detail="无权查看该客户任务")
    return {"job": job}


@router.get("/api/diag/portable-runtime")
def get_portable_runtime_info(request: Request):
    auth.require_user(request)
    return portable_packager.get_runtime_status()


@router.post("/api/diag/export-portable-kit")
def export_portable_kit(payload: PortableKitExportRequest, request: Request):
    auth.require_customer_access(request, payload.customer_name)
    auth.require_perm(request, "can_inspect")
    try:
        fmt = payload.archive_format or ("zip" if payload.platform == "windows" else "tar.gz")
        fname, data, media = portable_packager.build_portable_kit(
            customer_name=payload.customer_name,
            device_ids=payload.device_ids,
            protocols=list(payload.protocols) if payload.protocols else None,
            tool_overrides=payload.tool_overrides,
            platform=payload.platform,
            include_passwords=payload.include_passwords,
            include_python_runtime=payload.include_python_runtime,
            archive_format=fmt,
            concurrency=payload.concurrency,
            timeout=payload.timeout,
        )
        return Response(
            content=data,
            media_type=media,
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"},
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=safe_error_detail("导出离线巡检包失败", exc))
