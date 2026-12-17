"""Arranque de Streamlit en SAP BTP Cloud Foundry.

Inicia Streamlit solo en 127.0.0.1:$STREAMLIT_PORT, aceptando el origen del
approuter para la conexión WebSocket. El approuter corre en el mismo contenedor
(ver start.sh) y es lo único que Cloud Foundry expone.

Los sistemas se leen en tiempo de ejecución del Destination service vinculado
(ver destinations.py), así que no se escribe ningún archivo de credenciales.

Localmente no se usa: seguí iniciando con `python -m streamlit run app.py`.
"""
import os
import sys


def main() -> None:
    command = [
        sys.executable, "-m", "streamlit", "run", "app.py",
        "--server.port", os.environ.get("STREAMLIT_PORT", "8501"),
        "--server.address", "127.0.0.1",
        "--server.headless", "true",
        "--browser.gatherUsageStats", "false",
    ]
    approuter_url = os.environ.get("APPROUTER_URL", "").rstrip("/")
    if approuter_url:
        command += ["--server.corsAllowedOrigins", approuter_url]
    os.execv(sys.executable, command)


if __name__ == "__main__":
    main()
