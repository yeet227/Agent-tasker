# ==============================================================================
# Agent-Tasker Startup & Automated Provisioning Script (Windows 10 & Windows 11)
# Compatible with Windows PowerShell 5.1+ and PowerShell 7+.
# ==============================================================================
param(
    [ValidateSet("auto", "ultra_light", "laptop", "desktop", "workstation", "enthusiast", "all_sizes")]
    [string]$ModelTier = "auto",
    [ValidateSet("pack", "primary_only")]
    [string]$InstallMode = "pack",
    [switch]$SkipModels,
    [switch]$SkipOllamaInstall,
    [switch]$NoServe,
    [switch]$ForceRebuildUI
)

$ErrorActionPreference = "Stop"

# Ensure TLS 1.2 on Windows 10 PowerShell 5.1
try {
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
} catch {
    # Ignore if managed by runtime
}

function Get-WindowsProfile {
    $build = 0
    try {
        $regVal = (Get-ItemProperty -Path "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion" -Name "CurrentBuildNumber" -ErrorAction Stop).CurrentBuildNumber
        [void][int]::TryParse([string]$regVal, [ref]$build)
    } catch {
        $build = 0
    }
    if ($build -le 0) {
        $build = [System.Environment]::OSVersion.Version.Build
    }
    if ($build -ge 22000) {
        return @{
            Name = "Windows 11"
            Build = $build
            Profile = "windows11"
        }
    }
    return @{
        Name = "Windows 10"
        Build = $build
        Profile = "windows10"
    }
}

function Find-RealPython {
    # Avoid Windows 10/11 Microsoft Store WindowsApps alias stub
    $candidates = @(
        @{ Cmd = "py"; Args = @("-3.12") },
        @{ Cmd = "py"; Args = @("-3.11") },
        @{ Cmd = "py"; Args = @("-3") },
        @{ Cmd = "python"; Args = @() },
        @{ Cmd = "python3"; Args = @() }
    )

    foreach ($cand in $candidates) {
        $found = Get-Command $cand.Cmd -ErrorAction SilentlyContinue
        if (-not $found) { continue }
        if ($found.Source -like "*\Microsoft\WindowsApps\*") {
            continue
        }
        try {
            $checkArgs = @()
            $checkArgs += $cand.Args
            $checkArgs += @("-c", "import sys; print(f'{sys.version_info[0]}.{sys.version_info[1]}'); sys.exit(0 if sys.version_info >= (3, 11) else 1)")
            $verOut = & $found.Source @checkArgs 2>$null
            if ($LASTEXITCODE -eq 0) {
                return @{
                    Exe = $found.Source
                    BaseArgs = $cand.Args
                    Version = ($verOut | Select-Object -First 1)
                }
            }
        } catch {
            continue
        }
    }
    return $null
}

function Set-EnvKey {
    param([string]$FilePath, [string]$Key, [string]$Value)
    if (-not (Test-Path $FilePath)) { return }
    $lines = Get-Content -Path $FilePath
    $updated = $false
    $out = @()
    foreach ($line in $lines) {
        if ($line -match "^\s*$Key=") {
            $out += "$Key=$Value"
            $updated = $true
        } else {
            $out += $line
        }
    }
    if (-not $updated) {
        $out += "$Key=$Value"
    }
    $targetPath = $FilePath
    if (-not [System.IO.Path]::IsPathRooted($targetPath)) {
        $targetPath = Join-Path (Get-Location).Path $targetPath
    }
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllLines($targetPath, [string[]]$out, $utf8NoBom)
}

Push-Location $PSScriptRoot
try {
$winInfo = Get-WindowsProfile
Write-Host ("=== Agent-Tasker: Local-First Multi-Agent Assistant ({0}, Build {1}) ===" -f $winInfo.Name, $winInfo.Build) -ForegroundColor Cyan

# 1. Locate Python 3.11+ (or attempt automatic install on Windows 10/11)
$pyInfo = Find-RealPython
if (-not $pyInfo) {
    Write-Host "Python 3.11+ not detected (skipping Microsoft Store stubs). Attempting auto-install..." -ForegroundColor Yellow
    $winget = Get-Command "winget" -ErrorAction SilentlyContinue
    if ($winget) {
        & $winget.Source install --id Python.Python.3.12 -e --silent --accept-package-agreements --accept-source-agreements
    } else {
        $choco = Get-Command "choco" -ErrorAction SilentlyContinue
        if ($choco) {
            & $choco.Source install python312 -y
        }
    }
    $machinePath = [System.Environment]::GetEnvironmentVariable("Path", "Machine")
    $userPath = [System.Environment]::GetEnvironmentVariable("Path", "User")
    $env:Path = "$machinePath;$userPath"
    $pyInfo = Find-RealPython
}

if (-not $pyInfo) {
    Write-Host "[ERROR] Python 3.11+ is required. Download from https://www.python.org/downloads/windows/ and check 'Add python.exe to PATH'." -ForegroundColor Red
    exit 1
}

Write-Host ("Using Python {0} at {1}" -f $pyInfo.Version, $pyInfo.Exe) -ForegroundColor Gray

# 2. Bootstrap .venv and dependencies
$venvPython = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPython)) {
    Write-Host "Creating Python virtual environment (.venv)..." -ForegroundColor Yellow
    $venvArgs = @()
    $venvArgs += $pyInfo.BaseArgs
    $venvArgs += @("-m", "venv", ".venv")
    & $pyInfo.Exe @venvArgs
}

Write-Host "Installing Python dependencies..." -ForegroundColor Gray
& $venvPython -m pip install --upgrade pip --quiet
& $venvPython -m pip install -r (Join-Path $PSScriptRoot "requirements.txt") --quiet

# 3. Initialize .env with detected Windows 10/11 OS profile
$envPath = Join-Path $PSScriptRoot ".env"
if (-not (Test-Path $envPath)) {
    Copy-Item (Join-Path $PSScriptRoot ".env.example") $envPath
    Set-EnvKey -FilePath $envPath -Key "TARGET_OS_PROFILE" -Value $winInfo.Profile
    Write-Host ("Created .env from .env.example (TARGET_OS_PROFILE={0})" -f $winInfo.Profile) -ForegroundColor Green
}

# 4. Automated multi-size AI model provisioning (Ollama + tailored model pack)
if (-not $SkipModels) {
    $modelScript = Join-Path $PSScriptRoot "install_models.ps1"
    if (Test-Path $modelScript) {
        $modelParams = @{
            ModelTier = $ModelTier
            InstallMode = $InstallMode
        }
        if ($SkipOllamaInstall) {
            $modelParams["SkipOllamaInstall"] = $true
        }
        & $modelScript @modelParams
    }
}

# 5. Build React + Tailwind Dashboard when needed
$frontendDir = Join-Path $PSScriptRoot "frontend"
$frontendDist = Join-Path $frontendDir "dist"
if (Test-Path (Join-Path $frontendDir "package.json")) {
    if ($ForceRebuildUI -or -not (Test-Path $frontendDist)) {
        $npmCmd = Get-Command "npm" -ErrorAction SilentlyContinue
        if ($npmCmd) {
            Write-Host "Building React + Tailwind Dashboard..." -ForegroundColor Yellow
            Push-Location $frontendDir
            try {
                & $npmCmd.Source install
                & $npmCmd.Source run build
            } finally {
                Pop-Location
            }
        } else {
            Write-Host "[WARN] npm not found; skipping frontend build. Install Node.js 20+ to rebuild UI." -ForegroundColor Yellow
        }
    }
}

# 6. Launch FastAPI + React console
if (-not $NoServe) {
    Write-Host "Starting Agent-Tasker Dashboard & API at http://127.0.0.1:8000 ..." -ForegroundColor Green
    & $venvPython -m agent_tasker.cli serve
}
} finally {
    Pop-Location
}
