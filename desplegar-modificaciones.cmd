@echo off
rem Sube un paquete a la copia de MODIFICACIONES (app monitor-jobs-modificaciones).
rem No toca la app principal.
rem   desplegar-modificaciones              la version de mta.yaml
rem   desplegar-modificaciones -Version 1.0.0
rem   desplegar-modificaciones -Simular     muestra a donde iria, sin desplegar
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0desplegar-paquete.ps1" -Copia modificaciones %*
