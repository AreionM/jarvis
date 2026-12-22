# Run by the uninstaller before it deletes the Jarvis folder. Stops Jarvis and the tile, puts
# back any audio Jarvis had lowered, removes start at logon, and deletes the keys and sign-ins
# Jarvis saved in Windows Credential Manager (so none outlive the program).
$ErrorActionPreference = "Continue"
$app = $PSScriptRoot
$prefix = $app.TrimEnd("\") + "\"

function Stop-Jarvis {
    Get-Process -ErrorAction SilentlyContinue |
        Where-Object { $_.Path -and $_.Path.StartsWith($prefix, [System.StringComparison]::OrdinalIgnoreCase) } |
        Stop-Process -Force -ErrorAction SilentlyContinue
}

Stop-Jarvis
Start-Sleep -Milliseconds 500
$python = "$app\.venv\Scripts\python.exe"
if (Test-Path $python) {
    & $python -m jarvis cleanup --forget-keys
}
Stop-Jarvis
exit 0
