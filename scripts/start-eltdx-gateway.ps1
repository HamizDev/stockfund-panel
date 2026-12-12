# Optional, separately installed ELTDX personal research gateway.
param(
    [string]$GatewayVenv,
    [ValidateRange(1024, 65535)][int]$Port = 3022,
    [ValidateRange(1, 120)][int]$StartupTimeoutSeconds = 45,
    [switch]$Stop,
    [switch]$WhatIf
)
$ErrorActionPreference = 'Stop'
$project = Split-Path -Parent $PSScriptRoot
if (-not $GatewayVenv) {
    $preferredVenv = Join-Path $project '.eltdx-gateway-venv'
    $GatewayVenv = if (Test-Path -LiteralPath (Join-Path $preferredVenv 'Scripts\python.exe') -PathType Leaf) {
        $preferredVenv
    } else {
        Join-Path $project '.eltdx-venv'
    }
}
$executable = Join-Path $GatewayVenv 'Scripts\python.exe'
$runner = Join-Path $PSScriptRoot 'eltdx_gateway_runner.py'
$runtime = Join-Path $project 'local-runtime\eltdx'
if (-not $Stop -and -not (Test-Path -LiteralPath $executable -PathType Leaf)) {
    throw 'Install eltdx[http]==3.3.8 in .eltdx-gateway-venv first. See docs/eltdx-gateway.md.'
}
if (-not $Stop -and -not (Test-Path -LiteralPath $runner -PathType Leaf)) {
    throw 'The bounded ELTDX log runner is missing.'
}
if (-not $Stop) {
    $gatewayVersion = & $executable -I -B -c "from importlib.metadata import version; print(version('eltdx'))" 2>$null
    if ($LASTEXITCODE -ne 0 -or $gatewayVersion -notin @('3.3.8', '3.2.2')) {
        throw 'The selected ELTDX environment must contain version 3.3.8 or 3.2.2.'
    }
}

$processPattern = '(?:^|\s)(?:"{0}"|{0})\s+--log-dir\s+(?:"{1}"|{1})\s+--port\s+{2}(?=\s|$)' -f `
    [regex]::Escape($runner), [regex]::Escape($runtime), $Port

function Get-GatewayRelays {
    @(Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object {
        $_.CommandLine -match $processPattern
    })
}

function Stop-GatewayRelays([object[]]$Relays) {
    # A Windows venv may add a Python shim above the real supervisor. Stop
    # the supervisor first so its job closes before the shim is removed.
    $parentIds = @($Relays.ParentProcessId)
    $ordered = $Relays | Sort-Object { $_.ProcessId -in $parentIds }
    foreach ($relay in $ordered) {
        $current = Get-CimInstance Win32_Process -Filter "ProcessId=$($relay.ProcessId)" -ErrorAction SilentlyContinue
        if ($current -and $current.CreationDate -eq $relay.CreationDate -and
            $current.Name -eq 'python.exe' -and $current.CommandLine -match $processPattern) {
            Stop-Process -Id $current.ProcessId -ErrorAction Stop
            Wait-Process -Id $current.ProcessId -Timeout 5 -ErrorAction SilentlyContinue
        }
    }
}

Add-Type -AssemblyName System.Net.Http
$handler = New-Object System.Net.Http.HttpClientHandler
$handler.UseProxy = $false
$http = New-Object System.Net.Http.HttpClient($handler)
$http.Timeout = [TimeSpan]::FromSeconds(2)
function Get-EltdxHealthVersion {
    try {
        $response = $http.GetAsync("http://127.0.0.1:$Port/health").GetAwaiter().GetResult()
        try {
            if (-not $response.IsSuccessStatusCode) { return }
            $body = $response.Content.ReadAsStringAsync().GetAwaiter().GetResult() | ConvertFrom-Json
            if ($body.ok -eq $true -and $body.service -eq 'eltdx' -and $body.version -is [string]) {
                return $body.version
            }
        } finally { $response.Dispose() }
    } catch { return }
}

function Get-GatewayDiagnosticLogPath([string]$Name) {
    $path = Join-Path $runtime $Name
    $parent = [IO.Path]::GetFullPath((Split-Path -Parent $path)).TrimEnd('\')
    $expectedParent = [IO.Path]::GetFullPath($runtime).TrimEnd('\')
    if ($parent -ine $expectedParent) { throw 'Gateway diagnostic logs must stay in local-runtime/eltdx.' }
    $existing = Get-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue
    if ($existing -and ($existing.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "Refusing to rotate a reparse-point diagnostic log: $Name"
    }
    return $path
}

function Limit-GatewayDiagnosticFile([string]$Path, [long]$MaximumBytes) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return }
    $stream = [IO.File]::Open($Path, [IO.FileMode]::Open, [IO.FileAccess]::ReadWrite, [IO.FileShare]::Read)
    try {
        if ($stream.Length -le $MaximumBytes) { return }
        $stream.Seek(-$MaximumBytes, [IO.SeekOrigin]::End) | Out-Null
        $tail = [byte[]]::new([int]$MaximumBytes)
        $read = 0
        while ($read -lt $tail.Length) {
            $count = $stream.Read($tail, $read, $tail.Length - $read)
            if ($count -eq 0) { break }
            $read += $count
        }
        $stream.Position = 0
        $stream.Write($tail, 0, $read)
        $stream.SetLength($read)
    } finally { $stream.Dispose() }
}

function Prepare-GatewayLauncherLogs {
    $maximumBytes = 256KB
    foreach ($suffix in @('out', 'err')) {
        $active = Get-GatewayDiagnosticLogPath "gateway-$Port.launcher.$suffix.log"
        $first = Get-GatewayDiagnosticLogPath "gateway-$Port.launcher.$suffix.log.1"
        $second = Get-GatewayDiagnosticLogPath "gateway-$Port.launcher.$suffix.log.2"
        foreach ($path in @($active, $first, $second)) {
            Limit-GatewayDiagnosticFile $path $maximumBytes
        }
        if (Test-Path -LiteralPath $second -PathType Leaf) { Remove-Item -LiteralPath $second }
        if (Test-Path -LiteralPath $first -PathType Leaf) { Move-Item -LiteralPath $first -Destination $second }
        if (Test-Path -LiteralPath $active -PathType Leaf) { Move-Item -LiteralPath $active -Destination $first }
    }
}

$launchMutex = [System.Threading.Mutex]::new($false, "Local\StockfundPanelEltdx$Port")
$hasLock = $false
try {
    try { $hasLock = $launchMutex.WaitOne(0) }
    catch [System.Threading.AbandonedMutexException] { $hasLock = $true }
    if (-not $hasLock) { throw "Another ELTDX start/stop is already in progress for $Port." }
    $relays = @(Get-GatewayRelays)
    if ($Stop) {
        if ($relays.Count -eq 0) {
            Write-Output "No managed ELTDX supervisor on $Port. Manually started and legacy gateways are left running."
            return
        }
        if ($WhatIf) {
            Write-Output "Would stop matching local ELTDX supervisors on $Port (PIDs: $($relays.ProcessId -join ', '))."
            return
        }
        Stop-GatewayRelays $relays
        if (@(Get-GatewayRelays).Count -gt 0) { throw "An ELTDX supervisor on $Port is still running." }
        $pidFile = Get-GatewayDiagnosticLogPath "gateway-$Port.pid"
        if ((Test-Path -LiteralPath $pidFile -PathType Leaf) -and
            (Get-Content -LiteralPath $pidFile -Raw).Trim() -in @($relays.ProcessId | ForEach-Object { "$_" })) {
            Remove-Item -LiteralPath $pidFile
        }
        Write-Output "Local ELTDX supervisor on $Port stopped (or was already stopped)."
        return
    }
    if ($WhatIf) { throw '-WhatIf is supported only with -Stop.' }

    $listeners = @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
    if ($listeners.Count -gt 0) {
        $runningVersion = Get-EltdxHealthVersion
        if ($runningVersion -eq $gatewayVersion) {
            if ($relays.Count -eq 0) {
                Write-Warning "This gateway is unmanaged. Stop the original process and run this script again to enable bounded logs and the RPC serialization fix."
            }
            Write-Output "ELTDX $gatewayVersion research gateway is already running on 127.0.0.1:$Port."
            return
        }
        if ($runningVersion) {
            throw "Port $Port has an ELTDX gateway with a different version. Stop the existing local gateway before switching environments."
        }
        if ($relays.Count -eq 0) { throw "Port $Port belongs to a different or incompatible service; no process was stopped." }
    }
    $gatewayProcess = $null
    if ($relays.Count -eq 0) {
        New-Item -ItemType Directory -Path $runtime -Force | Out-Null
        Prepare-GatewayLauncherLogs
        $runnerArgument = '"{0}"' -f $runner
        $runtimeArgument = '"{0}"' -f $runtime
        $launcherOut = Get-GatewayDiagnosticLogPath "gateway-$Port.launcher.out.log"
        $launcherErr = Get-GatewayDiagnosticLogPath "gateway-$Port.launcher.err.log"
        $pidFile = Get-GatewayDiagnosticLogPath "gateway-$Port.pid"
        $gatewayProcess = Start-Process -FilePath $executable -ArgumentList @(
            $runnerArgument, '--log-dir', $runtimeArgument, '--port', "$Port", '--timeout', '8',
            '--pool-size', '2', '--server-count', '2', '--connections-per-server', '1', '--log-level', 'warning'
        ) -WorkingDirectory $project -WindowStyle Hidden -PassThru `
            -RedirectStandardOutput $launcherOut `
            -RedirectStandardError $launcherErr
        Set-Content -LiteralPath $pidFile -Value $gatewayProcess.Id
    }
    # Upstream handshakes must finish before Uvicorn can expose /health.
    $startupWatch = [Diagnostics.Stopwatch]::StartNew()
    $failure = "ELTDX gateway did not become ready within $StartupTimeoutSeconds seconds."
    while ($startupWatch.Elapsed.TotalSeconds -lt $StartupTimeoutSeconds) {
        if ((Get-EltdxHealthVersion) -eq $gatewayVersion) {
            Write-Output "ELTDX $gatewayVersion research gateway is ready on 127.0.0.1:$Port. Health checks the HTTP process. Use the panel trial to check market data."
            return
        }
        if ($gatewayProcess) {
            $gatewayProcess.Refresh()
            if ($gatewayProcess.HasExited) {
                $failure = "ELTDX gateway exited with code $($gatewayProcess.ExitCode)."
                break
            }
        }
        Start-Sleep -Milliseconds 250
    }
    if ($gatewayProcess) {
        $ownedRelays = @(Get-GatewayRelays | Where-Object {
            $_.ProcessId -eq $gatewayProcess.Id -or $_.ParentProcessId -eq $gatewayProcess.Id
        })
        Stop-GatewayRelays $ownedRelays
        $gatewayProcess.Refresh()
        if (-not $gatewayProcess.HasExited) { Stop-Process -InputObject $gatewayProcess -ErrorAction Stop }
        if ((Test-Path -LiteralPath $pidFile -PathType Leaf) -and
            (Get-Content -LiteralPath $pidFile -Raw).Trim() -eq "$($gatewayProcess.Id)") {
            Remove-Item -LiteralPath $pidFile
        }
    }
    throw "$failure Inspect local-runtime/eltdx/gateway-$Port.err.log. Dashboard startup can continue."
} finally {
    if ($hasLock) { $launchMutex.ReleaseMutex() }
    $launchMutex.Dispose()
    $http.Dispose()
    $handler.Dispose()
}
