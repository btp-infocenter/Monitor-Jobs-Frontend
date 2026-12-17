@echo off
rem Sube un paquete a la app PRINCIPAL (monitor-jobs), la que usa la gente.
rem Lo habitual es haberlo probado antes en modificaciones.
rem   desplegar-principal              la version de mta.yaml
rem   desplegar-principal -Version 1.0.0   para volver a una version anterior
rem   desplegar-principal -Simular     muestra a donde iria, sin desplegar
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0desplegar-paquete.ps1" -Copia principal %*
