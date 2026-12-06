param(
    [int]$Port = 7860,
    [string]$BindHost = "127.0.0.1",
    [string]$Proxy = "",
    [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"
$env:PYTHONUTF8 = "1"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $RepoRoot

Write-Host "[Drawing Studio] 项目目录: $RepoRoot" -ForegroundColor Cyan

# Locate Python 3.10+
$PyExe = $null
$PyPrefixArgs = @()
if (Get-Command "py" -ErrorAction SilentlyContinue) {
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $ver = & py -3 -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}'); assert sys.version_info >= (3,10)" 2>$null
        if ($LASTEXITCODE -eq 0) {
            $PyExe = "py"
            $PyPrefixArgs = @("-3")
        }
    } catch {} finally {
        $ErrorActionPreference = $prevEap
    }
}
if (-not $PyExe -and (Get-Command "python" -ErrorAction SilentlyContinue)) {
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & python -c "import sys; assert sys.version_info >= (3,10)" 2>$null
        if ($LASTEXITCODE -eq 0) {
            $PyExe = "python"
        }
    } catch {} finally {
        $ErrorActionPreference = $prevEap
    }
}
if (-not $PyExe) {
    Write-Host "[ERROR] 未检测到 Python 3.10+。请先从 https://www.python.org/downloads/windows/ 安装并勾选 Add Python to PATH。" -ForegroundColor Red
    exit 1
}

if ($Proxy -and $Proxy.Trim() -ne "") {
    $env:HTTP_PROXY = $Proxy.Trim()
    $env:HTTPS_PROXY = $Proxy.Trim()
    Write-Host "[Drawing Studio] 已启用代理: $($Proxy.Trim())" -ForegroundColor Yellow
}

$VenvDir = Join-Path $RepoRoot ".venv"
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
if (-not (Test-Path $VenvPython)) {
    Write-Host "[Drawing Studio] 首次运行，正在创建虚拟环境 .venv ..." -ForegroundColor Cyan
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $PyExe @PyPrefixArgs -m venv $VenvDir
        $venvExit = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prevEap
    }
    if ($venvExit -ne 0 -or -not (Test-Path $VenvPython)) {
        Write-Host "[ERROR] 创建 .venv 失败，请检查 Python 安装。" -ForegroundColor Red
        exit 1
    }
}

# Check core dependency (uvicorn + fastapi + httpx)
$prevEap = $ErrorActionPreference
$ErrorActionPreference = "Continue"
try {
    & $VenvPython -c "import uvicorn, fastapi, httpx" 2>$null
    $depExit = $LASTEXITCODE
} finally {
    $ErrorActionPreference = $prevEap
}
if ($depExit -ne 0) {
    Write-Host "[Drawing Studio] 正在安装 backend 依赖 (requirements.txt) ..." -ForegroundColor Cyan
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $VenvPython -m pip install --upgrade pip
        & $VenvPython -m pip install -r (Join-Path $RepoRoot "requirements.txt")
        $pipExit = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prevEap
    }
    if ($pipExit -ne 0) {
        Write-Host "[ERROR] 依赖安装失败，请检查网络/代理或错误信息。" -ForegroundColor Red
        exit 1
    }
}

if (-not (Get-Command "ffmpeg" -ErrorAction SilentlyContinue)) {
    Write-Host "[WARN] 未检测到 ffmpeg（视频封面抽帧与 RIFE 合并需要）。推荐安装：winget install Gyan.FFmpeg" -ForegroundColor Yellow
}

$WebDist = Join-Path $RepoRoot "web\dist\index.html"
if (-not (Test-Path $WebDist)) {
    Write-Host "[WARN] 未检测到 web\dist\index.html。如使用源码仓库运行，请先执行: cd web && npm ci && npm run build" -ForegroundColor Yellow
}

New-Item -ItemType Directory -Force -Path (Join-Path $RepoRoot "data") | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $RepoRoot "config\private") | Out-Null

$Url = "http://${BindHost}:${Port}"
$PwFile = Join-Path $RepoRoot "data\admin-password"
Write-Host ""
Write-Host "============================================================" -ForegroundColor Green
Write-Host "  Drawing Studio 正在启动: $Url" -ForegroundColor Green
Write-Host "  首次初始管理员密码将生成在: $PwFile" -ForegroundColor Green
Write-Host "  GCP OAuth 配置文档: docs\OAUTH_SETUP.md" -ForegroundColor Green
Write-Host "  按 Ctrl+C 可停止服务" -ForegroundColor Green
Write-Host "============================================================" -ForegroundColor Green
Write-Host ""

if (-not $NoBrowser) {
    $HealthUrl = "${Url}/api/health"
    Start-Job -ScriptBlock {
        param($CheckUrl, $OpenUrl, $PwPath)
        for ($i = 0; $i -lt 45; $i++) {
            try {
                $resp = Invoke-WebRequest -Uri $CheckUrl -UseBasicParsing -TimeoutSec 2
                if ($resp.StatusCode -eq 200) {
                    Start-Process $OpenUrl | Out-Null
                    if (Test-Path $PwPath) {
                        $pw = (Get-Content -Path $PwPath -Raw).Trim()
                        if ($pw) {
                            Write-Host "[Drawing Studio] 初始管理员密码 (data\admin-password): $pw" -ForegroundColor Cyan
                        }
                    }
                    break
                }
            } catch {}
            Start-Sleep -Seconds 1
        }
    } -ArgumentList $HealthUrl, $Url, $PwFile | Out-Null
}

$ErrorActionPreference = "Continue"
& $VenvPython -m uvicorn backend.main:app --host $BindHost --port $Port
exit $LASTEXITCODE
