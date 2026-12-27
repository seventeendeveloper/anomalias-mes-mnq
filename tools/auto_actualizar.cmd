@echo off
cd /d "%~dp0.."
if /I "%~1"=="abrir" (
  python tools\auto_actualizar.py --una-vez --abrir
) else (
  python tools\auto_actualizar.py --una-vez
)
