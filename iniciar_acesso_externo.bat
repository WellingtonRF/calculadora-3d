@echo off
chcp 65001 >nul
title Plataforma 3D — Túnel HTTPS Seguro (Cloudflare)
echo ============================================================
echo   PLATAFORMA 3D INTELIGENTE — ACESSO EXTERNO SEGURO (HTTPS)
echo ============================================================
echo  Expoe SOMENTE a porta 8080 da Plataforma (protegida por login).
echo  O Ollama (porta 11434) permanece 100%% fechado neste computador!
echo.
echo  Copie o link https://....trycloudflare.com exibido abaixo e
echo  cole em https://wellingtonrf.github.io/calculadora-3d/plataforma/
echo ============================================================
echo.
"%LOCALAPPDATA%\Programs\Plataforma3D\cloudflared.exe" tunnel --url http://127.0.0.1:8080
pause
