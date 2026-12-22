# CI only: install the built installer silently, check Jarvis starts its core parts, upgrade over it
# (settings must survive), then uninstall (the folder must be gone). No models are downloaded.
param([Parameter(Mandatory)] [string]$Setup)

$ErrorActionPreference = "Stop"
# A friend's PC has no uv settings: drop the ones setup-uv put on this runner.
Get-ChildItem Env: | Where-Object { $_.Name -like "UV_*" } | ForEach-Object { Remove-Item "Env:\$($_.Name)" }
$app = "$env:LOCALAPPDATA\Programs\Jarvis"
$python = "$app\.venv\Scripts\python.exe"
$logs = (New-Item -ItemType Directory -Force -Path "dist").FullName  # absolute: the script changes folder later

function Fail($why) { Write-Host "FAIL: $why"; if (Test-Path "$app\logs\install.log") { Get-Content "$app\logs\install.log" }; exit 1 }

function Install($label) {
    Write-Host "== $label"
    $p = Start-Process -FilePath $Setup -ArgumentList "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/skipmodels=1", "/LOG=$logs\$label.log" -Wait -PassThru
    if ($p.ExitCode -ne 0) { Get-Content "$logs\$label.log" -Tail 40 -ErrorAction SilentlyContinue; Fail "installer exit code $($p.ExitCode)" }
    foreach ($f in @($python, "$app\tile\jarvis-tile.exe", "$app\config.toml", "$app\bin\uv.exe", "$app\jarvis\__main__.py")) {
        if (-not (Test-Path $f)) { Fail "missing after install: $f" }
    }
}

Install "install"
foreach ($bad in @("clips", "state", "models\wake", "tests", ".git")) {
    if (Test-Path "$app\$bad") { Fail "the install contains $bad" }
}

# Like the Start menu shortcut: run from the install folder (from the repo checkout, `python -m
# jarvis` would pick up the repo's own jarvis package and config instead).
Set-Location $app
Write-Host "== selftest"
$json = & $python -m jarvis selftest --no-mic --json | Out-String
Write-Host $json
$result = $json | ConvertFrom-Json
if ($result.checks[0].detail -notlike "$app*") { Fail "selftest read the wrong config: $($result.checks[0].detail)" }
foreach ($name in @("Config", "Wake word", "Speech detector", "Apps")) {
    $c = $result.checks | Where-Object { $_.name -eq $name }
    if (-not $c -or $c.status -ne "PASS") { Fail "selftest check '$name' did not pass" }
}

Write-Host "== settings survive an upgrade"
& $python -m jarvis settings set user.name Tester
if ($LASTEXITCODE -ne 0) { Fail "couldn't change a setting" }
Install "upgrade"
if (-not (Select-String -Path "$app\config.toml" -Pattern 'name = "Tester"' -Quiet)) { Fail "the upgrade replaced config.toml" }

Set-Location $env:TEMP  # the uninstaller can't remove the folder we stand in
Write-Host "== uninstall"
$p = Start-Process -FilePath "$app\unins000.exe" -ArgumentList "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART" -Wait -PassThru
for ($i = 0; $i -lt 60 -and (Test-Path $app); $i++) { Start-Sleep -Seconds 1 }
if (Test-Path $app) { Get-ChildItem -Recurse $app | Select-Object -First 20 FullName; Fail "the Jarvis folder is still there after uninstall" }
if (Test-Path "$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Jarvis.lnk") { Fail "the Start menu shortcut is still there" }
Write-Host "PASS: install, selftest, upgrade and uninstall"
