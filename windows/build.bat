@echo off
cd /d "%~dp0"
python -m pip install --upgrade pyinstaller pystray pillow qrcode cryptography tkinterdnd2 winrt-runtime winrt-Windows.Foundation winrt-Windows.Foundation.Collections winrt-Windows.Devices.WiFiDirect winrt-Windows.Security.Credentials winrt-Windows.Networking winrt-Windows.Networking.Connectivity winrt-Windows.Networking.NetworkOperators
python -m PyInstaller --clean --noconfirm --onedir --noupx --noconsole --name PxP --icon "%~dp0PxP.ico" --distpath out --collect-all tkinterdnd2 --collect-all winrt --hidden-import pystray._win32 pxp_app.py
if errorlevel 1 goto end
xcopy out\PxP PxP-portable /E /I /Y
if errorlevel 1 goto end
echo Done. Open PxP-portable\PxP.exe
:end
pause
