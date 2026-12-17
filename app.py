import base64
import csv
import hashlib
import io
import os
import tomllib
from collections.abc import Callable, Mapping
from datetime import date, datetime, timedelta, timezone
from html import escape
from pathlib import Path

import streamlit as st

import alertas
import destinations
import login
from fiori_table import fiori_table
from jobs import (
    JOB_NAME_LENGTH, SAP_TIME, STATUS_LABELS, STATUS_NAMES, Job, fetch_jobs, job_name_pattern,
    local_connection,
)


LOCAL_TIME = SAP_TIME
CUSTOM_RANGE = "Rango de fechas"
ALL_DATES = "Todas las fechas"
RELATIVE_DAYS = {"Hoy": 0, "Últimos 7 días": 6, "Últimos 30 días": 29}
PERIODS = ("Hoy", "Ayer", "Últimos 7 días", "Últimos 30 días", CUSTOM_RANGE, ALL_DATES)
# Cuántos jobs traer de SAP, los más recientes primero. 0 trae todos.
JOB_LIMITS = (10, 25, 50, 100, 500, 1000, 0)
AUTO_REFRESH_OFF = "Desactivada"
# De 5 segundos a 1 minuto, de 5 en 5 segundos.
AUTO_REFRESH_INTERVALS = {
    AUTO_REFRESH_OFF: None,
    **{f"Cada {seconds} segundos": timedelta(seconds=seconds) for seconds in range(5, 60, 5)},
    "Cada 1 minuto": timedelta(minutes=1),
}
# Cada cuánto el navegador revisa si ya toca actualizar (solo rerenderiza el temporizador).
AUTO_REFRESH_TICK = timedelta(seconds=1)
# Cada cuánto avanza en pantalla la duración de los jobs activos.
LIVE_DURATION_TICK = timedelta(seconds=1)
# Segundos desde los que el contador de un job activo cambia de color.
DURATION_YELLOW_SECS = 30
DURATION_RED_SECS = 60
DURATION_ALERT_COLORS = {
    "dark": {"yellow": "#ffd60a", "red": "#fa6161"},
    "light": {"yellow": "#b97a00", "red": "#aa0808"},
}
# Columnas de la tabla de jobs. La primera muestra el nombre con el número de job debajo.
TABLE_COLUMNS = [
    {"id": "name", "label": "Job"},
    {"id": "status", "label": "Estado"},
    {"id": "user", "label": "Usuario"},
    {"id": "start", "label": "Inicio"},
    {"id": "end", "label": "Fin"},
    {"id": "duration", "label": "Duración", "align": "end"},
]
# Cada cuánto se vuelve a leer la lista de destinations (altas, bajas y cambios de nombre).
DESTINATIONS_TTL = timedelta(seconds=30)
# Colores de estado de SAP Horizon, según el modo oscuro o claro.
STATUS_COLORS = {
    "dark": {"A": "#fa6161", "F": "#97dd40", "R": "#4db1ff", "Z": "#ffab1c"},
    "light": {"A": "#aa0808", "F": "#256f3a", "R": "#0070f2", "Z": "#e76500"},
}
# Modos del tema: nombre visible y nombre con el que Streamlit guarda la elección.
THEME_LABELS = {"dark": "Oscuro", "light": "Claro"}
THEME_STORED_NAMES = {"dark": "Dark", "light": "Light"}
# Variables de fiori.css para el modo claro (Morning Horizon).
THEME_VARIABLES = {
    "dark": "",
    "light": (
        "<style>:root { --fiori-surface: #ffffff; --fiori-border: #d9d9d9; --fiori-field-border: #556b81;"
        " --fiori-text: #1d2d3e; --fiori-label: #556b82; --fiori-brand: #0064d9;"
        " --fiori-shadow: rgba(34, 53, 72, 0.15); --fiori-hover: #eaecee; --fiori-selected: #ebf8ff;"
        " --fiori-required: #ba066c; }</style>"
    ),
}
# Streamlit guarda el modo elegido en el navegador y lo aplica al cargar la página. Este
# script guarda el modo pedido (o el oscuro, si todavía no hay ninguno) y recarga la
# página solo si cambió. Si el navegador no deja guardar, no hace nada.
THEME_SCRIPT = """
<script>
(() => {
  try {
    const prefix = `stActiveTheme-${window.location.pathname}-v`;
    const key = Object.keys(window.localStorage).find((name) => name.startsWith(prefix)) || `${prefix}2`;
    const stored = JSON.parse(window.localStorage.getItem(key) || "null");
    const wanted = "%s" || (stored === "Light" || stored === "Dark" ? stored : "Dark");
    if (stored !== wanted) {
      window.localStorage.setItem(key, JSON.stringify(wanted));
      window.location.reload();
    }
  } catch (error) {}
})();
</script>
"""
# Aspecto SAP Fiori: estilos y barra superior (shell bar) con el nombre de la aplicación.
PAGE_STYLE = f"<style>{Path(__file__).with_name('fiori.css').read_text(encoding='utf-8')}</style>"
# El logo va incrustado en la página: no depende de la ruta desde la que se sirve la app.
SAP_LOGO = base64.b64encode(Path(__file__).with_name("static").joinpath("sap-logo.svg").read_bytes()).decode("ascii")
SHELL_BAR = f"""
<div class="fiori-shell">
  <img class="fiori-shell-logo" src="data:image/svg+xml;base64,{SAP_LOGO}" alt="SAP">
  <span class="fiori-shell-title">Monitor de jobs SAP</span>
  <span class="fiori-shell-subtitle">Jobs de fondo</span>
</div>
"""


@st.cache_data(ttl=DESTINATIONS_TTL, show_spinner=False)
def destination_tenants(credentials: dict) -> dict[str, dict[str, str]]:
    return destinations.list_tenants(credentials)


def date_bounds(
    period: str,
    today: date,
    custom_from: date | None = None,
    custom_to: date | None = None,
) -> tuple[date | None, date | None]:
    """Fechas de inicio de job (inclusive) del período, en el calendario del sistema SAP."""
    if period in RELATIVE_DAYS:
        return today - timedelta(days=RELATIVE_DAYS[period]), today
    if period == "Ayer":
        yesterday = today - timedelta(days=1)
        return yesterday, yesterday
    if period == CUSTOM_RANGE:
        if custom_from is None or custom_to is None:
            raise ValueError("Completá las fechas del rango.")
        if custom_from > custom_to:
            raise ValueError("La fecha desde debe ser anterior o igual a la fecha hasta.")
        return custom_from, custom_to
    if period == ALL_DATES:
        return None, None
    raise ValueError("Elegí un período válido.")


def local_time(value: datetime | None) -> str:
    return "—" if value is None else f"{value.astimezone(LOCAL_TIME):%d/%m/%Y %H:%M:%S}"


def job_seconds(job: Job, checked_at: datetime, now: datetime) -> int | None:
    """Segundos que duró el job o, si sigue activo, los que lleva hasta ahora.

    SAP envía ElapsedSecs solo en los jobs activos; en los terminados llega en 0,
    así que la duración sale del inicio y el fin. En un job activo se suma el
    tiempo desde la consulta, para no depender de que los relojes coincidan.
    """
    if job.start is None:
        return None
    if job.end is not None:
        return max(int((job.end - job.start).total_seconds()), 0)
    if job.status == "R" and job.elapsed_secs is not None:
        return job.elapsed_secs + max(int((now - checked_at).total_seconds()), 0)
    return job.elapsed_secs


def duration_alert(job: Job, seconds: int | None) -> str | None:
    """Color de aviso del contador de un job activo: amarillo desde 30 s, rojo desde 1 min."""
    if job.status != "R" or seconds is None:
        return None
    if seconds >= DURATION_RED_SECS:
        return "red"
    return "yellow" if seconds >= DURATION_YELLOW_SECS else None


def duration(seconds: int | None) -> str:
    if seconds is None:
        return "—"
    days, rest = divmod(seconds, 86_400)
    hours, rest = divmod(rest, 3_600)
    minutes, secs = divmod(rest, 60)
    clock = f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{days} d {clock}" if days else clock


def theme_mode() -> str:
    """Modo del tema que está mostrando el navegador: «dark» o «light»."""
    return "light" if st.context.theme.type == "light" else "dark"


def log_out() -> None:
    """Cierra la sesión: olvida lo consultado y manda borrar el pase guardado en el navegador."""
    for key in ("login_user", "snapshot", "query_signature", "live_tenant"):
        st.session_state.pop(key, None)
    st.session_state["logged_out"] = True
    st.session_state["login_cookie"] = {"clear": True}


def show_login_form(access: login.Access) -> None:
    """Formulario de usuario y contraseña. Si son correctos, inicia la sesión."""
    with st.container(key="login_card"):
        st.html('<div class="fiori-title">Iniciar sesión</div>')
        with st.form("login_form", border=False):
            user = st.text_input("Usuario", autocomplete="username")
            password = st.text_input("Contraseña", type="password", autocomplete="current-password")
            submitted = st.form_submit_button("Iniciar sesión", type="primary")
        if not submitted:
            return
        client = login.client_id()
        wait = login.wait_seconds(client, login.now())
        if wait:
            st.error(f"Demasiados intentos fallidos. Esperá {wait} segundos y volvé a intentar.")
            return
        if not login.check(access, user, password):
            login.record_failure(client, login.now())
            st.error("Usuario o contraseña incorrectos.")
            return
        login.record_success(client)
    st.session_state["login_user"] = access.user
    st.session_state.pop("logged_out", None)
    # El pase se guarda en el navegador en la próxima ejecución, para sobrevivir a una recarga.
    st.session_state["login_cookie"] = {"set": login.issue_token(access, login.now())}
    st.rerun()


def require_login(shell_bar) -> tuple[bool, str | None]:
    """Si se puede mostrar el monitor y, cuando hay login, el usuario con la sesión iniciada.

    La sesión de una pestaña abierta no se corta. El pase del navegador solo decide
    si al recargar o volver a entrar hace falta la contraseña.
    """
    try:
        access = login.settings(os.environ)
    except ValueError as exc:
        st.error(str(exc))
        return False, None
    if access is None:
        return True, None
    state = st.session_state
    action = state.pop("login_cookie", {})
    with shell_bar:
        stored = login.browser_session(
            set_token=action.get("set"), clear=bool(action.get("clear")), max_age=access.seconds,
        )
    if state.get("login_user") == access.user:
        return True, access.user
    if not state.get("logged_out") and login.valid_token(access, stored, login.now()):
        state["login_user"] = access.user
        return True, access.user
    show_login_form(access)
    return False, None


def show_alert_settings() -> None:
    """Límite de minutos de los avisos por correo. Solo aparece si el correo está configurado."""
    mail = alertas.mail_settings(os.environ)
    if mail is None:
        return
    # Los valores son de toda la app, no de esta sesión: se muestran siempre los guardados.
    st.session_state["alert_enabled"] = alertas.read_enabled()
    st.session_state["alert_minutes"] = alertas.read_minutes()

    def save_enabled() -> None:
        alertas.write_enabled(bool(st.session_state["alert_enabled"]))

    def save() -> None:
        alertas.write_minutes(int(st.session_state["alert_minutes"]))

    st.toggle(
        "Avisos por correo", key="alert_enabled", on_change=save_enabled,
        help="Apagado, no se envía ningún correo. Vale para todos los usuarios. "
             "Al reiniciar o desplegar la app vuelve a encendido.",
    )
    st.number_input(
        "Avisar por correo si un job corre más de (minutos)", min_value=1, max_value=alertas.MAX_MINUTES,
        step=1, key="alert_minutes", on_change=save,
        help=f"Vale para todos los jobs y sistemas. Al reiniciar o desplegar la app vuelve a "
             f"{alertas.DEFAULT_MINUTES} minutos.",
    )
    st.session_state["alert_excluded"] = ", ".join(alertas.read_excluded())

    def save_excluded() -> None:
        alertas.write_excluded(st.session_state["alert_excluded"])

    st.text_input(
        "No avisar por estos jobs", key="alert_excluded", on_change=save_excluded,
        placeholder="Ninguno", max_chars=2000,
        help="Nombres de job separados por coma; * funciona como comodín, por ejemplo ZFI_CIERRE, ZMM*. "
             "Vale para todos los sistemas. Al reiniciar o desplegar la app la lista se vacía.",
    )
    if not st.session_state["alert_enabled"]:
        st.caption("Los avisos por correo están apagados: no se envía nada hasta que se enciendan.")
        return
    recipients = "1 destinatario" if len(mail.recipients) == 1 else f"{len(mail.recipients)} destinatarios"
    interval = alertas.interval_text(alertas.check_seconds(os.environ))
    st.caption(
        f"Se revisa cada {interval}. Mientras un job siga corriendo por encima del límite, "
        f"se envía un correo en cada revisión, a {recipients}."
    )


def show_shell_bar(shell_bar, user: str | None, allowed: bool) -> None:
    """Barra superior fija: estilos, nombre de la app y engranaje de configuración."""
    mode = theme_mode()
    # Los estilos y el script van dentro de la shell bar, que es fija: así no ocupan
    # lugar en la página.
    shell_bar.html(PAGE_STYLE + THEME_VARIABLES[mode])
    shell_bar.html(SHELL_BAR)
    with st.container(key="shell_actions"):
        with st.popover("", icon=":material/settings:", type="tertiary", help="Configuración"):
            choice = st.radio(
                "Tema", list(THEME_LABELS), index=list(THEME_LABELS).index(mode),
                format_func=THEME_LABELS.get, key="theme_choice", horizontal=True,
                help="El cambio recarga la página y se recuerda en este navegador.",
            )
            if allowed:
                show_alert_settings()
            if user is not None:
                st.caption(f"Sesión iniciada como {user}")
                st.button("Cerrar sesión", icon=":material/logout:", key="log_out", on_click=log_out)
    wanted = THEME_STORED_NAMES[choice] if choice != mode else ""
    shell_bar.html(THEME_SCRIPT % wanted, unsafe_allow_javascript=True)


def status_text(code: str) -> str:
    """Estado con su nombre técnico de SAP, por ejemplo «Activo (RUNNING)»."""
    label = STATUS_LABELS.get(code, code)
    return f"{label} ({STATUS_NAMES[code]})" if code in STATUS_NAMES else label


def period_text(bounds: tuple[date | None, date | None]) -> str:
    date_from, date_to = bounds
    if date_from is None or date_to is None:
        return "todas las fechas"
    if date_from == date_to:
        return f"{date_from:%d/%m/%Y}"
    return f"{date_from:%d/%m/%Y} a {date_to:%d/%m/%Y}"


def clear_snapshot() -> None:
    st.session_state.pop("snapshot", None)


@st.fragment(run_every=AUTO_REFRESH_TICK)
def auto_refresh_timer(interval: timedelta) -> None:
    last_query = st.session_state.get("last_query_at")
    if last_query is None:
        return
    next_query = last_query + interval
    if datetime.now(timezone.utc) >= next_query:
        st.session_state["auto_refresh_due"] = True
        st.rerun()
    st.caption(f"Próxima actualización automática: {next_query.astimezone(LOCAL_TIME):%H:%M:%S}")


def show_detail(selected: Job | None, seconds: Callable[[Job], int | None], live: bool) -> None:
    if selected is None:
        st.html('<div class="fiori-title">Detalle del job</div>')
        st.caption("Seleccioná una fila de la tabla para ver el detalle del job.")
        return
    mode = theme_mode()
    alert = duration_alert(selected, seconds(selected))
    status_color = STATUS_COLORS[mode].get(selected.status)
    # Cabecera de objeto al estilo Fiori: título, subtítulo y datos con su etiqueta.
    facets = (
        ("Estado", status_text(selected.status) if selected.status else selected.status_label, status_color),
        ("Inicio", local_time(selected.start), None),
        ("Fin", local_time(selected.end), None),
        ("Duración", duration(seconds(selected)), DURATION_ALERT_COLORS[mode].get(alert)),
        ("Usuario", selected.user or "—", None),
        ("Número de job (JobCount)", selected.count, None),
    )
    st.html(
        f'<div class="fiori-object-title">{escape(selected.name)}</div>'
        f'<div class="fiori-object-subtitle">{escape(selected.tenant)}</div>'
        '<div class="fiori-facets">'
        + "".join(
            '<div class="fiori-facet">'
            f'<span class="fiori-facet-label">{escape(label)}</span>'
            + (
                f'<span class="fiori-facet-value fiori-status" style="color: {color}">{escape(value)}</span>'
                if color else f'<span class="fiori-facet-value">{escape(value)}</span>'
            )
            + "</div>"
            for label, value, color in facets
        )
        + "</div>"
    )
    if selected.refreshed is not None:
        st.caption(f"Datos calculados por SAP el {local_time(selected.refreshed)}.")
    if selected.status == "R":
        if live:
            st.caption("En un job activo, la duración avanza sola desde la última consulta a SAP.")
        else:
            st.caption(
                "En un job activo, la duración corresponde al momento de la consulta. "
                "Activá la actualización automática para verla avanzar."
            )


def show_jobs(jobs: list[Job], checked_at: datetime, live: bool) -> None:
    if not jobs:
        st.info("La consulta no devolvió jobs para los filtros elegidos.")
        return
    # Sin actualización automática, la duración queda congelada en el valor de la consulta.
    now = datetime.now(timezone.utc) if live else checked_at

    def seconds(job: Job) -> int | None:
        return job_seconds(job, checked_at, now)

    with st.container(key="jobs_card"):
        selected = show_list(jobs, seconds)
    with st.container(key="detail_panel"):
        show_detail(selected, seconds, live)


def table_rows(jobs: list[Job], seconds: Callable[[Job], int | None], mode: str) -> list[dict]:
    """Filas de la tabla Fiori: textos, colores de estado y valores para ordenar."""
    rows = []
    for job in jobs:
        elapsed = seconds(job)
        alert = duration_alert(job, elapsed)
        colors = {"status": STATUS_COLORS[mode].get(job.status)}
        if alert:
            colors["duration"] = DURATION_ALERT_COLORS[mode][alert]
        rows.append({
            "key": job.key,
            "name": job.name,
            "count": job.count,
            "status": status_text(job.status) if job.status else job.status_label,
            "user": job.user,
            "start": local_time(job.start),
            "end": local_time(job.end),
            "duration": duration(elapsed),
            "colors": {column: color for column, color in colors.items() if color},
            "sort": {
                "start": job.start.isoformat() if job.start else None,
                "end": job.end.isoformat() if job.end else None,
                "duration": elapsed,
            },
        })
    return rows


def jobs_csv(rows: list[dict]) -> bytes:
    """Los jobs cargados en CSV, con BOM para que Excel lea bien los acentos."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";", lineterminator="\r\n")
    writer.writerow(["Job", "Número", *(column["label"] for column in TABLE_COLUMNS[1:])])
    for row in rows:
        writer.writerow([row["name"], row["count"], *(row[column["id"]] for column in TABLE_COLUMNS[1:])])
    return buffer.getvalue().encode("utf-8-sig")


def show_list(jobs: list[Job], seconds: Callable[[Job], int | None]) -> Job | None:
    """Título y tabla. Devuelve el job seleccionado en la tabla."""
    title_column, export_column = st.columns([5, 1], vertical_alignment="center")
    filtered = sorted(
        jobs, key=lambda x: (x.start or datetime.min.replace(tzinfo=timezone.utc), x.count), reverse=True,
    )
    # Título de tabla al estilo Fiori, con el número de jobs.
    title_column.html(f'<div class="fiori-title">Jobs <span>({len(filtered)})</span></div>')
    rows = table_rows(filtered, seconds, theme_mode())
    export_column.container(horizontal=True, horizontal_alignment="right").download_button(
        "Exportar", jobs_csv(rows), file_name="jobs.csv", mime="text/csv", type="tertiary",
        icon=":material/download:", on_click="ignore",
        help="Descarga los jobs cargados en un archivo CSV.",
    )
    # La selección es por job (nombre y número) y cada cliente tiene su propia tabla:
    # así una fila elegida nunca queda apuntando a un job de otro sistema.
    tenant = hashlib.sha1(filtered[0].tenant.encode("utf-8")).hexdigest()[:12]
    selected_key = fiori_table(TABLE_COLUMNS, rows, key=f"jobs_table_{tenant}")
    return next((x for x in filtered if x.key == selected_key), None)


def apply_link(tenants: Mapping) -> None:
    """Abre el monitor filtrado por el job de un correo de aviso (?sistema=…&job=…).

    Elige el sistema, carga el nombre del job, busca en todas las fechas y ejecuta la
    consulta. Se aplica una sola vez por visita: después se puede cambiar cualquier filtro.
    """
    system = st.query_params.get(alertas.SYSTEM_PARAMETER, "")
    job_name = st.query_params.get(alertas.JOB_PARAMETER, "").strip()
    link = (system, job_name)
    if not system or not job_name or st.session_state.get("applied_link") == link:
        return
    st.session_state["applied_link"] = link
    if system not in tenants:
        st.session_state["link_warning"] = "El enlace apunta a un sistema que ya no está disponible en este monitor."
        return
    # Los filtros del enlace son el valor inicial de campos nuevos (cambia su key). Así el
    # navegador los muestra siempre igual a como se consultan; pisar el valor de un campo
    # ya dibujado puede dejar en pantalla uno distinto del que se usó.
    st.session_state["filter_defaults"] = {
        "tenant": system, "period": ALL_DATES, "statuses": [], "job_name": job_name[:JOB_NAME_LENGTH],
    }
    st.session_state["filters_version"] = st.session_state.get("filters_version", 0) + 1
    st.session_state["link_query"] = True


def load_tenants(destination_credentials: dict | None) -> Mapping:
    if destination_credentials is not None:
        # En Cloud Foundry, los clientes son las destinations de la subcuenta.
        try:
            tenants = destination_tenants(destination_credentials)
        except ValueError as exc:
            st.error(f"No se pudo leer la lista de clientes: {exc}")
            st.stop()
        if not tenants:
            st.info(
                "No hay clientes configurados. En el BTP Cockpit, creá una destination "
                f"con la propiedad {destinations.NAME_PROPERTY} y recargá la página."
            )
            st.stop()
        return tenants
    try:
        tenants = st.secrets.get("systems", {})
    except FileNotFoundError as exc:
        if isinstance(exc.__cause__, tomllib.TOMLDecodeError):
            st.error(
                "El archivo .streamlit/secrets.toml tiene un error de formato TOML. "
                "Revisá las comillas y usá una sección distinta para cada sistema, "
                'por ejemplo [systems.cliente_prd] o [systems."Cliente S.A. - PRD"].'
            )
            st.stop()
        tenants = {}
    if not tenants:
        st.info("Creá .streamlit/secrets.toml con secrets.example.toml como plantilla. Luego reiniciá la app.")
        st.stop()
    return tenants


def main() -> None:
    # Ícono de la pestaña del navegador: el logo de SAP en lugar del de Streamlit.
    st.set_page_config(
        page_title="Monitor de jobs SAP", layout="wide",
        page_icon=str(Path(__file__).with_name("static") / "sap-logo.svg"),
    )
    shell_bar = st.container(key="shell_bar")
    allowed, user = require_login(shell_bar)
    show_shell_bar(shell_bar, user, allowed)
    if not allowed:
        return
    # Cabecera de un List Report: título con el botón Ir a la derecha y, debajo, la
    # barra de filtros en una grilla de cuatro columnas.
    page_header = st.container(key="page_header")
    title_column, button_column = page_header.columns([6, 1], vertical_alignment="center")
    title_column.title("Jobs de fondo", anchor=False)
    auto_refresh_due = st.session_state.pop("auto_refresh_due", False)

    try:
        destination_credentials = destinations.service_credentials()
        connectivity = destinations.connectivity_credentials()
    except ValueError as exc:
        st.error(str(exc))
        st.stop()
    tenants = load_tenants(destination_credentials)

    def format_tenant(key: str) -> str:
        tenant_config = tenants[key]
        if not isinstance(tenant_config, Mapping):
            return key
        name = tenant_config.get("name", key)
        environment = tenant_config.get("environment", "")
        return f"{name} · {environment}" if environment else name

    apply_link(tenants)
    if "link_warning" in st.session_state:
        st.warning(st.session_state.pop("link_warning"))
    defaults = st.session_state.get("filter_defaults", {})
    version = st.session_state.get("filters_version", 0)
    # Un sistema elegido antes puede haber dejado de existir (destination borrada u oculta).
    if st.session_state.get(f"tenant_{version}") not in tenants:
        st.session_state.pop(f"tenant_{version}", None)
    query_bar = page_header.container(key="filter_bar")
    tenant_column, period_column, status_column, name_column = query_bar.columns(4)
    tenant_options = list(tenants)
    tenant = tenant_column.selectbox(
        "Cliente y ambiente", tenant_options, format_func=format_tenant, key=f"tenant_{version}",
        index=tenant_options.index(defaults["tenant"]) if defaults.get("tenant") in tenants else 0,
    )
    if tenant is None:
        clear_snapshot()
        st.info("Seleccioná un cliente y ambiente para consultar.")
        return
    if st.session_state.get("live_tenant") != tenant:
        clear_snapshot()
        st.session_state["live_tenant"] = tenant
    config = tenants[tenant]
    if not isinstance(config, Mapping):
        st.error("Configurá los datos del sistema en su propia sección TOML.")
        st.stop()
    tenant_label = format_tenant(tenant)

    period = period_column.selectbox(
        "Período (fecha de inicio)", PERIODS, key=f"period_{version}",
        index=PERIODS.index(defaults.get("period", PERIODS[0])),
    )
    statuses = tuple(status_column.multiselect(
        "Estado en SAP", list(STATUS_LABELS), format_func=status_text, placeholder="Todos",
        default=defaults.get("statuses", []), key=f"statuses_{version}",
        help="Elegí uno o más estados. Sin elegir ninguno se consultan todos.",
    ))
    # La key marca el campo como obligatorio en fiori.css (asterisco de Fiori).
    job_name = name_column.text_input(
        "Nombre del job", value=defaults.get("job_name", ""), max_chars=JOB_NAME_LENGTH,
        placeholder="Por ejemplo Z* o ZY*", key=f"job_name_{version}",
        help="Obligatorio. Nombre como aparece en SM37. Usá * como comodín: Z* trae los jobs que empiezan con Z.",
    ).strip()
    query = button_column.container(horizontal=True, horizontal_alignment="right").button("Ir", type="primary")
    # Al llegar desde el enlace de un correo, la consulta se ejecuta sola.
    if st.session_state.pop("link_query", False):
        query = True

    limit_column, refresh_column, from_column, to_column = query_bar.columns(4)
    limit = limit_column.selectbox(
        "Cantidad de jobs", JOB_LIMITS,
        format_func=lambda count: f"Últimos {count}" if count else "Todos",
        help="Trae de SAP solo los jobs más recientes por fecha y hora de inicio.",
    ) or None
    refresh_label = refresh_column.selectbox(
        "Actualización automática", list(AUTO_REFRESH_INTERVALS), key="auto_refresh",
        help="Repite la consulta con el mismo cliente, período y filtros.",
    )
    custom_from = custom_to = None
    today = datetime.now(LOCAL_TIME).date()
    if period == CUSTOM_RANGE:
        custom_from = from_column.date_input("Fecha desde", today, format="DD/MM/YYYY", key="from_date")
        custom_to = to_column.date_input("Fecha hasta", today, format="DD/MM/YYYY", key="to_date")
    if period == ALL_DATES:
        query_bar.caption("Sin filtro de fecha se incluyen los jobs planificados que todavía no empezaron.")

    # Cambiar la consulta descarta los resultados anteriores y detiene las actualizaciones.
    signature = (tenant, period, statuses, job_name, custom_from, custom_to, limit)
    if st.session_state.get("query_signature") != signature:
        clear_snapshot()
        st.session_state["query_signature"] = signature

    refresh_interval = AUTO_REFRESH_INTERVALS[refresh_label]
    # La actualización automática solo repite una consulta que ya tiene resultados.
    auto_query = (
        not query and auto_refresh_due and refresh_interval is not None
        and "snapshot" in st.session_state
    )
    if query or auto_query:
        if query:
            clear_snapshot()
        st.session_state["last_query_at"] = datetime.now(timezone.utc)
        try:
            name_pattern = job_name_pattern(job_name)
            bounds = date_bounds(period, datetime.now(LOCAL_TIME).date(), custom_from, custom_to)
            with st.spinner(f"Consultando {tenant_label}…"):
                if destination_credentials is not None:
                    connection = destinations.resolve(destination_credentials, connectivity, config["destination"])
                else:
                    connection = local_connection(config)
                progress = st.progress(0, text="Cargando jobs…")
                # Total de jobs que cumplen los filtros en SAP, aunque se traigan menos.
                matching = None

                def update_progress(loaded: int, total: int | None) -> None:
                    nonlocal matching
                    matching = total
                    if total is not None and limit is not None:
                        total = min(total, limit)
                    fraction = min(loaded / total, 1.0) if total else 0.0
                    detail = f"{loaded} de {total}" if total is not None else str(loaded)
                    progress.progress(fraction, text=f"Cargando jobs: {detail}")

                # Datos de jobs que SAP devolvió y no se pudieron interpretar.
                problems: list[str] = []
                try:
                    jobs = fetch_jobs(
                        connection, tenant_label, job_name=name_pattern, statuses=statuses,
                        date_from=bounds[0], date_to=bounds[1], limit=limit,
                        on_progress=update_progress, problems=problems,
                    )
                finally:
                    progress.empty()
            st.session_state["snapshot"] = (datetime.now(timezone.utc), jobs, bounds, matching, problems)
        except ValueError as exc:
            if auto_query:
                st.warning(f"No se pudo actualizar automáticamente: {exc} Se muestran los datos anteriores.")
            else:
                st.error(str(exc))

    snapshot = st.session_state.get("snapshot")
    if snapshot is None:
        return
    checked_at, jobs, bounds, matching, problems = snapshot
    if problems:
        # Un dato raro no impide ver la lista: se avisa con un ejemplo para poder revisarlo en SAP.
        if len(problems) == 1:
            summary = "SAP devolvió un dato que no se pudo interpretar; en la tabla aparece vacío o sin hora."
        else:
            summary = (
                f"SAP devolvió {len(problems)} datos que no se pudieron interpretar; "
                "en la tabla aparecen vacíos o sin hora."
            )
        st.warning(f"{summary} Ejemplo: {problems[0]}")
    with st.container(key="query_info", horizontal=True, gap="medium"):
        st.caption(f"Datos cargados el {local_time(checked_at)} (hora de Paraguay)")
        if matching is not None and matching > len(jobs):
            st.caption(f"Jobs cargados: {len(jobs)} de {matching}, los más recientes.")
        else:
            st.caption(f"Jobs cargados: {len(jobs)}.")
        st.caption(f"Fecha de inicio: {period_text(bounds)}")
        if refresh_interval is not None:
            auto_refresh_timer(refresh_interval)
    # Con actualización automática y jobs activos, la tabla se redibuja cada segundo para
    # que la duración avance entre consultas. Sin ella, la duración queda congelada.
    live = refresh_interval is not None and any(x.status == "R" for x in jobs)
    st.fragment(show_jobs, run_every=LIVE_DURATION_TICK if live else None)(jobs, checked_at, live)


if __name__ == "__main__":
    main()
