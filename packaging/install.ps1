# Run by the installer after it copies Jarvis's files (also safe to run again by hand to repair).
# Sets up Python and Jarvis's packages with the bundled uv, then downloads the free voice and the
# speech model. Everything stays inside the Jarvis folder; nothing needs admin rights.
param(
    [switch]$SkipModels   # for automated tests: no voice or speech-model download
)

# Not "Stop": Windows PowerShell 5.1 turns every line a program writes to stderr (uv's normal
# progress) into an error, and "Stop" would end the script on the first one. Exit codes are
# checked instead.
$ErrorActionPreference = "Continue"
$ProgressPreference = "SilentlyContinue"
$app = $PSScriptRoot
New-Item -ItemType Directory -Force -Path "$app\logs" | Out-Null
$logFile = "$app\logs\install.log"

# Runs a program, sends everything it prints to the log, and returns its exit code.
function Run-Logged([string]$exe, [string[]]$arguments) {
    & $exe @arguments 2>&1 | ForEach-Object { Add-Content -Path $logFile -Value "$_" }
    return $LASTEXITCODE
}

function Say($text) {
    Write-Host $text
    Add-Content -Path $logFile -Value ("{0:u}  {1}" -f (Get-Date), $text)
}

# uv keeps its Python and download cache inside the Jarvis folder, so uninstalling removes them.
$env:UV_PYTHON_INSTALL_DIR = "$app\.python"
$env:UV_CACHE_DIR = "$app\.uv-cache"
$env:UV_PYTHON_PREFERENCE = "only-managed"
$env:UV_NO_CONFIG = "1"
$env:UV_NO_PROGRESS = "1"
# Settings meant for some other uv on this PC must not change how Jarvis is installed.
foreach ($name in @("UV_PYTHON", "UV_PROJECT_ENVIRONMENT", "UV_INDEX_URL", "UV_EXTRA_INDEX_URL", "UV_INDEX", "UV_LINK_MODE", "UV_SYSTEM_PYTHON")) {
    Remove-Item "Env:\$name" -ErrorAction SilentlyContinue
}
Remove-Item Env:\VIRTUAL_ENV -ErrorAction SilentlyContinue
$uv = "$app\bin\uv.exe"
$python = "$app\.venv\Scripts\python.exe"

Say "Jarvis setup: installing Python and Jarvis's parts (a few hundred MB, once)..."
# The Python version Jarvis is built and tested with (.python-version).
$code = Run-Logged $uv @("sync", "--locked", "--no-dev", "--python", "3.11", "--project", $app)
if ($code -ne 0) {
    Say "Installing Jarvis's parts failed. Check your internet connection and run the installer again. Details: $logFile"
    exit 1
}
Say "Python and packages are ready."

if (-not $SkipModels) {
    Say "Downloading the free voice (about 60 MB)..."
    $code = Run-Logged $python @("-m", "jarvis", "voice", "download")
    if ($code -ne 0) { Say "The voice download failed; Jarvis will chime instead of talking until you retry (Settings > Voice)." }

    Say "Downloading the fast speech model (about 480 MB)..."
    $code = Run-Logged $python @("-m", "jarvis", "stt", "download")
    if ($code -ne 0) { Say "The speech model download failed; Jarvis will use the slower Whisper model until you retry." }
}

# The download cache in .uv-cache stays: uv links packages from it (no extra disk space on the
# same drive), and an upgrade then only downloads what changed.
Say "Done."
exit 0
