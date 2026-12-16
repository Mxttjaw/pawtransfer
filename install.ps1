# PawTransfer: installa o aggiorna l'app per l'utente corrente, senza permessi di amministratore.
# Uso (PowerShell):  irm https://raw.githubusercontent.com/Mxttjaw/pawtransfer/main/install.ps1 | iex
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$Repo = 'Mxttjaw/pawtransfer'
$Dest = Join-Path $env:LOCALAPPDATA 'Programs\PawTransfer'
$Tmp = Join-Path $env:TEMP ('pawtransfer-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Force $Tmp | Out-Null

function Say($t) { Write-Host "  $t" -ForegroundColor Magenta }

try {
    Say 'Scarico PawTransfer...'
    $Api = if ($env:PAWTRANSFER_API) { $env:PAWTRANSFER_API } else { 'https://api.github.com' }
    $rel = Invoke-RestMethod "$Api/repos/$Repo/releases/latest" -Headers @{ 'User-Agent' = 'PawTransfer-installer' }
    $zipAsset = $rel.assets | Where-Object name -eq 'PawTransfer-win64.zip'
    $shaAsset = $rel.assets | Where-Object name -eq 'PawTransfer-win64.zip.sha256'
    if (-not $zipAsset) { throw 'Nessuna versione pubblicata.' }
    $zip = Join-Path $Tmp 'PawTransfer-win64.zip'
    Invoke-WebRequest $zipAsset.browser_download_url -OutFile $zip -UseBasicParsing
    if ($shaAsset) {
        $c = (Invoke-WebRequest $shaAsset.browser_download_url -UseBasicParsing).Content
        if ($c -is [byte[]]) { $c = [Text.Encoding]::ASCII.GetString($c) }
        $want = ($c.Trim() -split '\s+')[0].ToLower()
        $got = (Get-FileHash $zip -Algorithm SHA256).Hash.ToLower()
        if ($want -ne $got) { throw 'Il file scaricato è danneggiato. Riprova.' }
    }

    Say "Installo la versione $($rel.tag_name)..."
    Get-Process PawTransfer -ErrorAction SilentlyContinue | Stop-Process -Force
    Start-Sleep -Milliseconds 600
    Expand-Archive $zip -DestinationPath $Tmp -Force
    if (Test-Path $Dest) { Remove-Item -Recurse -Force $Dest }
    New-Item -ItemType Directory -Force (Split-Path $Dest) | Out-Null
    Move-Item (Join-Path $Tmp 'PawTransfer') $Dest
    $exe = Join-Path $Dest 'PawTransfer.exe'

    # collegamenti sul desktop e nel menu Start
    $sh = New-Object -ComObject WScript.Shell
    foreach ($dir in @([Environment]::GetFolderPath('Desktop'), (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs'))) {
        $lnk = $sh.CreateShortcut((Join-Path $dir 'PawTransfer.lnk'))
        $lnk.TargetPath = $exe
        $lnk.WorkingDirectory = $Dest
        $lnk.IconLocation = "$exe,0"
        $lnk.Save()
    }

    # voce in Impostazioni > App installate, per disinstallare
    $un = Join-Path $Dest 'uninstall.ps1'   # shipped inside the release, so updates keep it
    $key = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\PawTransfer'
    New-Item -Force $key | Out-Null
    $props = @{
        DisplayName = 'PawTransfer'; DisplayVersion = $rel.tag_name.TrimStart('v'); Publisher = 'PawTransfer'
        DisplayIcon = "$exe,0"; InstallLocation = $Dest; NoModify = 1; NoRepair = 1
        UninstallString = "powershell -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$un`""
    }
    foreach ($k in $props.Keys) { Set-ItemProperty $key $k $props[$k] }

    # il driver Apple che fa vedere l'iPhone a Windows
    $mux = $false
    try { $c = New-Object Net.Sockets.TcpClient; $c.Connect('127.0.0.1', 27015); $mux = $c.Connected; $c.Close() } catch {}
    $store = Get-AppxPackage AppleInc.AppleDevices -ErrorAction SilentlyContinue
    $itunes = Get-Service -ErrorAction SilentlyContinue | Where-Object { $_.DisplayName -like 'Apple Mobile Device*' }
    if (-not ($mux -or $store -or $itunes)) {
        Say "Installo Apple Devices dal Microsoft Store (serve per vedere l'iPhone)..."
        $ok = $false
        if (Get-Command winget -ErrorAction SilentlyContinue) {
            winget install --id 9NP83LWLPZ9K -e --source msstore --accept-package-agreements --accept-source-agreements --silent | Out-Null
            $ok = [bool](Get-AppxPackage AppleInc.AppleDevices -ErrorAction SilentlyContinue)
        }
        if (-not $ok) {
            Say "Si apre il Microsoft Store: premi 'Installa' su Apple Devices."
            Start-Process 'ms-windows-store://pdp/?productid=9NP83LWLPZ9K'
        }
    }

    Say 'Fatto. PawTransfer è sul desktop.'
    Start-Process $exe
}
catch {
    Write-Host "  Installazione non riuscita: $($_.Exception.Message)" -ForegroundColor Red
}
finally {
    Remove-Item -Recurse -Force $Tmp -ErrorAction SilentlyContinue
}
