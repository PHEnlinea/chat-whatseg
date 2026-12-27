@echo off
cd /d "%~dp0"
start "Conecta Suite" powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0run.ps1"
powershell.exe -NoProfile -Command "Start-Sleep -Seconds 2"
start "" "http://127.0.0.1:8010"
echo Conecta Suite abierto en http://127.0.0.1:8010
echo En el menu Dispositivo puedes iniciar el QR de WhatsApp.
echo.
echo Puedes cerrar esta ventana.
                                                                                                                                                                                                                     