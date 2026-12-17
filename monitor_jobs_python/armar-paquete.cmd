@echo off
rem Arma el paquete de la version que figura en mta.yaml y lo guarda en mta_archives.
rem Se niega a pisar un paquete que ya existe: hay que subir el numero de version.
rem   armar-paquete
rem   armar-paquete -Reemplazar   rearma uno que ya existe (solo si todavia no se desplego)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0armar-paquete.ps1" %*
