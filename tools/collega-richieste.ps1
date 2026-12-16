# One time: connect the "Richieste" section to the Atlas bot on Telegram.
#
#   powershell -ExecutionPolicy Bypass -File tools\collega-richieste.ps1
#
# 1. GitHub opens the page for a new fine-grained token, already filled in.
#    Under "Repository access" choose "Only select repositories" -> pawtransfer-inbox,
#    check that Permissions -> Issues is "Read and write", then "Generate token" and copy it.
# 2. Paste it here. It is checked, saved in secrets\relay.json (never committed) and on
#    the server for the relay, then a new version of the app is published with it.
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path "$PSScriptRoot\..").Path
Set-Location $root
$inbox = 'Mxttjaw/pawtransfer-inbox'
$server = 'mxttjaw@porcello'

$q = 'name=PawTransfer%20inbox&description=Richieste%20da%20PawTransfer&target_name=Mxttjaw&expires_in=none&issues=write'
Start-Process "https://github.com/settings/personal-access-tokens/new?$q"
Write-Host "Repository access: Only select repositories -> pawtransfer-inbox. Permissions: Issues = Read and write."
$sec = Read-Host -AsSecureString "Incolla il token (non si vede mentre scrivi)"
$token = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)).Trim()
if (-not $token) { throw "nessun token" }

$h = @{ Authorization = "Bearer $token"; 'User-Agent' = 'PawTransfer'; Accept = 'application/vnd.github+json' }
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
try { Invoke-RestMethod "https://api.github.com/repos/$inbox/issues?per_page=1" -Headers $h | Out-Null }
catch { throw "Il token non apre $inbox. Controlla 'Only select repositories' e Issues = Read and write." }
try { Invoke-RestMethod "https://api.github.com/repos/Mxttjaw/pawtransfer" -Headers $h | Out-Null; $wide = $true } catch { $wide = $false }
if ($wide) { Write-Warning "Il token vede anche altri repository: meglio rifarlo con solo pawtransfer-inbox." }

$path = "$root\secrets\relay.json"
$s = [IO.File]::ReadAllText($path) | ConvertFrom-Json
$out = [ordered]@{ inbox = $inbox; token = $token; pubkey = $s.pubkey } | ConvertTo-Json
[IO.File]::WriteAllText($path, $out, (New-Object Text.UTF8Encoding $false))

# the relay on the server gets the same token (it reads and closes the inbox issues)
(@{ inbox = $inbox; token = $token } | ConvertTo-Json -Compress) | ssh $server "python3 pawtransfer-relay/relay.py --merge && systemctl --user restart pawtransfer-relay && echo relay ok"
if ($LASTEXITCODE) { throw "server non raggiunto: riprova quando Porcello è acceso" }

& "$root\.venv\Scripts\python.exe" "$root\tools\prova-richiesta.py"

$v = (Select-String -Path "$root\pawtransfer\__init__.py" -Pattern '__version__ = "(\d+)\.(\d+)\.(\d+)"').Matches[0].Groups
$next = "$($v[1].Value).$($v[2].Value).$([int]$v[3].Value + 1)"
powershell -ExecutionPolicy Bypass -File "$root\tools\release.ps1" $next "- Le richieste arrivano subito"
