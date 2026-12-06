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

function Invoke-NativeCommand {
    param(
        [Parameter(Mandatory = $true)][string]$FilePath,
        [string[]]$Arguments = @()
    )
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $FilePath @Arguments
        return $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prevEap
    }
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
    if ($env:LOCALAPPDATA) {
        $candidates += @{ Cmd = (Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe"); Args = @() }
        $candidates += @{ Cmd = (Join-Path $env:LOCALAPPDATA "Programs\Python\Python311\python.exe"); Args = @() }
    }
    $candidates += @{ Cmd = "C:\Program Files\Python312\python.exe"; Args = @() }
    $candidates += @{ Cmd = "C:\Program Files\Python311\python.exe"; Args = @() }

    foreach ($cand in $candidates) {
        $exePath = $null
        if (Test-Path $cand.Cmd) {
            $exePath = $cand.Cmd
        } else {
            $found = Get-Command $cand.Cmd -ErrorAction SilentlyContinue
            if ($found -and $found.Source) {
                $exePath = $found.Source
            }
        }
        if (-not $exePath) { continue }
        if ($exePath -like "*\Microsoft\WindowsApps\*") {
            continue
        }
        try {
            $checkArgs = @()
            $checkArgs += $cand.Args
            $checkArgs += @("-c", "import sys; print('{0}.{1}'.format(sys.version_info[0], sys.version_info[1])); sys.exit(0 if sys.version_info >= (3, 11) else 1)")
            $prevEap = $ErrorActionPreference
            $ErrorActionPreference = "Continue"
            try {
                $verOut = & $exePath @checkArgs 2>$null
                $exitCode = $LASTEXITCODE
            } finally {
                $ErrorActionPreference = $prevEap
            }
            if ($exitCode -eq 0) {
                return @{
                    Exe = $exePath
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
    $targetPath = $FilePath
    if (-not [System.IO.Path]::IsPathRooted($targetPath)) {
        $targetPath = Join-Path (Get-Location).Path $targetPath
    }
    $lines = Get-Content -Path $targetPath
    if ($null -eq $lines) {
        $lines = @()
    }
    $escapedKey = [regex]::Escape($Key)
    $updated = $false
    $out = @()
    foreach ($line in $lines) {
        if ($line -match "^\s*$escapedKey=") {
            $out += "$Key=$Value"
            $updated = $true
        } else {
            $out += $line
        }
    }
    if (-not $updated) {
        $out += "$Key=$Value"
    }
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    $tmpPath = "$targetPath.tmp"
    [System.IO.File]::WriteAllLines($tmpPath, [string[]]$out, $utf8NoBom)
    Move-Item -Path $tmpPath -Destination $targetPath -Force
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
        [void](Invoke-NativeCommand -FilePath $winget.Source -Arguments @("install", "--id", "Python.Python.3.12", "-e", "--silent", "--accept-package-agreements", "--accept-source-agreements"))
    } else {
        $choco = Get-Command "choco" -ErrorAction SilentlyContinue
        if ($choco) {
            [void](Invoke-NativeCommand -FilePath $choco.Source -Arguments @("install", "python312", "-y"))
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
    $venvExit = Invoke-NativeCommand -FilePath $pyInfo.Exe -Arguments $venvArgs
    if ($venvExit -ne 0 -or -not (Test-Path $venvPython)) {
        Write-Host "[ERROR] Failed to create .venv virtual environment (exit $venvExit)." -ForegroundColor Red
        exit 1
    }
}

Write-Host "Installing Python dependencies..." -ForegroundColor Gray
$pipUp = Invoke-NativeCommand -FilePath $venvPython -Arguments @("-m", "pip", "install", "--upgrade", "pip", "--quiet")
if ($pipUp -ne 0) {
    Write-Host "[WARN] Could not upgrade pip (continuing with bundled pip)." -ForegroundColor Yellow
}
$reqPath = Join-Path $PSScriptRoot "requirements.txt"
$pipReq = Invoke-NativeCommand -FilePath $venvPython -Arguments @("-m", "pip", "install", "-r", $reqPath, "--quiet")
if ($pipReq -ne 0) {
    Write-Host "[ERROR] Failed to install required Python packages from requirements.txt (exit $pipReq)." -ForegroundColor Red
    exit 1
}

# Ensure agent_tasker package is importable inside .venv regardless of working directory
$sitePackages = Join-Path $PSScriptRoot ".venv\Lib\site-packages"
if (Test-Path $sitePackages) {
    $pthFile = Join-Path $sitePackages "agent_tasker.pth"
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllLines($pthFile, @($PSScriptRoot), $utf8NoBom)
}

# 3. Initialize .env with detected Windows 10/11 OS profile
$envPath = Join-Path $PSScriptRoot ".env"
$envExample = Join-Path $PSScriptRoot ".env.example"
if (-not (Test-Path $envPath)) {
    if (Test-Path $envExample) {
        Copy-Item $envExample $envPath
        Set-EnvKey -FilePath $envPath -Key "TARGET_OS_PROFILE" -Value $winInfo.Profile
        Write-Host ("Created .env from .env.example (TARGET_OS_PROFILE={0})" -f $winInfo.Profile) -ForegroundColor Green
    } else {
        Write-Host "[WARN] .env.example missing; using default runtime settings." -ForegroundColor Yellow
    }
}

# 4. Automated multi-size AI model provisioning (Ollama + tailored model pack)
if (-not $SkipModels) {
    $modelScript = Join-Path $PSScriptRoot "install_models.ps1"
    if (Test-Path $modelScript) {
        try {
            $modelParams = @{
                ModelTier = $ModelTier
                InstallMode = $InstallMode
            }
            if ($SkipOllamaInstall) {
                $modelParams["SkipOllamaInstall"] = $true
            }
            & $modelScript @modelParams
        } catch {
            Write-Host ("[WARN] Model provisioning encountered an error: {0}" -f $_.Exception.Message) -ForegroundColor Yellow
        }
    }
}

# 5. Build React + Tailwind Dashboard when needed
$frontendDir = Join-Path $PSScriptRoot "frontend"
$frontendDist = Join-Path $frontendDir "dist"
$frontendIndex = Join-Path $frontendDist "index.html"
if (Test-Path (Join-Path $frontendDir "package.json")) {
    if ($ForceRebuildUI -or -not (Test-Path $frontendIndex)) {
        $npmCmd = Get-Command "npm.cmd" -ErrorAction SilentlyContinue
        if (-not $npmCmd) {
            $npmCmd = Get-Command "npm" -ErrorAction SilentlyContinue
        }
        if ($npmCmd) {
            Write-Host "Building React + Tailwind Dashboard..." -ForegroundColor Yellow
            Push-Location $frontendDir
            try {
                $npmInstExit = Invoke-NativeCommand -FilePath $npmCmd.Source -Arguments @("install")
                if ($npmInstExit -ne 0) {
                    Write-Host ("[WARN] npm install exited with code {0}." -f $npmInstExit) -ForegroundColor Yellow
                } else {
                    $npmBuildExit = Invoke-NativeCommand -FilePath $npmCmd.Source -Arguments @("run", "build")
                    if ($npmBuildExit -ne 0) {
                        Write-Host ("[WARN] npm run build exited with code {0}." -f $npmBuildExit) -ForegroundColor Yellow
                    }
                }
            } finally {
                Pop-Location
            }
        } else {
            Write-Host "[WARN] npm not found; skipping frontend build. Install Node.js 20+ to rebuild UI." -ForegroundColor Yellow
        }
    }
}

# 6. Launch FastAPI + React console safely without crashing on stderr INFO logs
if (-not $NoServe) {
    Write-Host "Starting Agent-Tasker Dashboard & API at http://127.0.0.1:8000 ..." -ForegroundColor Green
    $serveExit = Invoke-NativeCommand -FilePath $venvPython -Arguments @("-m", "agent_tasker.cli", "serve")
    if ($serveExit -ne 0) {
        Write-Host ("[ERROR] Agent-Tasker server exited with code {0}." -f $serveExit) -ForegroundColor Red
        exit $serveExit
    }
}
} finally {
    Pop-Location
}
