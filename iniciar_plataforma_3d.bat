@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ============================================================
echo   INICIANDO PLATAFORMA 3D INTELIGENTE (SERVIDOR LOCAL + IA)
echo ============================================================
python "plataforma_3d_server.py" --host 0.0.0.0 --porta 8080
pause
