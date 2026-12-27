$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root
$appPort = 8010
$bridgePort = 3025
$ollamaPort = 11434
$node = "C:\Program Files\nodejs\node.exe"

function Test-PortListening($port) {
    $listeners = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue |
        Where-Object { $_.OwningProcess -gt 0 }
    return [bool]$listeners
}

if (-not (Test-PortListening $bridgePort)) {
    if (-not (Test-Path $node)) {
        throw "Node.js no encontrado en $node"
    }
    $env:WA_BRIDGE_TOKEN = "change-me-local-token"
    $env:APP_INGEST_URL = "http://127.0.0.1:8010/api/bridge/messages"
    $env:APP_INGEST_TOKEN = "change-me-local-token"
    $env:WA_BRIDGE_LOG_LEVEL = "info"
    $ffmpegCandidates = @(
        "C:\Program Files\DICloak\vendor\ffmpeg\bin\ffmpeg.exe",
        (Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Links\ffmpeg.exe")
    )
    foreach ($ffmpeg in $ffmpegCandidates) {
        if (Test-Path $ffmpeg) {
            $env:FFMPEG_PATH = $ffmpeg
            break
        }
    }
    Start-Process -FilePath $node `
        -ArgumentList "server.js" `
        -WorkingDirectory (Join-Path $root "wa-bridge") `
        -RedirectStandardOutput (Join-Path $root "wa-bridge.log") `
        -RedirectStandardError (Join-Path $root "wa-bridge.err.log") `
        -WindowStyle Hidden
    Write-Host "Puente WhatsApp Web iniciado en http://127.0.0.1:$bridgePort"
}

if ((Test-Path ".env") -and (Select-String -Path ".env" -Pattern "^\s*AI_PROVIDER\s*=\s*ollama\s*$" -Quiet)) {
    if (-not (Test-PortListening $ollamaPort)) {
        $ollama = Join-Path $env:LOCALAPPDATA "Programs\Ollama\ollama.exe"
        if (Test-Path $ollama) {
            Start-Process -FilePath $ollama `
                -ArgumentList "serve" `
                -WorkingDirectory $root `
                -WindowStyle Hidden
            Write-Host "Ollama iniciado en http://127.0.0.1:$ollamaPort"
        } else {
            Write-Host "Ollama no encontrado. Instala Ollama o cambia AI_PROVIDER en .env"
        }
    }
}

if (Test-PortListening $appPort) {
    Write-Host "Conecta Suite ya esta ejecutandose en http://127.0.0.1:$appPort"
    return
}

Write-Host "Panel iniciado en http://127.0.0.1:$appPort"
python -m app.server
