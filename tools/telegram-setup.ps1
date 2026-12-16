# Connect the "Richieste" section of the app to your Telegram.
#
# 1. In Telegram, open @BotFather, send /newbot, pick any name. It answers with a token.
# 2. Open the new bot and send it any message (e.g. /start).
# 3. Run:  powershell -ExecutionPolicy Bypass -File tools\telegram-setup.ps1
#    and paste the token. The script finds your chat, sends a test message
#    and saves both in secrets\telegram.json (never committed).
# The next build (tools\release.ps1) carries them; queued requests go out then.
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path "$PSScriptRoot\..").Path
$token = Read-Host 'Bot token'
$token = $token.Trim()
$me = Invoke-RestMethod "https://api.telegram.org/bot$token/getMe"
Write-Host "Bot: @$($me.result.username)"
$upd = Invoke-RestMethod "https://api.telegram.org/bot$token/getUpdates"
$chat = ($upd.result | ForEach-Object { $_.message.chat.id } | Where-Object { $_ } | Select-Object -Last 1)
if (-not $chat) { throw "Send a message to @$($me.result.username) in Telegram first, then run this again." }
$body = @{ chat_id = "$chat"; text = 'PawTransfer collegato: le richieste arriveranno qui.' } | ConvertTo-Json
Invoke-RestMethod "https://api.telegram.org/bot$token/sendMessage" -Method Post -ContentType 'application/json' -Body $body | Out-Null
New-Item -ItemType Directory -Force "$root\secrets" | Out-Null
@{ token = $token; chat = "$chat" } | ConvertTo-Json | Out-File -Encoding ascii "$root\secrets\telegram.json"
Write-Host "Saved. Check Telegram for the test message."
