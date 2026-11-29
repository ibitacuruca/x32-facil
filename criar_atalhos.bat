@echo off
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0criar_atalhos.ps1"
echo.
echo Pronto! Procure "X32 Transmissao" na Area de Trabalho e no Menu Iniciar.
pause
