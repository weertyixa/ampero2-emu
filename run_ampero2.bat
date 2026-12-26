@echo off
setlocal
cd /d "%~dp0"
if "%~1"=="" goto :launch_gui
goto :launch_cli

:launch_gui
echo Launching Hotone Ampero II Launcher...
python emu\launcher.py
goto :eof

:launch_cli
echo Launching Hotone Ampero II Emulator...
python emu\run.py %*
goto :eof
