# Publish a new version: the app finds it by itself and offers "Aggiorna ora".
#
#   powershell -ExecutionPolicy Bypass -File tools\release.ps1 1.1.0 "- Cartelle rinominabili`n- Correzioni"
#
# The notes (Markdown, a "- " list reads best) are shown inside the app after
# the update, under "Novità della versione". Needs: gh (logged in), git.
param(
    [Parameter(Mandatory = $true)][string]$Version,
    [Parameter(Mandatory = $true)][string]$Notes
)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path "$PSScriptRoot\..").Path
Set-Location $root
if ($Version -notmatch '^\d+\.\d+\.\d+$') { throw "version must look like 1.2.3" }

$init = "$root\pawtransfer\__init__.py"
[IO.File]::WriteAllText($init, ([IO.File]::ReadAllText($init) -replace '__version__ = ".*"', "__version__ = `"$Version`""), (New-Object Text.UTF8Encoding $false))

powershell -ExecutionPolicy Bypass -File "$root\packaging\build.ps1"
if ($LASTEXITCODE) { throw "build failed" }

git add -A
git commit -m "PawTransfer $Version" | Out-Null
git tag "v$Version"
git push origin main --tags
if ($LASTEXITCODE) { throw "git push failed" }

gh release create "v$Version" "$root\dist\PawTransfer-win64.zip" "$root\dist\PawTransfer-win64.zip.sha256" `
    --title "PawTransfer $Version" --notes $Notes
if ($LASTEXITCODE) { throw "gh release failed" }
Write-Host "Published v$Version. The app will offer the update at its next start (or from Impostazioni > Controlla ora)."
