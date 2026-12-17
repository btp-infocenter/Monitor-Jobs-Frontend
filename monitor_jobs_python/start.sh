#!/usr/bin/env bash
# Inicia Streamlit (solo accesible dentro del contenedor), el approuter (puerto público)
# y el proceso de avisos por correo, que revisa los jobs aunque nadie tenga la app abierta.
# Si cualquiera de los tres termina, la app sale con error para que Cloud Foundry la reinicie.
set -u
export STREAMLIT_PORT=8501
python cf_start.py &
node node_modules/@sap/approuter/approuter.js &
python alertas.py &
wait -n
echo "Un proceso de la app terminó; Cloud Foundry la va a reiniciar." >&2
exit 1
