"""Tabla con aspecto de tabla Fiori (sap.m.Table), como componente de Streamlit.

La tabla estándar de Streamlit es una grilla tipo planilla; este componente dibuja
una tabla HTML con el aspecto de un List Report: filas altas, sin líneas verticales,
identificador en negrita y fila seleccionable.
"""

from pathlib import Path

import streamlit as st

_HERE = Path(__file__).parent
_table = st.components.v2.component(
    "monitor_jobs_table",
    html='<div class="fiori-table"></div>',
    css=(_HERE / "fiori_table.css").read_text(encoding="utf-8"),
    js=(_HERE / "fiori_table.js").read_text(encoding="utf-8"),
)


def _state(key: str) -> str | None:
    """Fila seleccionada que guarda el componente en el estado de la sesión."""
    state = st.session_state.get(key)
    if state is None:
        return None
    selected = state.get("selected") if isinstance(state, dict) else getattr(state, "selected", None)
    return selected if isinstance(selected, str) else None


def fiori_table(columns: list[dict], rows: list[dict], key: str) -> str | None:
    """Dibuja la tabla y devuelve la clave de la fila seleccionada, si sigue en la lista.

    Cada fila es un diccionario con «key», un texto por columna y, opcionalmente,
    «colors» (color de texto por columna) y «sort» (valor para ordenar por columna).
    """
    keys = {row["key"] for row in rows}
    selected = _state(key)
    result = _table(
        key=key,
        data={"columns": columns, "rows": rows, "selected": selected if selected in keys else None},
        default={"selected": None},
        on_selected_change=lambda: None,
    )
    selected = result.selected
    return selected if selected in keys else None
