@echo off
chcp 65001 >nul
echo Encerrando servidor da Plataforma 3D na porta 8080...
powershell -NoProfile -Command "Get-NetTCPConnection -LocalPort 8080 -State Listen -ErrorAction SilentlyContinue | ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue; Write-Output ('Processo encerrado: PID ' + $_.OwningProcess) }"
echo Concluido.
pause
