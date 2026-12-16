# Builds dist\PawTransfer\ (the program folder) and dist\PawTransfer-win64.zip (+ .sha256).
# Run from the repository root:  powershell -ExecutionPolicy Bypass -File packaging\build.ps1
#
# If secrets\relay.json exists (topic and public key of the relay, see tools\relay\README.md),
# it is written into the build so requests from the app reach Telegram.
# Never committed: secrets\ and pawtransfer\_config.py are in .gitignore.
$ErrorActionPreference = "Stop"
$root = (Resolve-Path "$PSScriptRoot\..").Path
Set-Location $root
$py = "$root\.venv\Scripts\python.exe"
if (-not (Test-Path $py)) {
    py -3.12 -m venv .venv
    & $py -m pip install --disable-pip-version-check -q -r packaging\requirements.txt
}

$cfg = "$root\pawtransfer\_config.py"
$secret = "$root\secrets\relay.json"
if ((Test-Path $secret) -and (([IO.File]::ReadAllText($secret) | ConvertFrom-Json).token)) {
    $s = [IO.File]::ReadAllText($secret) | ConvertFrom-Json
    $pem = ($s.pubkey -replace "`r", "").Trim()
    $q = "'" * 3
    [IO.File]::WriteAllText($cfg, "INBOX_REPO = '$($s.inbox)'`nINBOX_TOKEN = '$($s.token)'`nRELAY_PUBKEY = $q$pem$q`n", (New-Object Text.UTF8Encoding $false))
    Write-Host "Requests: configured"
} else {
    Write-Warning "secrets\relay.json has no inbox token: requests will wait in the app until a build has it"
    if (Test-Path $cfg) { Remove-Item $cfg }
}

& $py -m pytest -q tests
if ($LASTEXITCODE) { throw "tests failed" }

$work = "$root\build"
if (Test-Path $work) { Remove-Item -Recurse -Force $work }
if (Test-Path "$root\dist") { Remove-Item -Recurse -Force "$root\dist" }

& $py -m PyInstaller --noconfirm --clean --onedir --windowed `
    --name PawTransfer `
    --icon "$root\packaging\pawtransfer.ico" `
    --workpath "$work" --specpath "$work" --distpath "$root\dist" `
    --add-data "$root\web;web" `
    --collect-data pymobiledevice3 `
    --hidden-import pymobiledevice3.services.afc `
    --hidden-import pymobiledevice3.lockdown `
    --hidden-import pymobiledevice3.usbmux `
    --hidden-import pawtransfer._config `
    --hidden-import truststore `
    --exclude-module tkinter --exclude-module IPython --exclude-module pytest `
    "$root\packaging\launcher.py"
if ($LASTEXITCODE) { throw "PyInstaller failed" }

Copy-Item "$root\LICENSE" "$root\dist\PawTransfer\LICENSE.txt"
Copy-Item "$root\packaging\DCIMDock-LICENSE.txt" "$root\dist\PawTransfer\"
Copy-Item "$root\packaging\uninstall.ps1" "$root\dist\PawTransfer\"

$zip = "$root\dist\PawTransfer-win64.zip"
Compress-Archive -Path "$root\dist\PawTransfer" -DestinationPath $zip -CompressionLevel Optimal
$hash = (Get-FileHash $zip -Algorithm SHA256).Hash.ToLower()
"$hash  PawTransfer-win64.zip" | Out-File -Encoding ascii "$zip.sha256"
Get-Item $zip | Format-Table Name, Length
