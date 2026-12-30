# InspectTool Windows 一键环境初始化脚本（UTF-8 with BOM，兼容 PowerShell 5.1）
$ErrorActionPreference = "Stop"

$Root = (Split-Path -Parent $PSScriptRoot)
Set-Location $Root

$VenvPy = Join-Path $Root ".venv\Scripts\python.exe"
$ReqFile = Join-Path $Root "requirements.txt"
$ToolsDir = Join-Path $Root ".tools\uv"
$PyStore = Join-Path $Root ".python312"
$CheckCode = "import fastapi, uvicorn, pydantic, httpx, paramiko, pyghmi, openpyxl, docx, matplotlib, bcrypt, cryptography; print('DEPS_OK')"

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  InspectTool Windows 环境自动初始化" -ForegroundColor Cyan
Write-Host "  目录: $Root" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan

# 1. 已存在健康 .venv 则直接跳过
if (Test-Path $VenvPy) {
    $chk = & $VenvPy -c $CheckCode 2>$null
    if ($LASTEXITCODE -eq 0 -and ($chk -match "DEPS_OK")) {
        Write-Host "[OK] 检测到现有 .venv 环境且依赖完整，跳过安装。" -ForegroundColor Green
        exit 0
    }
    Write-Host "[提示] 检测到现有 .venv 依赖不完整，将尝试修复..." -ForegroundColor Yellow
}

# 2. 查找可用 uv
function Find-Uv {
    $cmd = Get-Command uv -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    foreach ($cand in @(
        (Join-Path $ToolsDir "uv.exe"),
        (Join-Path $env:USERPROFILE ".local\bin\uv.exe")
    )) {
        if (Test-Path $cand) { return $cand }
    }
    return $null
}

# 3. 查找系统 Python 3.11+
function Find-SystemPython {
    $pyLauncher = Get-Command py -ErrorAction SilentlyContinue
    if ($pyLauncher) {
        foreach ($ver in @("-3.12", "-3.13", "-3.11")) {
            $out = & $pyLauncher.Source $ver -c "import sys; print(sys.executable)" 2>$null
            if ($LASTEXITCODE -eq 0 -and $out -and (Test-Path ($out.Trim()))) {
                return $out.Trim()
            }
        }
    }
    $pyCmd = Get-Command python -ErrorAction SilentlyContinue
    if ($pyCmd) {
        $ok = & $pyCmd.Source -c "import sys; print(1 if sys.version_info >= (3,11) else 0)" 2>$null
        if ($LASTEXITCODE -eq 0 -and $ok -and $ok.Trim() -eq "1") {
            return $pyCmd.Source
        }
    }
    return $null
}

$UvExe = Find-Uv
$SysPy = Find-SystemPython
$TsinghuaIndex = "https://pypi.tuna.tsinghua.edu.cn/simple"

if (-not $UvExe -and -not $SysPy) {
    Write-Host "[1/3] 本机未检测到 Python 3.11+ 或 uv，正在下载便携 uv 到 .tools\uv\ ..." -ForegroundColor Yellow
    New-Item -ItemType Directory -Force -Path $ToolsDir | Out-Null
    $zipPath = Join-Path $ToolsDir "uv.zip"
    $uvUrl = "https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-pc-windows-msvc.zip"
    try {
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        Invoke-WebRequest -Uri $uvUrl -OutFile $zipPath -UseBasicParsing -TimeoutSec 60
        Expand-Archive -Path $zipPath -DestinationPath $ToolsDir -Force
        Remove-Item -Force $zipPath -ErrorAction SilentlyContinue
    } catch {
        Remove-Item -Force $zipPath -ErrorAction SilentlyContinue
        throw "下载便携 uv 失败：$($_.Exception.Message)。请直接从 GitHub Releases 下载 Windows 绿色免安装便携包（zip）。"
    }
    $UvExe = Join-Path $ToolsDir "uv.exe"
    if (-not (Test-Path $UvExe)) {
        throw "便携 uv 解压异常，请改用 Windows 绿色免安装便携包。"
    }
}

if ($UvExe) {
    Write-Host "[2/3] 使用 uv 创建 .venv 并安装依赖: $UvExe" -ForegroundColor Cyan
    $env:UV_PYTHON_INSTALL_DIR = $PyStore
    if (-not (Test-Path $VenvPy)) {
        $basePy = $SysPy
        if (-not $basePy) {
            Write-Host "      正在下载独立便携 Python 3.12 到 .python312\ ..."
            & $UvExe python install 3.12
            if ($LASTEXITCODE -ne 0) { throw "uv 下载 Python 3.12 失败" }
            $basePy = (& $UvExe python find 3.12).Trim()
        }
        & $UvExe venv (Join-Path $Root ".venv") --python $basePy --seed
        if ($LASTEXITCODE -ne 0) { throw "创建 .venv 失败" }
    }
    Write-Host "      正在安装 requirements.txt ..."
    & $UvExe pip install --python $VenvPy -r $ReqFile
    if ($LASTEXITCODE -ne 0) {
        Write-Host "      官方源安装失败，自动切换清华镜像重试..." -ForegroundColor Yellow
        & $UvExe pip install --python $VenvPy -i $TsinghuaIndex -r $ReqFile
        if ($LASTEXITCODE -ne 0) { throw "安装 Python 依赖失败" }
    }
} else {
    Write-Host "[2/3] 使用系统 Python 创建 .venv 并安装依赖: $SysPy" -ForegroundColor Cyan
    if (-not (Test-Path $VenvPy)) {
        & $SysPy -m venv (Join-Path $Root ".venv")
        if ($LASTEXITCODE -ne 0) { throw "创建 .venv 失败" }
    }
    & $VenvPy -m pip install --disable-pip-version-check -r $ReqFile
    if ($LASTEXITCODE -ne 0) {
        Write-Host "      官方源安装失败，自动切换清华镜像重试..." -ForegroundColor Yellow
        & $VenvPy -m pip install --disable-pip-version-check -i $TsinghuaIndex -r $ReqFile
        if ($LASTEXITCODE -ne 0) { throw "安装 Python 依赖失败" }
    }
}

Write-Host "[3/3] 校验核心依赖并初始化预设指令集与模版 ..." -ForegroundColor Cyan
$initCode = @"
import fastapi, uvicorn, pydantic, httpx, paramiko, pyghmi, openpyxl, docx, matplotlib, bcrypt, cryptography
from app.config import ensure_base_dirs
from app.services import auth, tool_registry, excel_service, report_generator
ensure_base_dirs()
auth.ensure_users_initialized()
tool_registry.ensure_default_presets(overwrite=False)
if not excel_service.EXCEL_TEMPLATE_FILE.exists():
    excel_service.generate_device_template()
if not report_generator.WORD_TEMPLATE_FILE.exists():
    report_generator.generate_word_template()
print('INIT_OK')
"@
$out = & $VenvPy -c $initCode
if ($LASTEXITCODE -ne 0) {
    throw "依赖校验或初始化失败"
}
Write-Host "[OK] 初始化完成！现在可以双击 start.bat 启动 InspectTool。" -ForegroundColor Green
