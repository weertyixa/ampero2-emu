@echo off
chcp 65001 >nul
setlocal
set "SRC=%~dp0build\Release\AmperoII.vst3"
set "DST=C:\Program Files\Common Files\VST3\AmperoII.vst3"
set "ASSETS_SRC=%~dp0..\dsp_engine\assets"
set "IR_SRC=%~dp0..\..\firmware\extracted_irs"

if not exist "%SRC%\Contents\x86_64-win\AmperoII.vst3" (
    echo [ERROR] Build not found: %SRC%\Contents\x86_64-win\AmperoII.vst3
    pause
    exit /b 1
)

echo Installing Ampero II Stage VST3 to:
echo   %DST%
mkdir "%DST%\Contents\x86_64-win" 2>nul
copy /Y "%SRC%\Contents\x86_64-win\AmperoII.vst3" "%DST%\Contents\x86_64-win\AmperoII.vst3" >nul
if errorlevel 1 (
    echo [ERROR] Access denied. Run this script as Administrator!
    pause
    exit /b 1
)

if exist "%ASSETS_SRC%" (
    mkdir "%DST%\Contents\Resources\assets" 2>nul
    xcopy /E /I /Y /Q "%ASSETS_SRC%" "%DST%\Contents\Resources\assets" >nul
)
if exist "%IR_SRC%" (
    mkdir "%DST%\Contents\Resources\extracted_irs" 2>nul
    xcopy /E /I /Y /Q "%IR_SRC%" "%DST%\Contents\Resources\extracted_irs" >nul
)

echo [OK] Installed AmperoII.vst3 cleanly! Rescan VST3 plugins in your DAW.
if "%1" neq "--no-pause" pause
exit /b 0
