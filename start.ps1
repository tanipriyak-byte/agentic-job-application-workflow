param(
    [switch]$SetupOnly,
    [switch]$NoBrowser,
    [switch]$AppWindow,
    [switch]$NoReload
)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

Write-Host "=== Agentic Job Search & Application Portal ===" -ForegroundColor Cyan

$script:ProjectRoot = $PSScriptRoot

function Get-VenvPython {
    $candidates = @(
        (Join-Path $script:ProjectRoot ".venv\Scripts\python.exe"),
        (Join-Path $script:ProjectRoot ".venv\python.exe"),
        (Join-Path $script:ProjectRoot ".venv/bin/python"),
        (Join-Path $script:ProjectRoot ".venv/bin/python3")
    )
    foreach ($candidate in $candidates) {
        if (Test-Path $candidate) {
            return (Resolve-Path $candidate).Path
        }
    }
    return $null
}

function Get-PythonVersion {
    param([string]$PythonExe)

    if ([string]::IsNullOrWhiteSpace($PythonExe) -or -not (Test-Path $PythonExe)) {
        return $null
    }
    # Ignore Windows Store alias stubs that exit 9009
    if ($PythonExe -like "*\Microsoft\WindowsApps\python*.exe") {
        return $null
    }

    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $verText = & $PythonExe -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')" 2>$null
        if ($LASTEXITCODE -eq 0 -and $verText -match '^\s*(\d+\.\d+)\s*$') {
            return [version]$Matches[1]
        }
    } catch {
        return $null
    } finally {
        $ErrorActionPreference = $prevEap
    }
    return $null
}

function Test-PythonPackages {
    param([string]$PythonExe)

    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $PythonExe -c "import fastapi, uvicorn, pydantic, mcp" 2>$null
        return ($LASTEXITCODE -eq 0)
    } catch {
        return $false
    } finally {
        $ErrorActionPreference = $prevEap
    }
}

function Find-Uv {
    $candidates = New-Object System.Collections.Generic.List[string]
    try {
        $cmd = Get-Command "uv" -ErrorAction SilentlyContinue
        if ($cmd -and $cmd.Source) {
            $candidates.Add($cmd.Source)
        }
    } catch { }
    $known = @(
        (Join-Path $env:USERPROFILE ".local\bin\uv.exe"),
        (Join-Path $env:USERPROFILE ".cargo\bin\uv.exe"),
        (Join-Path $env:LOCALAPPDATA "Programs\uv\uv.exe"),
        (Join-Path $env:USERPROFILE ".local/bin/uv"),
        (Join-Path $env:USERPROFILE ".cargo/bin/uv")
    )
    foreach ($p in $known) {
        if (-not [string]::IsNullOrWhiteSpace($p)) {
            $candidates.Add($p)
        }
    }
    foreach ($p in $candidates) {
        try {
            if (-not [string]::IsNullOrWhiteSpace($p) -and (Test-Path $p)) {
                return $p
            }
        } catch { }
    }
    return $null
}

function Find-CompatiblePython {
    param([version]$MinVersion = [version]"3.11")

    $venvRoot = (Join-Path $script:ProjectRoot ".venv").ToLowerInvariant()
    $candidates = New-Object System.Collections.Generic.List[string]

    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        try {
            $pyLauncher = Get-Command "py" -ErrorAction SilentlyContinue
            if ($pyLauncher) {
                $pyList = & py -0p 2>$null
                if ($LASTEXITCODE -eq 0) {
                    foreach ($line in $pyList) {
                        if ($line -match '([A-Za-z]:\\[^\r\n]+?python\.exe)') {
                            $candidates.Add($Matches[1].Trim())
                        }
                    }
                }
                foreach ($tag in @("-3.15", "-3.14", "-3.13", "-3.12", "-3.11")) {
                    $exe = & py $tag -c "import sys; print(sys.executable)" 2>$null
                    if ($LASTEXITCODE -eq 0 -and $exe) {
                        $candidates.Add($exe.Trim())
                    }
                }
            }
        } catch { }

        foreach ($name in @("python", "python3")) {
            try {
                $cmds = Get-Command $name -All -ErrorAction SilentlyContinue
                foreach ($c in $cmds) {
                    if ($c.Source) {
                        $candidates.Add($c.Source)
                    }
                }
            } catch { }
        }
    } finally {
        $ErrorActionPreference = $prevEap
    }

    $globs = @(
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python3*\python.exe"),
        "C:\Python3*\python.exe",
        (Join-Path $env:ProgramFiles "Python3*\python.exe"),
        (Join-Path ${env:ProgramFiles(x86)} "Python3*\python.exe"),
        (Join-Path $env:USERPROFILE ".pyenv\pyenv-win\versions\*\python.exe"),
        (Join-Path $env:APPDATA "uv\python\*\python.exe"),
        (Join-Path $env:LOCALAPPDATA "uv\python\*\python.exe"),
        (Join-Path $env:USERPROFILE "anaconda3\envs\*\python.exe"),
        (Join-Path $env:USERPROFILE "miniconda3\envs\*\python.exe"),
        (Join-Path $env:USERPROFILE "miniforge3\envs\*\python.exe"),
        "/usr/local/bin/python3*",
        "/opt/homebrew/bin/python3*",
        "/usr/bin/python3*"
    )
    foreach ($g in $globs) {
        if ([string]::IsNullOrWhiteSpace($g)) { continue }
        $items = Get-Item $g -ErrorAction SilentlyContinue
        foreach ($item in $items) {
            if (-not $item.PSIsContainer) {
                $candidates.Add($item.FullName)
            }
        }
    }

    $bestPath = $null
    $bestVer = $null
    $seen = New-Object System.Collections.Generic.HashSet[string]([System.StringComparer]::OrdinalIgnoreCase)

    foreach ($raw in $candidates) {
        try {
            if ([string]::IsNullOrWhiteSpace($raw) -or -not (Test-Path $raw)) { continue }
            $full = (Resolve-Path $raw).Path
            if ($full.ToLowerInvariant().StartsWith($venvRoot)) { continue }
            if (-not $seen.Add($full)) { continue }

            $ver = Get-PythonVersion $full
            if ($ver -and $ver -ge $MinVersion) {
                if (-not $bestVer -or $ver -gt $bestVer) {
                    $bestVer = $ver
                    $bestPath = $full
                }
            }
        } catch { }
    }

    if ($bestPath) {
        return @{ Path = $bestPath; Version = $bestVer }
    }
    return $null
}

function Install-Uv {
    Write-Host "No Python 3.11+ found locally. Bootstrapping uv to provision Python automatically..." -ForegroundColor Yellow
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        if ($env:OS -eq "Windows_NT") {
            try {
                [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
                $installer = Invoke-RestMethod -Uri "https://astral.sh/uv/install.ps1" -TimeoutSec 30
                Invoke-Expression $installer
            } catch {
                $winget = Get-Command "winget" -ErrorAction SilentlyContinue
                if ($winget) {
                    & winget install --id astral-sh.uv --exact --silent --accept-package-agreements --accept-source-agreements
                }
            }
            $localBin = Join-Path $env:USERPROFILE ".local\bin"
            $cargoBin = Join-Path $env:USERPROFILE ".cargo\bin"
            $env:PATH = "$localBin;$cargoBin;$env:PATH"
        } else {
            & sh -c "curl -LsSf https://astral.sh/uv/install.sh | sh"
            $localBin = Join-Path $env:HOME ".local/bin"
            $env:PATH = "${localBin}:$env:PATH"
        }
    } finally {
        $ErrorActionPreference = $prevEap
    }
    return (Find-Uv)
}

function Invoke-Checked {
    param(
        [string]$Exe,
        [string[]]$Arguments,
        [string]$FailureMessage
    )
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $Exe @Arguments
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prevEap
    }
    if ($code -ne 0) {
        throw "$FailureMessage (exit code $code)"
    }
}

function Get-NodeVersion {
    param([string]$NodeExe)
    if ([string]::IsNullOrWhiteSpace($NodeExe) -or -not (Test-Path $NodeExe)) {
        return $null
    }
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $verText = & $NodeExe -p "process.versions.node" 2>$null
        if ($LASTEXITCODE -eq 0 -and $verText -match '^\s*(\d+\.\d+\.\d+)\s*$') {
            return [version]$Matches[1]
        }
    } catch {
        return $null
    } finally {
        $ErrorActionPreference = $prevEap
    }
    return $null
}

function Find-NodeDir {
    param([int]$MinMajor = 18)

    $candidates = New-Object System.Collections.Generic.List[string]
    try {
        $cmd = Get-Command "node" -ErrorAction SilentlyContinue
        if ($cmd -and $cmd.Source) {
            $candidates.Add((Split-Path -Parent $cmd.Source))
        }
    } catch { }

    $knownDirs = @(
        (Join-Path $env:LOCALAPPDATA "Programs\nodejs"),
        (Join-Path $env:ProgramFiles "nodejs"),
        (Join-Path ${env:ProgramFiles(x86)} "nodejs"),
        (Join-Path $env:USERPROFILE ".volta\bin"),
        "/usr/local/bin",
        "/opt/homebrew/bin",
        "/usr/bin"
    )
    foreach ($d in $knownDirs) {
        if (-not [string]::IsNullOrWhiteSpace($d)) {
            $candidates.Add($d)
        }
    }

    $nodeName = if ($env:OS -eq "Windows_NT") { "node.exe" } else { "node" }
    $npxName = if ($env:OS -eq "Windows_NT") { "npx.cmd" } else { "npx" }

    foreach ($dir in $candidates) {
        try {
            if ([string]::IsNullOrWhiteSpace($dir) -or -not (Test-Path $dir)) { continue }
            $nodeExe = Join-Path $dir $nodeName
            $npxExe = Join-Path $dir $npxName
            if (-not (Test-Path $nodeExe) -or -not (Test-Path $npxExe)) { continue }
            $ver = Get-NodeVersion $nodeExe
            if ($ver -and $ver.Major -ge $MinMajor) {
                return (Resolve-Path $dir).Path
            }
        } catch { }
    }
    return $null
}

function Install-NodeLts {
    if ($env:OS -ne "Windows_NT") {
        Write-Host "Note: Node.js 18+ not found. Please install Node.js 18+ so Playwright MCP (@playwright/mcp) can run." -ForegroundColor Yellow
        return $null
    }

    Write-Host "Node.js 18+ not found. Installing portable Node.js LTS safely (user-scoped, SHA256-verified)..." -ForegroundColor Yellow
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

    $arch = if ([Environment]::Is64BitOperatingSystem) {
        if ($env:PROCESSOR_ARCHITECTURE -eq "ARM64") { "arm64" } else { "x64" }
    } else {
        "x86"
    }

    $index = Invoke-RestMethod -Uri "https://nodejs.org/dist/index.json" -TimeoutSec 30
    $lts = $index | Where-Object { $_.lts -and ($_.files -contains "win-$arch-zip") } | Select-Object -First 1
    if (-not $lts) {
        throw "Could not find a Windows LTS Node.js zip release in https://nodejs.org/dist/index.json."
    }

    $verTag = $lts.version
    $zipName = "node-$verTag-win-$arch.zip"
    $zipUrl = "https://nodejs.org/dist/$verTag/$zipName"
    $shaUrl = "https://nodejs.org/dist/$verTag/SHASUMS256.txt"

    $tempRoot = Join-Path $env:TEMP ("nodejs_install_" + [Guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Path $tempRoot -Force | Out-Null
    $zipPath = Join-Path $tempRoot $zipName
    $extractPath = Join-Path $tempRoot "extract"
    $targetDir = Join-Path $env:LOCALAPPDATA "Programs\nodejs"

    try {
        Write-Host "Downloading Node.js $verTag ($arch)..."
        Invoke-WebRequest -Uri $zipUrl -OutFile $zipPath -UseBasicParsing -TimeoutSec 120
        $shasums = Invoke-RestMethod -Uri $shaUrl -TimeoutSec 30
        $expectedLine = ($shasums -split "`n") | Where-Object { $_ -match "\s+$([regex]::Escape($zipName))\s*$" } | Select-Object -First 1
        if (-not $expectedLine -or -not ($expectedLine -match '^([0-9a-fA-F]{64})\s+')) {
            throw "Failed to locate SHA256 checksum for $zipName."
        }
        $expectedHash = $Matches[1].ToLowerInvariant()
        $actualHash = (Get-FileHash -Path $zipPath -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($actualHash -ne $expectedHash) {
            throw "SHA256 verification failed for $zipName (expected $expectedHash, got $actualHash)."
        }

        Expand-Archive -Path $zipPath -DestinationPath $extractPath -Force
        $innerDir = Join-Path $extractPath "node-$verTag-win-$arch"
        if (-not (Test-Path (Join-Path $innerDir "node.exe"))) {
            throw "Extracted Node.js archive did not contain node.exe."
        }

        New-Item -ItemType Directory -Path (Split-Path -Parent $targetDir) -Force | Out-Null
        if (Test-Path $targetDir) {
            Remove-Item -Recurse -Force $targetDir
        }
        Move-Item -Path $innerDir -Destination $targetDir

        # Add to user PATH cleanly if not already present
        try {
            $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
            $parts = @()
            if ($userPath) { $parts = $userPath -split ';' | Where-Object { $_ } }
            if ($parts -notcontains $targetDir) {
                $newUserPath = if ($userPath) { "$userPath;$targetDir" } else { $targetDir }
                [Environment]::SetEnvironmentVariable("Path", $newUserPath, "User")
            }
        } catch {
            # Non-fatal if user registry PATH cannot be updated
        }

        return $targetDir
    } finally {
        Remove-Item -Recurse -Force $tempRoot -ErrorAction SilentlyContinue
    }
}

$minPython = [version]"3.11"
$venvPython = Get-VenvPython
$needsRecreate = $false
$needsInstall = $false

if ($venvPython) {
    $venvVer = Get-PythonVersion $venvPython
    if (-not $venvVer) {
        Write-Host "Existing .venv Python is broken or points to a missing interpreter. Recreating .venv..." -ForegroundColor Yellow
        $needsRecreate = $true
    } elseif ($venvVer -lt $minPython) {
        Write-Host "Existing .venv uses Python $venvVer (3.11+ required). Recreating .venv..." -ForegroundColor Yellow
        $needsRecreate = $true
    } elseif (-not (Test-PythonPackages $venvPython)) {
        Write-Host "Existing .venv is missing required packages. Installing dependencies..." -ForegroundColor Yellow
        $needsInstall = $true
    }
} else {
    $needsRecreate = $true
}

$uvExe = Find-Uv

if ($needsRecreate) {
    if (Test-Path ".venv") {
        Remove-Item -Recurse -Force ".venv"
    }

    $localPython = Find-CompatiblePython -MinVersion $minPython

    if (-not $localPython -and -not $uvExe) {
        $uvExe = Install-Uv
    }

    if ($uvExe) {
        if ($localPython) {
            Write-Host "Creating Python virtual environment with uv ($($localPython.Path), Python $($localPython.Version))..."
            Invoke-Checked -Exe $uvExe -Arguments @("venv", ".venv", "--python", $localPython.Path, "--seed") -FailureMessage "Failed to create .venv with uv"
        } else {
            Write-Host "Creating Python 3.12 virtual environment with uv..."
            Invoke-Checked -Exe $uvExe -Arguments @("venv", ".venv", "--python", "3.12", "--seed") -FailureMessage "Failed to create .venv with uv"
        }
    } elseif ($localPython) {
        Write-Host "Creating Python virtual environment using $($localPython.Path) (Python $($localPython.Version))..."
        Invoke-Checked -Exe $localPython.Path -Arguments @("-m", "venv", ".venv") -FailureMessage "Failed to create .venv"
    } else {
        throw "Could not find Python 3.11+ or uv. Please install Python 3.11+ (https://www.python.org/downloads/) or uv (https://docs.astral.sh/uv/) and re-run start.ps1."
    }

    $venvPython = Get-VenvPython
    if (-not $venvPython -or -not (Get-PythonVersion $venvPython)) {
        throw "Virtual environment creation succeeded, but no working Python executable was found in .venv."
    }
    $needsInstall = $true
}

if ($needsInstall) {
    Write-Host "Installing Python dependencies from requirements.txt..."
    if ($uvExe) {
        Invoke-Checked -Exe $uvExe -Arguments @("pip", "install", "--python", $venvPython, "-r", "requirements.txt") -FailureMessage "Failed to install dependencies with uv"
    } else {
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        & $venvPython -m pip --version 2>$null | Out-Null
        $hasPip = ($LASTEXITCODE -eq 0)
        $ErrorActionPreference = $prevEap
        if (-not $hasPip) {
            Invoke-Checked -Exe $venvPython -Arguments @("-m", "ensurepip", "--upgrade") -FailureMessage "Failed to bootstrap pip in .venv"
        }
        Invoke-Checked -Exe $venvPython -Arguments @("-m", "pip", "install", "-r", "requirements.txt") -FailureMessage "Failed to install dependencies with pip"
    }
}

$nodeDir = Find-NodeDir -MinMajor 18
$nodeJustInstalled = $false
if (-not $nodeDir) {
    $nodeDir = Install-NodeLts
    $nodeJustInstalled = [bool]$nodeDir
}
if ($nodeDir) {
    $pathSep = if ($env:OS -eq "Windows_NT") { ";" } else { ":" }
    $currentParts = @($env:PATH -split [regex]::Escape($pathSep))
    if ($currentParts -notcontains $nodeDir) {
        $env:PATH = "$nodeDir$pathSep$env:PATH"
    }
    if ($nodeJustInstalled) {
        $npxName = if ($env:OS -eq "Windows_NT") { "npx.cmd" } else { "npx" }
        $npxPath = Join-Path $nodeDir $npxName
        if (Test-Path $npxPath) {
            Write-Host "Pre-caching Playwright MCP (@playwright/mcp@latest)..."
            Invoke-Checked -Exe $npxPath -Arguments @("-y", "@playwright/mcp@latest", "--version") -FailureMessage "Failed to cache @playwright/mcp@latest"
        }
    }
}

if ($SetupOnly) {
    $nodeInfo = if ($nodeDir) { " | Node.js ready at: $nodeDir" } else { "" }
    Write-Host "Setup complete. Python environment ready at: $venvPython$nodeInfo" -ForegroundColor Green
    exit 0
}

$cfg = Get-Content "config.json" | ConvertFrom-Json
$provider = if ($cfg.llm -and $cfg.llm.provider) { $cfg.llm.provider } else { "ollama" }

if ($provider -eq "openrouter") {
    Write-Host "LLM Provider: OpenRouter (model '$($cfg.openrouter.model)')." -ForegroundColor Green
} else {
    # Non-blocking Ollama check (never auto-downloads multi-GB models at startup)
    try {
        $resp = Invoke-RestMethod -Uri "$($cfg.ollama.base_url.TrimEnd('/'))/api/tags" -TimeoutSec 3
        $targetModel = $cfg.ollama.model
        $installed = @($resp.models | ForEach-Object { $_.name })
        if ($installed -notcontains $targetModel -and -not ($installed | Where-Object { $_ -like "$targetModel*" })) {
            Write-Host "Note: Ollama is running, but '$targetModel' is not pulled yet." -ForegroundColor Yellow
            Write-Host "You can enter an OpenRouter API key in the portal UI, or run 'ollama pull $targetModel'." -ForegroundColor Yellow
        } else {
            Write-Host "Ollama ready with model '$targetModel'." -ForegroundColor Green
        }
    } catch {
        Write-Host "Note: Ollama is not running on $($cfg.ollama.base_url)." -ForegroundColor Yellow
        Write-Host "You can enter an OpenRouter API key directly in the portal UI, or start Ollama later." -ForegroundColor Yellow
    }
}

$hostAddr = if ($cfg.server -and $cfg.server.host) { $cfg.server.host } else { "127.0.0.1" }
$port = if ($cfg.server -and $cfg.server.port) { $cfg.server.port } else { 8000 }
$browserHost = if ($hostAddr -in @("0.0.0.0", "::")) { "127.0.0.1" } else { $hostAddr }

$portalUrl = "http://${browserHost}:${port}"
Write-Host "Starting portal at http://${hostAddr}:${port} ..." -ForegroundColor Cyan

$browserJob = $null
if (-not $NoBrowser) {
    $browserJob = Start-Job -ScriptBlock {
        param($TargetHost, $TargetPort, $TargetUrl, $UseAppWindow, $IsWin, $IsMac, $IsLin)
        $ready = $false
        for ($i = 0; $i -lt 150; $i++) {
            $client = $null
            try {
                $client = New-Object System.Net.Sockets.TcpClient
                $async = $client.BeginConnect($TargetHost, [int]$TargetPort, $null, $null)
                if ($async.AsyncWaitHandle.WaitOne(200, $false) -and $client.Connected) {
                    $client.EndConnect($async)
                    $ready = $true
                    break
                }
            } catch {
            } finally {
                if ($client) { $client.Dispose() }
            }
            Start-Sleep -Milliseconds 200
        }
        if (-not $ready) { return }

        try {
            if ($IsLin) {
                Start-Process "xdg-open" -ArgumentList $TargetUrl | Out-Null
            } elseif ($IsMac) {
                Start-Process "open" -ArgumentList $TargetUrl | Out-Null
            } elseif ($UseAppWindow -and $IsWin) {
                $appBrowsers = @(
                    (Join-Path $env:ProgramFiles "Google\Chrome\Application\chrome.exe"),
                    (Join-Path ${env:ProgramFiles(x86)} "Google\Chrome\Application\chrome.exe"),
                    (Join-Path $env:LOCALAPPDATA "Google\Chrome\Application\chrome.exe"),
                    (Join-Path ${env:ProgramFiles(x86)} "Microsoft\Edge\Application\msedge.exe"),
                    (Join-Path $env:ProgramFiles "Microsoft\Edge\Application\msedge.exe")
                )
                $exe = $appBrowsers | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
                if ($exe) {
                    Start-Process -FilePath $exe -ArgumentList "--app=$TargetUrl" | Out-Null
                } else {
                    Start-Process $TargetUrl | Out-Null
                }
            } else {
                Start-Process $TargetUrl | Out-Null
            }
        } catch {
            # Non-fatal in headless sessions
        }
    } -ArgumentList $browserHost, $port, $portalUrl, [bool]$AppWindow, ($env:OS -eq "Windows_NT"), [bool]$IsMacOS, [bool]$IsLinux
}

try {
    if ($NoReload) {
        & $venvPython -m uvicorn app.main:app --host $hostAddr --port $port
    } else {
        & $venvPython -m uvicorn app.main:app --host $hostAddr --port $port --reload --reload-dir app --reload-dir mcp_servers
    }
} finally {
    if ($browserJob) {
        Stop-Job $browserJob -ErrorAction SilentlyContinue
        Remove-Job $browserJob -Force -ErrorAction SilentlyContinue
    }
}
