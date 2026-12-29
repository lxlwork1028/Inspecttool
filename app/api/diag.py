"""Diagnostic bundle import and live OOB/switch support log collection APIs."""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from urllib.parse import quote

from fastapi import APIRouter, File, Form, HTTPException, Response, UploadFile

from app.models import (
    DiagImportLocalRequest,
    DiagOOBCollectRequest,
    DiagSwitchCollectRequest,
    PortableKitExportRequest,
)
from app.services import bundle_analyzer, diag_collect, portable_packager

router = APIRouter(tags=["diag"])


@router.post("/api/diag/import-upload")
async def import_diag_upload(
    customer_name: str = Form(...),
    auto_analyze: bool = Form(True),
    use_ai: bool = Form(False),
    inspector_name: str = Form("运维工程师"),
    files: list[UploadFile] = File(...),
):
    if not files:
        raise HTTPException(status_code=400, detail="请至少选择一个诊断包或日志文件")
    tmp_dir = Path(tempfile.mkdtemp(prefix="inspecttool_diag_"))
    saved_paths: list[Path] = []
    try:
        for up in files:
            raw_name = Path(up.filename or "upload.log").name
            if not raw_name:
                continue
            dest = tmp_dir / raw_name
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

        result = bundle_analyzer.import_bundles_to_run(
            customer_name=customer_name,
            file_paths=saved_paths,
            auto_analyze=auto_analyze,
            use_ai=use_ai,
            inspector_name=inspector_name,
            copy_small_files=True,
        )
        return result
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"导入分析失败：{exc}")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


@router.post("/api/diag/import-local")
def import_diag_local(payload: DiagImportLocalRequest):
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
        raise HTTPException(status_code=500, detail=f"本地导入分析失败：{exc}")


@router.post("/api/diag/collect-oob")
def collect_oob_diag(payload: DiagOOBCollectRequest):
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
def collect_switch_diag(payload: DiagSwitchCollectRequest):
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
def get_diag_job(job_id: str):
    job = diag_collect.get_diag_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="诊断采集任务不存在")
    return {"job": job}


@router.get("/api/diag/portable-runtime")
def get_portable_runtime_info():
    return portable_packager.get_runtime_status()


@router.post("/api/diag/export-portable-kit")
def export_portable_kit(payload: PortableKitExportRequest):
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
        raise HTTPException(status_code=500, detail=f"导出离线巡检包失败：{exc}")
