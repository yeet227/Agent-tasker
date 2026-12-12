# ==============================================================================
# Agent-Tasker Automated Multi-Size AI Model Provisioner (Windows 10 & 11)
# Compatible with Windows PowerShell 5.1+ and PowerShell 7+.
# ==============================================================================
param(
    [ValidateSet("auto", "ultra_light", "laptop", "desktop", "workstation", "enthusiast", "all_sizes")]
    [string]$ModelTier = "auto",
    [ValidateSet("pack", "primary_only")]
    [string]$InstallMode = "pack",
    [switch]$SkipOllamaInstall,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"

# Ensure TLS 1.2 on Windows 10 PowerShell 5.1 for HTTPS downloads
try {
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
} catch {
    # Ignore on platforms where SecurityProtocol is managed by OS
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

function Get-WindowsEditionInfo {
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
    $edition = "Windows 10"
    if ($build -ge 22000) {
        $edition = "Windows 11"
    }
    return @{
        Edition = $edition
        Build = $build
        IsWin10 = ($build -lt 22000)
        IsWin11 = ($build -ge 22000)
    }
}

function Get-HardwareProfile {
    $ramGb = 8.0
    $cpuCores = [Environment]::ProcessorCount
    $isLaptop = $false
    $gpuName = "Integrated / CPU"
    $vramGb = 0.0
    $diskFreeGb = 50.0

    try {
        $cs = Get-CimInstance -ClassName Win32_ComputerSystem -ErrorAction Stop
        if ($cs -and $cs.TotalPhysicalMemory) {
            $ramGb = [math]::Round(($cs.TotalPhysicalMemory / 1GB), 2)
        }
    } catch {
        # Fallback left at 8.0 GB
    }

    try {
        $enc = Get-CimInstance -ClassName Win32_SystemEnclosure -ErrorAction Stop
        $laptopTypes = @(8, 9, 10, 11, 12, 14, 18, 21, 30, 31, 32)
        if ($enc -and $enc.ChassisTypes) {
            foreach ($ct in $enc.ChassisTypes) {
                if ($laptopTypes -contains [int]$ct) {
                    $isLaptop = $true
                    break
                }
            }
        }
    } catch {
        # Ignore enclosure detection error
    }

    try {
        $sysDrive = $env:SystemDrive
        if (-not $sysDrive) { $sysDrive = "C:" }
        $driveLetter = $sysDrive.TrimEnd(":")
        $psDrive = Get-PSDrive -Name $driveLetter -ErrorAction Stop
        if ($psDrive -and $psDrive.Free) {
            $diskFreeGb = [math]::Round(($psDrive.Free / 1GB), 2)
        }
    } catch {
        # Ignore disk probe error
    }

    # Prefer nvidia-smi for exact discrete GPU VRAM across all adapters
    $nvidiaSmi = Get-Command "nvidia-smi" -ErrorAction SilentlyContinue
    if ($nvidiaSmi) {
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            $nvOut = & $nvidiaSmi.Source --query-gpu=name,memory.total --format=csv,noheader,nounits 2>$null
            if ($LASTEXITCODE -eq 0 -and $nvOut) {
                foreach ($rawLine in $nvOut) {
                    $lineStr = $rawLine.ToString().Trim()
                    if (-not $lineStr) { continue }
                    $parts = $lineStr.Split(",")
                    if ($parts.Count -ge 2) {
                        $candGb = [math]::Round(([double]$parts[1].Trim() / 1024.0), 2)
                        if ($candGb -ge $vramGb) {
                            $vramGb = $candGb
                            $gpuName = $parts[0].Trim()
                        }
                    }
                }
            }
        } catch {
            # Fallback to registry/CIM below
        } finally {
            $ErrorActionPreference = $prevEap
        }
    }

    if ($vramGb -le 0) {
        try {
            $regItems = Get-ItemProperty "HKLM:\SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}\0*" -ErrorAction SilentlyContinue
            foreach ($r in $regItems) {
                try {
                    $bytes = 0.0
                    $rawVal = $null
                    if ($null -ne $r."HardwareInformation.qwMemorySize") {
                        $rawVal = $r."HardwareInformation.qwMemorySize"
                    } elseif ($null -ne $r."HardwareInformation.MemorySize") {
                        $rawVal = $r."HardwareInformation.MemorySize"
                    }
                    if ($null -ne $rawVal) {
                        if ($rawVal -is [byte[]]) {
                            if ($rawVal.Length -ge 8) {
                                $bytes = [double][System.BitConverter]::ToUInt64($rawVal, 0)
                            } elseif ($rawVal.Length -ge 4) {
                                $bytes = [double][System.BitConverter]::ToUInt32($rawVal, 0)
                            }
                        } else {
                            $bytes = [double]$rawVal
                        }
                    }
                    $gb = [math]::Round(($bytes / 1GB), 2)
                    if ($gb -gt $vramGb) {
                        $vramGb = $gb
                        if ($r.DriverDesc) {
                            $gpuName = $r.DriverDesc.ToString()
                        }
                    }
                } catch {
                    continue
                }
            }
        } catch {
            # Fallback to Win32_VideoController
        }
    }

    if ($vramGb -le 0) {
        try {
            $vc = Get-CimInstance -ClassName Win32_VideoController -ErrorAction SilentlyContinue | Sort-Object AdapterRAM -Descending | Select-Object -First 1
            if ($vc) {
                $gpuName = $vc.Name
                if ($vc.AdapterRAM) {
                    $vramGb = [math]::Round(([double]$vc.AdapterRAM / 1GB), 2)
                }
            }
        } catch {
            # Ignore
        }
    }

    return @{
        RamGb = $ramGb
        CpuCores = $cpuCores
        IsLaptop = $isLaptop
        GpuName = $gpuName
        VramGb = $vramGb
        DiskFreeGb = $diskFreeGb
    }
}

function Resolve-OllamaExecutable {
    $cmd = Get-Command "ollama" -ErrorAction SilentlyContinue
    if ($cmd -and $cmd.Source) {
        return $cmd.Source
    }
    $candidates = @("C:\Program Files\Ollama\ollama.exe")
    if ($env:LOCALAPPDATA) {
        $candidates = @((Join-Path $env:LOCALAPPDATA "Programs\Ollama\ollama.exe")) + $candidates
    }
    foreach ($c in $candidates) {
        if ($c -and (Test-Path $c)) {
            return $c
        }
    }
    return $null
}

function Refresh-SessionPath {
    $parts = @()
    if ($env:LOCALAPPDATA) {
        $localOllama = Join-Path $env:LOCALAPPDATA "Programs\Ollama"
        if (Test-Path $localOllama) { $parts += $localOllama }
    }
    if (Test-Path "C:\Program Files\Ollama") {
        $parts += "C:\Program Files\Ollama"
    }
    $machinePath = [System.Environment]::GetEnvironmentVariable("Path", "Machine")
    $userPath = [System.Environment]::GetEnvironmentVariable("Path", "User")
    if ($machinePath) { $parts += $machinePath.Split(";") }
    if ($userPath) { $parts += $userPath.Split(";") }
    if ($env:Path) { $parts += $env:Path.Split(";") }
    $seen = @{}
    $unique = @()
    foreach ($p in $parts) {
        $trimmed = [string]$p
        $trimmed = $trimmed.Trim()
        if ($trimmed) {
            $key = $trimmed.ToLowerInvariant()
            if (-not $seen.ContainsKey($key)) {
                $seen[$key] = $true
                $unique += $trimmed
            }
        }
    }
    $env:Path = ($unique -join ";")
}

function Install-OllamaIfNeeded {
    $exe = Resolve-OllamaExecutable
    if ($exe) {
        $dir = Split-Path -Parent $exe
        if ($dir -and ($env:Path -notlike "*$dir*")) {
            $env:Path = "$dir;$env:Path"
        }
        return $exe
    }
    if ($SkipOllamaInstall) {
        Write-Host "[WARN] Ollama not found and -SkipOllamaInstall specified." -ForegroundColor Yellow
        return $null
    }
    if ($DryRun) {
        Write-Host "[DRY-RUN] Would install Ollama automatically via winget / choco / OllamaSetup.exe." -ForegroundColor Yellow
        return "ollama"
    }

    Write-Host "Ollama not detected. Installing Ollama locally..." -ForegroundColor Yellow
    $installed = $false

    $winget = Get-Command "winget" -ErrorAction SilentlyContinue
    if ($winget) {
        Write-Host "Attempting install via winget (Ollama.Ollama)..." -ForegroundColor Gray
        $wCode = Invoke-NativeCommand -FilePath $winget.Source -Arguments @("install", "--id", "Ollama.Ollama", "-e", "--silent", "--accept-package-agreements", "--accept-source-agreements")
        Refresh-SessionPath
        if ($wCode -eq 0 -or (Resolve-OllamaExecutable)) {
            $installed = $true
        }
    }

    if (-not $installed) {
        $choco = Get-Command "choco" -ErrorAction SilentlyContinue
        if ($choco) {
            Write-Host "Attempting install via Chocolatey (ollama)..." -ForegroundColor Gray
            $cCode = Invoke-NativeCommand -FilePath $choco.Source -Arguments @("install", "ollama", "-y")
            Refresh-SessionPath
            if ($cCode -eq 0 -or (Resolve-OllamaExecutable)) {
                $installed = $true
            }
        }
    }

    if (-not $installed) {
        $tempDir = if ($env:TEMP) { $env:TEMP } else { [System.IO.Path]::GetTempPath() }
        $setupPath = Join-Path $tempDir "OllamaSetup.exe"
        Write-Host "Downloading official OllamaSetup.exe (works on Windows 10 & 11)..." -ForegroundColor Gray
        try {
            Invoke-WebRequest -Uri "https://ollama.com/download/OllamaSetup.exe" -OutFile $setupPath -UseBasicParsing
            $proc = Start-Process -FilePath $setupPath -ArgumentList "/VERYSILENT", "/NORESTART" -Wait -PassThru
            for ($w = 0; $w -lt 10; $w++) {
                Refresh-SessionPath
                if (Resolve-OllamaExecutable) {
                    $installed = $true
                    break
                }
                Start-Sleep -Seconds 1
            }
            if ($proc.ExitCode -eq 0 -and (Resolve-OllamaExecutable)) {
                $installed = $true
            }
        } catch {
            Write-Host ("[WARN] Failed to download/install OllamaSetup.exe: {0}" -f $_.Exception.Message) -ForegroundColor Yellow
        } finally {
            if (Test-Path $setupPath) {
                Remove-Item -Path $setupPath -Force -ErrorAction SilentlyContinue
            }
        }
    }

    Refresh-SessionPath
    $exe = Resolve-OllamaExecutable
    if (-not $exe) {
        Write-Host "[WARN] Ollama binary still not found on PATH after install attempt. Install from https://ollama.com/download if needed." -ForegroundColor Yellow
    } else {
        $dir = Split-Path -Parent $exe
        if ($dir -and ($env:Path -notlike "*$dir*")) {
            $env:Path = "$dir;$env:Path"
        }
        Write-Host "Ollama installed at: $exe" -ForegroundColor Green
    }
    return $exe
}

function Test-OllamaEndpoint {
    try {
        $resp = Invoke-WebRequest -Uri "http://127.0.0.1:11434/api/tags" -UseBasicParsing -TimeoutSec 2
        if ($resp.StatusCode -eq 200) {
            return $true
        }
    } catch {
        return $false
    }
    return $false
}

function Ensure-OllamaRunning {
    param([string]$OllamaExe)
    if ($DryRun) {
        return $true
    }
    if (Test-OllamaEndpoint) {
        return $true
    }
    # Allow tray app spawned by installer a moment to bind port 11434 before spawning serve
    Start-Sleep -Seconds 2
    if (Test-OllamaEndpoint) {
        return $true
    }

    if (-not $OllamaExe -or -not (Test-Path $OllamaExe)) {
        return $false
    }

    Write-Host "Starting Ollama background daemon..." -ForegroundColor Gray
    Start-Process -FilePath $OllamaExe -ArgumentList "serve" -WindowStyle Hidden
    for ($i = 0; $i -lt 25; $i++) {
        Start-Sleep -Seconds 1
        if (Test-OllamaEndpoint) {
            Write-Host "Ollama daemon is ready on http://127.0.0.1:11434" -ForegroundColor Green
            return $true
        }
    }
    Write-Host "[WARN] Timed out waiting for Ollama API on http://127.0.0.1:11434. Open the Ollama app or run 'ollama serve' before downloading models." -ForegroundColor Yellow
    return $false
}

function Get-RecommendedModelsFallback {
    param($Hw, [string]$Tier, [string]$Mode)
    $resolved = $Tier
    if ($resolved -eq "auto") {
        if ($Hw.VramGb -ge 22 -or ($Hw.RamGb -ge 60 -and $Hw.VramGb -ge 16)) {
            $resolved = "enthusiast"
        } elseif ($Hw.VramGb -ge 14 -or ($Hw.RamGb -ge 32 -and $Hw.VramGb -ge 10) -or $Hw.RamGb -ge 48) {
            $resolved = "workstation"
        } elseif ($Hw.VramGb -ge 7 -or ($Hw.RamGb -ge 24 -and -not $Hw.IsLaptop) -or $Hw.RamGb -ge 32) {
            $resolved = "desktop"
        } elseif ($Hw.RamGb -ge 7.5) {
            $resolved = "laptop"
        } else {
            $resolved = "ultra_light"
        }
    }

    $models = @("llama3.2:3b", "qwen2.5:1.5b")
    switch ($resolved) {
        "ultra_light" { $models = @("qwen2.5:1.5b", "llama3.2:1b") }
        "laptop"      { $models = @("llama3.2:3b", "qwen2.5:1.5b", "phi3:mini") }
        "desktop"     { $models = @("llama3.1:8b", "llama3.2:3b", "qwen2.5:7b") }
        "workstation" { $models = @("qwen2.5:14b", "llama3.1:8b", "qwen2.5-coder:14b", "llama3.2:3b") }
        "enthusiast"  { $models = @("qwen2.5:32b", "qwen2.5:14b", "llama3.1:8b", "llama3.2:3b") }
        "all_sizes"   { $models = @("llama3.2:3b", "qwen2.5:1.5b", "llama3.1:8b", "qwen2.5:14b") }
    }
    if ($Mode -eq "primary_only") {
        return @($models[0])
    }
    return $models
}

Push-Location $PSScriptRoot
try {
$osInfo = Get-WindowsEditionInfo
$hw = Get-HardwareProfile
$formFactor = "Desktop"
if ($hw.IsLaptop) { $formFactor = "Laptop" }

Write-Host "=== Agent-Tasker Multi-Size AI Model Provisioner ===" -ForegroundColor Cyan
Write-Host ("OS: {0} (Build {1}) | Form Factor: {2} | CPU: {3} threads | RAM: {4} GB | GPU: {5} ({6} GB VRAM) | Free Disk: {7} GB" -f $osInfo.Edition, $osInfo.Build, $formFactor, $hw.CpuCores, $hw.RamGb, $hw.GpuName, $hw.VramGb, $hw.DiskFreeGb) -ForegroundColor Gray

$ollamaExe = Install-OllamaIfNeeded
$daemonUp = Ensure-OllamaRunning -OllamaExe $ollamaExe

$venvPython = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (Test-Path $venvPython) {
    $cliArgs = @("-m", "agent_tasker.cli", "models", "auto-install", "--tier", $ModelTier, "--mode", $InstallMode)
    if ($DryRun) {
        $cliArgs += "--dry-run"
    }
    $cliExit = Invoke-NativeCommand -FilePath $venvPython -Arguments $cliArgs
    if ($cliExit -ne 0) {
        Write-Host ("[WARN] Python model provisioner exited with code {0}." -f $cliExit) -ForegroundColor Yellow
    }
} else {
    $fallbackModels = Get-RecommendedModelsFallback -Hw $hw -Tier $ModelTier -Mode $InstallMode
    Write-Host ("Fallback direct model pull plan: {0}" -f ($fallbackModels -join ", ")) -ForegroundColor Yellow
    foreach ($m in $fallbackModels) {
        if ($DryRun) {
            Write-Host "[DRY-RUN] ollama pull $m" -ForegroundColor Gray
        } elseif ($ollamaExe -and $daemonUp) {
            Write-Host "Pulling $m ..." -ForegroundColor Cyan
            $pullExit = Invoke-NativeCommand -FilePath $ollamaExe -Arguments @("pull", $m)
            if ($pullExit -ne 0) {
                Write-Host ("[WARN] ollama pull {0} exited with code {1}." -f $m, $pullExit) -ForegroundColor Yellow
            }
        }
    }
}
} finally {
    Pop-Location
}
