# Removes PawTransfer (program, shortcuts, entry in "Installed apps").
# Settings and history in %APPDATA%\PawTransfer stay, in case it is installed again.
Get-Process PawTransfer -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep -Milliseconds 600
Remove-Item -Force (Join-Path ([Environment]::GetFolderPath('Desktop')) 'PawTransfer.lnk') -ErrorAction SilentlyContinue
Remove-Item -Force (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\PawTransfer.lnk') -ErrorAction SilentlyContinue
Remove-Item -Recurse -Force 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\PawTransfer' -ErrorAction SilentlyContinue
Start-Process cmd -ArgumentList '/c', 'timeout /t 2 >nul & rmdir /s /q "%LOCALAPPDATA%\Programs\PawTransfer"' -WindowStyle Hidden
