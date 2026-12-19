@echo off
setlocal
cd /d "%~dp0"
python -m PyInstaller --noconfirm --clean --onedir --noconsole --name startup ^
  --add-data "config.json;." ^
  --hidden-import win32com.client ^
  --hidden-import cactus --hidden-import cactus.agent --hidden-import cactus.agent.runtime --hidden-import cactus.agent.fetch --hidden-import cactus.agent.whistle ^
  --hidden-import sounddevice --hidden-import rapidfuzz --hidden-import keyboard ^
  --collect-submodules cactus ^
  main.py
if errorlevel 1 exit /b 1
copy /Y config.json dist\startup\config.json >nul
if exist dist\VoiceLauncher-portable-win64.zip del /f /q dist\VoiceLauncher-portable-win64.zip
powershell -NoProfile -ExecutionPolicy Bypass -Command "Compress-Archive -Path 'dist\startup\*' -DestinationPath 'dist\VoiceLauncher-portable-win64.zip' -Force"
echo Built dist\startup\startup.exe and dist\VoiceLauncher-portable-win64.zip
