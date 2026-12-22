# Run by the installer after it copies Jarvis's files (also safe to run again by hand to repair).
# Sets up Python and Jarvis's packages with the bundled uv, then downloads the free voice and the
# speech model. Everything stays inside the Jarvis folder; nothing needs admin rights.
param(
    [switch]$SkipModels   # for automated tests: no voice or speech-model download
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$app = $PSScriptRoot
New-Item -ItemType Directory -Force -Path "$app\logs" | Out-Null
$logFile = "$app\logs\install.log"

function Say($text) {
    Write-Host $text
    Add-Content -Path $logFile -Value ("{0:u}  {1}" -f (Get-Date), $text)
}

# uv keeps its Python and download cache inside the Jarvis folder, so uninstalling removes them.
$env:UV_PYTHON_INSTALL_DIR = "$app\.python"
$env:UV_CACHE_DIR = "$app\.uv-cache"
$env:UV_PYTHON_PREFERENCE = "only-managed"
$env:UV_NO_CONFIG = "1"
Remove-Item Env:\VIRTUAL_ENV -ErrorAction SilentlyContinue
$uv = "$app\bin\uv.exe"
$python = "$app\.venv\Scripts\python.exe"

Say "Jarvis setup: installing Python and Jarvis's parts (a few hundred MB, once)..."
& $uv sync --locked --no-dev --project "$app" 2>&1 | ForEach-Object { Add-Content -Path $logFile -Value $_ }
if ($LASTEXITCODE -ne 0) {
    Say "Installing Jarvis's parts failed. Check your internet connection and run the installer again. Details: $logFile"
    exit 1
}
Say "Python and packages are ready."

if (-not $SkipModels) {
    Say "Downloading the free voice (about 60 MB)..."
    & $python -m jarvis voice download 2>&1 | ForEach-Object { Add-Content -Path $logFile -Value $_ }
    if ($LASTEXITCODE -ne 0) { Say "The voice download failed; Jarvis will chime instead of talking until you retry (Settings > Voice)." }

    Say "Downloading the fast speech model (about 480 MB)..."
    & $python -m jarvis stt download 2>&1 | ForEach-Object { Add-Content -Path $logFile -Value $_ }
    if ($LASTEXITCODE -ne 0) { Say "The speech model download failed; Jarvis will use the slower Whisper model until you retry." }
}

# The download cache isn't needed once everything is installed.
Remove-Item -Recurse -Force "$app\.uv-cache" -ErrorAction SilentlyContinue
Say "Done."
exit 0
