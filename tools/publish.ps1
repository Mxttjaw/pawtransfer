# One time: create the public GitHub repository and publish version 1.0.0.
#
#   gh auth login                      (once, in the browser)
#   powershell -ExecutionPolicy Bypass -File tools\publish.ps1
#
# Then send the install line it prints.
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path "$PSScriptRoot\..").Path
Set-Location $root

$owner = (gh api user --jq .login)
if (-not $owner) { throw "run 'gh auth login' first" }
$repo = "$owner/pawtransfer"

# the repository name goes into the app (updates) and into the installer
foreach ($f in @("$root\pawtransfer\__init__.py", "$root\install.ps1", "$root\README.md")) {
    [IO.File]::WriteAllText($f, ([IO.File]::ReadAllText($f) -replace 'OWNER/pawtransfer', $repo), (New-Object Text.UTF8Encoding $false))
}

git add -A
git commit -m "Publish as $repo" | Out-Null
$ErrorActionPreference = 'Continue'   # PS 5.1 turns gh's stderr into an error under Stop
gh repo view $repo --json name *> $null
$exists = ($LASTEXITCODE -eq 0)
$ErrorActionPreference = 'Stop'
if (-not $exists) {
    gh repo create $repo --public --source $root --description "Foto e video dall'iPhone al PC, originali e verificati" --push
} else {
    git remote remove origin 2>$null
    git remote add origin "https://github.com/$repo.git"
    git push -u origin main
}

$v = (Select-String -Path "$root\pawtransfer\__init__.py" -Pattern '__version__ = "(.*)"').Matches[0].Groups[1].Value
powershell -ExecutionPolicy Bypass -File "$root\packaging\build.ps1"
git tag "v$v"
git push origin --tags
gh release create "v$v" "$root\dist\PawTransfer-win64.zip" "$root\dist\PawTransfer-win64.zip.sha256" --title "PawTransfer $v" --notes "Prima versione."

Write-Host ""
Write-Host "Install line (PowerShell):"
Write-Host "irm https://raw.githubusercontent.com/$repo/main/install.ps1 | iex" -ForegroundColor Magenta
