"""Avisos por correo cuando un job lleva demasiado tiempo en ejecución.

Es un proceso aparte de la pantalla (ver start.sh): corre todo el tiempo en BTP,
aunque nadie tenga el monitor abierto. Cada pocos minutos consulta los jobs activos
de cada sistema y envía un correo cuando alguno supera el límite de minutos. Mientras
el job siga corriendo, el aviso se repite en cada revisión. Cada job lleva un enlace
que abre el monitor filtrado por ese job. Si no puede consultar un sistema varias
veces seguidas, también avisa, para que el silencio no se confunda con «todo bien».

La cuenta que envía, los destinatarios y cada cuánto se revisa son variables de la
app en BTP. El límite de minutos, el interruptor que apaga los avisos y la lista de
jobs por los que no se avisa se cambian desde la pantalla y se guardan en un archivo
del contenedor: al reiniciar o desplegar la app vuelven a DEFAULT_MINUTES, a encendido
y a una lista vacía.
"""

import json
import os
import smtplib
import ssl
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from email.message import EmailMessage
from html import escape
from pathlib import Path
from urllib.parse import quote

import destinations
from jobs import SAP_TIME, Job, fetch_jobs, name_matches

USER_VARIABLE = "MONITOR_CORREO_USUARIO"
PASSWORD_VARIABLE = "MONITOR_CORREO_CLAVE"
RECIPIENTS_VARIABLE = "MONITOR_CORREO_DESTINATARIOS"
SERVER_VARIABLE = "MONITOR_CORREO_SERVIDOR"
PORT_VARIABLE = "MONITOR_CORREO_PUERTO"
DEFAULT_SERVER = "smtp.gmail.com"
DEFAULT_PORT = 587
SMTP_TIMEOUT = 30

DEFAULT_MINUTES = 5
MAX_MINUTES = 24 * 60
# Tope de nombres en la lista de jobs por los que no se avisa.
MAX_EXCLUDED = 100
# Cada cuánto se revisan los sistemas. Un job que supera el límite y termina entre dos
# revisiones no se detecta, así que conviene un intervalo corto. Se cambia con la
# variable MONITOR_REVISION_MINUTOS, que admite decimales (0.5 son 30 segundos).
INTERVAL_VARIABLE = "MONITOR_REVISION_MINUTOS"
DEFAULT_CHECK_SECONDS = 300
MIN_CHECK_SECONDS = 15
MAX_CHECK_SECONDS = 3600
# Revisiones fallidas seguidas de un sistema antes de avisar que no se lo puede consultar.
FAILURES_BEFORE_ALERT = 3
# El límite de minutos elegido en la pantalla, compartido con este proceso.
SETTINGS_FILE = Path(os.environ.get("MONITOR_AJUSTES") or Path(tempfile.gettempdir()) / "monitor_jobs_ajustes.json")
SYSTEM_LIST = "la lista de sistemas"

# Un sistema a revisar: su nombre visible, cómo traer sus jobs activos y su nombre
# técnico (el de la destination), que es el que usa el enlace al monitor.
System = tuple[str, Callable[[], list[Job]], str]
# Un job demorado: el job, los segundos que lleva y si ya se había avisado antes.
Late = tuple[Job, int, bool]
# Dirección pública del monitor (la define el despliegue) y parámetros del enlace.
URL_VARIABLE = "APPROUTER_URL"
SYSTEM_PARAMETER = "sistema"
JOB_PARAMETER = "job"


@dataclass(frozen=True)
class Mail:
    """Cuenta que envía los avisos y quiénes los reciben."""

    user: str
    password: str
    recipients: tuple[str, ...]
    server: str = DEFAULT_SERVER
    port: int = DEFAULT_PORT


def mail_settings(environ: Mapping[str, str]) -> Mail | None:
    """Configuración del correo, o None si faltan datos y los avisos quedan desactivados."""
    user = environ.get(USER_VARIABLE, "").strip()
    password = environ.get(PASSWORD_VARIABLE, "")
    recipients = tuple(
        address for address in (part.strip() for part in environ.get(RECIPIENTS_VARIABLE, "").replace(";", ",").split(","))
        if address
    )
    if not user or not password.strip() or not recipients:
        return None
    try:
        port = int(environ.get(PORT_VARIABLE, "") or DEFAULT_PORT)
    except ValueError:
        port = DEFAULT_PORT
    return Mail(user, password, recipients, environ.get(SERVER_VARIABLE, "").strip() or DEFAULT_SERVER, port)


def check_seconds(environ: Mapping[str, str]) -> int:
    """Segundos entre revisiones según la variable de la app; si falta o no es válida, 5 minutos."""
    try:
        seconds = round(float(environ.get(INTERVAL_VARIABLE, "").strip().replace(",", ".")) * 60)
    except (ValueError, OverflowError):  # texto que no es un número, o infinito
        return DEFAULT_CHECK_SECONDS
    return seconds if MIN_CHECK_SECONDS <= seconds <= MAX_CHECK_SECONDS else DEFAULT_CHECK_SECONDS


def interval_text(seconds: int) -> str:
    """El intervalo en palabras: «5 minutos», «1 minuto», «30 segundos»."""
    if seconds % 60:
        return f"{seconds} segundos"
    return "1 minuto" if seconds == 60 else f"{seconds // 60} minutos"


def monitor_url(environ: Mapping[str, str]) -> str:
    """Dirección pública del monitor, o "" si no se conoce (por ejemplo, en una máquina local)."""
    url = environ.get(URL_VARIABLE, "").strip().rstrip("/")
    return url if url.startswith(("https://", "http://")) else ""


def monitor_link(url: str, system_key: str, job_name: str) -> str:
    """Enlace que abre el monitor con ese sistema y ese job ya filtrados, o "" si no hay dirección."""
    if not url or not system_key:
        return ""
    return f"{url}/?{SYSTEM_PARAMETER}={quote(system_key, safe='')}&{JOB_PARAMETER}={quote(job_name, safe='')}"


def valid_minutes(value: object) -> int | None:
    if type(value) is int and 1 <= value <= MAX_MINUTES:
        return value
    return None


def _saved(path: Path) -> dict:
    """Lo guardado desde la pantalla; vacío si no hay archivo o no se puede leer."""
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return saved if isinstance(saved, dict) else {}


def _save(path: Path, **changes: object) -> None:
    """Guarda un ajuste sin perder los demás."""
    settings = {**_saved(path), **changes}
    # Se escribe en un archivo aparte y se reemplaza: el otro proceso nunca lee uno a medias.
    partial = path.with_name(path.name + ".tmp")
    partial.write_text(json.dumps(settings), encoding="utf-8")
    os.replace(partial, path)


def read_minutes(path: Path = SETTINGS_FILE) -> int:
    """Minutos de ejecución a partir de los que se avisa. Si no hay nada guardado, DEFAULT_MINUTES."""
    return valid_minutes(_saved(path).get("minutes")) or DEFAULT_MINUTES


def write_minutes(minutes: int, path: Path = SETTINGS_FILE) -> None:
    if valid_minutes(minutes) is None:
        raise ValueError(f"El límite debe ser un número entero de minutos entre 1 y {MAX_MINUTES}.")
    _save(path, minutes=minutes)


def read_enabled(path: Path = SETTINGS_FILE) -> bool:
    """Si los avisos están encendidos. Lo están salvo que se los haya apagado desde la pantalla."""
    return _saved(path).get("enabled") is not False


def write_enabled(enabled: bool, path: Path = SETTINGS_FILE) -> None:
    _save(path, enabled=bool(enabled))


def parse_excluded(text: str) -> list[str]:
    """Nombres de job de una lista separada por comas, punto y coma o saltos de línea.

    Van en mayúsculas, como los guarda SAP, y admiten * como comodín. Se descartan los
    repetidos y los que son solo comodines, que dejarían sin avisos a todos los jobs.
    """
    names = (part.strip().upper() for part in text.replace(";", ",").replace("\n", ",").split(","))
    return list(dict.fromkeys(name for name in names if name.replace("*", "")))[:MAX_EXCLUDED]


def read_excluded(path: Path = SETTINGS_FILE) -> list[str]:
    """Jobs por los que no se avisa. Si no hay nada guardado, ninguno."""
    saved = _saved(path).get("excluded")
    if not isinstance(saved, list):
        return []
    return parse_excluded(",".join(name for name in saved if isinstance(name, str)))


def write_excluded(text: str, path: Path = SETTINGS_FILE) -> None:
    _save(path, excluded=parse_excluded(text))


def is_excluded(name: str, excluded: list[str]) -> bool:
    return any(name_matches(pattern, name.upper()) for pattern in excluded)


def running_seconds(job: Job, now: datetime) -> int | None:
    """Segundos que lleva corriendo un job activo: lo que informa SAP o, si falta, desde su inicio."""
    if job.elapsed_secs is not None:
        return job.elapsed_secs
    if job.start is None:
        return None
    return max(int((now - job.start).total_seconds()), 0)


def duration_text(seconds: int) -> str:
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours} h {minutes:02d} min" if hours else f"{minutes} min {secs:02d} s"


def _header(text: str) -> str:
    """Texto de SAP apto para un encabezado de correo: en una sola línea."""
    return " ".join(text.split())


# Colores del correo: los de Fiori Horizon en modo claro, que se leen bien en cualquier cliente.
MAIL_FONT = "font-family:Arial,Helvetica,sans-serif;"
MAIL_TEXT = "#1d2d3e"
MAIL_LABEL = "#556b82"
MAIL_BORDER = "#d9d9d9"
# Azul de SAP: encabezado y botón.
MAIL_BRAND = "#0070f2"
# Naranja de advertencia: la etiqueta del correo de jobs y el borde de cada tarjeta.
MAIL_CRITICAL = "#e76500"
# El rojo queda solo para lo que es un problema: el tiempo en ejecución y los errores.
MAIL_NEGATIVE = "#aa0808"


def _html_page(tag: str, color: str, title: str, intro: str, content: str, notes: list[str]) -> str:
    """Correo con el aspecto del monitor. Usa tablas y estilos en línea, que es lo que
    entienden los programas de correo. Todo texto que llega acá ya está escapado."""
    footer = "".join(f'<p style="margin:0 0 4px;">{note}</p>' for note in notes)
    return (
        '<!DOCTYPE html><html lang="es"><body style="margin:0;padding:0;background:#f5f6f7;">'
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        f'style="background:#f5f6f7;{MAIL_FONT}color:{MAIL_TEXT};"><tr><td align="center" style="padding:24px 12px;">'
        f'<table role="presentation" width="640" cellpadding="0" cellspacing="0" '
        f'style="width:100%;max-width:640px;background:#ffffff;border:1px solid {MAIL_BORDER};border-radius:12px;">'
        f'<tr><td style="background:{MAIL_BRAND};border-radius:12px 12px 0 0;padding:14px 24px;color:#ffffff;'
        'font-size:15px;font-weight:bold;">Monitor de jobs SAP</td></tr>'
        '<tr><td style="padding:24px 24px 4px;">'
        f'<span style="display:inline-block;padding:3px 10px;border-radius:12px;background:{color};color:#ffffff;'
        f'font-size:12px;font-weight:bold;">{tag}</span>'
        f'<h1 style="margin:14px 0 6px;font-size:20px;line-height:26px;color:{MAIL_TEXT};">{title}</h1>'
        f'<p style="margin:0;font-size:14px;line-height:20px;color:{MAIL_LABEL};">{intro}</p>'
        '</td></tr>'
        f'<tr><td style="padding:12px 24px 4px;">{content}</td></tr>'
        f'<tr><td style="padding:12px 24px 22px;font-size:12px;line-height:18px;color:{MAIL_LABEL};">{footer}</td></tr>'
        '</table></td></tr></table></body></html>'
    )


def _html_row(label: str, value: str, style: str = "") -> str:
    return (
        f'<tr><td style="padding:4px 16px 4px 0;font-size:13px;color:{MAIL_LABEL};white-space:nowrap;'
        f'vertical-align:top;">{escape(label)}</td>'
        f'<td style="padding:4px 0;font-size:14px;color:{MAIL_TEXT};{style}">{escape(value)}</td></tr>'
    )


def _message(mail: Mail, subject: str, body: str, html: str) -> EmailMessage:
    """Correo con dos versiones: HTML y, para los programas que no lo muestran, texto simple."""
    message = EmailMessage()
    message["From"] = mail.user
    message["To"] = ", ".join(mail.recipients)
    message["Subject"] = _header(subject)
    message.set_content(body)
    message.add_alternative(html, subtype="html")
    return message


def jobs_message(
    mail: Mail,
    system: str,
    late: list[Late],
    minutes: int,
    interval: int = DEFAULT_CHECK_SECONDS,
    link: Callable[[Job], str] = lambda job: "",
) -> EmailMessage:
    """Aviso de los jobs de un sistema que están por encima del límite.

    Los que ya se habían avisado van marcados como «sigue en ejecución». link
    devuelve, para cada job, la dirección que abre el monitor filtrado por él.
    """
    only_reminders = all(reminder for _, _, reminder in late)
    if len(late) == 1 and only_reminders:
        title = f"{late[0][0].name} sigue en ejecución: lleva {duration_text(late[0][1])}"
        intro = f"Un job de {system} sigue en ejecución, por encima del límite de {minutes} minutos:"
    elif len(late) == 1:
        title = f"{late[0][0].name} lleva más de {minutes} min en ejecución"
        intro = f"Un job de {system} lleva más de {minutes} minutos en ejecución:"
    elif only_reminders:
        title = f"{len(late)} jobs siguen en ejecución, por encima de {minutes} min"
        intro = f"{len(late)} jobs de {system} siguen en ejecución, por encima del límite de {minutes} minutos:"
    else:
        title = f"{len(late)} jobs llevan más de {minutes} min en ejecución"
        intro = f"{len(late)} jobs de {system} llevan más de {minutes} minutos en ejecución:"
    note = (
        f"Límite configurado: {minutes} minutos. Mientras un job siga en ejecución, "
        f"el aviso se repite en cada revisión (cada {interval_text(interval)})."
    )
    blocks = []
    cards = []
    for job, seconds, reminder in late:
        start = f"{job.start.astimezone(SAP_TIME):%d/%m/%Y %H:%M:%S}" if job.start else "—"
        state = "Sigue en ejecución" if reminder else "Superó el límite"
        address = link(job)
        blocks.append(
            f"Job:                 {job.name}\n"
            f"Estado:              {state}\n"
            f"Número (JobCount):   {job.count}\n"
            f"Usuario:             {job.user or '—'}\n"
            f"Inicio (Paraguay):   {start}\n"
            f"Tiempo en ejecución: {duration_text(seconds)}"
            + (f"\nVer en el monitor:   {address}" if address else "")
        )
        button = (
            f'<a href="{escape(address, quote=True)}" style="display:inline-block;margin-top:12px;padding:8px 16px;'
            f'background:{MAIL_BRAND};color:#ffffff;text-decoration:none;border-radius:8px;font-size:13px;'
            'font-weight:bold;">Ver en el monitor</a>'
        ) if address else ""
        cards.append(
            f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin:0 0 12px;'
            f'border:1px solid {MAIL_BORDER};border-left:4px solid {MAIL_CRITICAL};'
            'border-radius:8px;">'
            '<tr><td style="padding:14px 16px;">'
            f'<div style="font-size:16px;font-weight:bold;color:{MAIL_TEXT};word-break:break-all;">{escape(job.name)}</div>'
            f'<div style="margin-top:2px;font-size:12px;color:{MAIL_LABEL};">{state}</div>'
            '<table role="presentation" cellpadding="0" cellspacing="0" style="margin-top:8px;">'
            + _html_row("Tiempo en ejecución", duration_text(seconds), f"font-weight:bold;color:{MAIL_NEGATIVE};")
            + _html_row("Inicio (Paraguay)", start)
            + _html_row("Usuario", job.user or "—")
            + _html_row("Número (JobCount)", job.count)
            + f"</table>{button}</td></tr></table>"
        )
    body = f"{intro}\n\n" + "\n\n".join(blocks) + f"\n\n{note}\nMonitor de jobs SAP\n"
    html = _html_page(
        "Sigue en ejecución" if only_reminders else "Job demorado",
        MAIL_CRITICAL, escape(title),
        f"Sistema: <strong style=\"color:{MAIL_TEXT};\">{escape(system)}</strong>", "".join(cards), [escape(note)],
    )
    return _message(mail, f"[Monitor de jobs] {title} · {system}", body, html)


def failure_message(mail: Mail, system: str, error: str, interval: int = DEFAULT_CHECK_SECONDS) -> EmailMessage:
    """Aviso de que un sistema no se pudo consultar varias veces seguidas."""
    title = f"No se puede consultar {system}"
    intro = (
        f"El monitor no pudo consultar {system} en las últimas {FAILURES_BEFORE_ALERT} revisiones "
        f"(una cada {interval_text(interval)})."
    )
    notes = [
        "Mientras dure el problema no se pueden detectar jobs demorados en ese sistema.",
        "Este aviso se envía una sola vez; no habrá otro cuando vuelva a funcionar.",
    ]
    body = f"{intro}\n\nÚltimo error: {error}\n\n" + " ".join(notes) + "\nMonitor de jobs SAP\n"
    content = (
        f'<div style="font-size:13px;color:{MAIL_LABEL};margin:0 0 6px;">Último error</div>'
        f'<div style="padding:12px 14px;border:1px solid {MAIL_BORDER};border-left:4px solid {MAIL_NEGATIVE};'
        f'border-radius:8px;font-size:13px;line-height:19px;color:{MAIL_TEXT};word-break:break-word;">{escape(error)}</div>'
    )
    html = _html_page("Sin conexión", MAIL_NEGATIVE, escape(title), escape(intro), content, [escape(x) for x in notes])
    return _message(mail, f"[Monitor de jobs] {title}", body, html)


def send(mail: Mail, message: EmailMessage) -> None:
    """Envía por SMTP con STARTTLS (el puerto 587 de Gmail y de la mayoría de los servidores)."""
    with smtplib.SMTP(mail.server, mail.port, timeout=SMTP_TIMEOUT) as server:
        server.starttls(context=ssl.create_default_context())
        server.login(mail.user, mail.password)
        server.send_message(message)


def log(text: str) -> None:
    print(f"[alertas] {text}", flush=True)


class Watcher:
    """Una revisión de todos los sistemas por vez; recuerda qué ya avisó."""

    def __init__(
        self,
        mail: Mail,
        systems: Callable[[], list[System]],
        send_message: Callable[[Mail, EmailMessage], None] = send,
        minutes: Callable[[], int] = read_minutes,
        now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        interval: int = DEFAULT_CHECK_SECONDS,
        url: str = "",
        enabled: Callable[[], bool] = read_enabled,
        excluded: Callable[[], list[str]] = read_excluded,
    ) -> None:
        self.enabled = enabled
        self.excluded = excluded
        self.paused = False
        self.mail = mail
        self.systems = systems
        self.send_message = send_message
        self.minutes = minutes
        self.now = now
        self.interval = interval
        self.url = url
        # Jobs ya avisados, por sistema: los correos siguientes dicen «sigue en ejecución».
        # Se olvidan cuando el job deja de estar activo.
        self.notified: dict[str, set[str]] = {}
        self.failures: dict[str, int] = {}
        self.failure_notified: set[str] = set()

    def _send(self, message: EmailMessage) -> bool:
        try:
            self.send_message(self.mail, message)
        except (OSError, smtplib.SMTPException) as exc:
            # Sin el detalle del error: puede traer datos de la cuenta.
            log(f"No se pudo enviar el correo «{message['Subject']}»: {type(exc).__name__}.")
            return False
        log(f"Correo enviado: {message['Subject']}")
        return True

    def _failed(self, system: str, error: str) -> None:
        self.failures[system] = self.failures.get(system, 0) + 1
        log(f"No se pudo consultar {system} ({self.failures[system]} seguidas): {error}")
        if self.failures[system] >= FAILURES_BEFORE_ALERT and system not in self.failure_notified:
            if self._send(failure_message(self.mail, system, error, self.interval)):
                self.failure_notified.add(system)

    def _recovered(self, system: str) -> None:
        self.failures.pop(system, None)
        self.failure_notified.discard(system)

    def check(self) -> None:
        if not self.enabled():
            if not self.paused:
                log("Avisos por correo apagados desde la pantalla: no se envía nada hasta que se enciendan.")
            # Se olvida lo avisado: al encender, cada job demorado llega como un primer aviso
            # y un sistema caído se vuelve a contar desde cero.
            self.paused = True
            self.notified.clear()
            self.failures.clear()
            self.failure_notified.clear()
            return
        if self.paused:
            log("Avisos por correo encendidos de nuevo.")
            self.paused = False
        try:
            systems = self.systems()
        except ValueError as exc:
            self._failed(SYSTEM_LIST, str(exc))
            return
        self._recovered(SYSTEM_LIST)
        minutes = self.minutes()
        excluded = self.excluded()
        for system, fetch, key in systems:
            try:
                # Un job excluido se trata como si no estuviera corriendo: si después se lo
                # saca de la lista y sigue demorado, llega como un primer aviso.
                running = [job for job in fetch() if job.status == "R" and not is_excluded(job.name, excluded)]
            except ValueError as exc:
                self._failed(system, str(exc))
                continue
            self._recovered(system)
            now = self.now()
            notified = self.notified.setdefault(system, set())
            notified &= {job.key for job in running}
            late: list[Late] = []
            for job in running:
                seconds = running_seconds(job, now)
                if seconds is not None and seconds >= minutes * 60:
                    late.append((job, seconds, job.key in notified))
            if not late:
                continue
            # Un correo por revisión mientras haya jobs por encima del límite. Si el envío
            # falla, nada queda marcado y la revisión siguiente lo vuelve a intentar.
            message = jobs_message(
                self.mail, system, late, minutes, self.interval,
                link=lambda job, key=key: monitor_link(self.url, key, job.name),
            )
            if self._send(message):
                notified.update(job.key for job, _, _ in late)
        listed = {system for system, _, _ in systems}
        for system in [name for name in self.notified if name not in listed]:
            del self.notified[system]


def btp_systems() -> list[System]:
    """Los sistemas del monitor en BTP: las destinations de la subcuenta."""
    credentials = destinations.service_credentials()
    if credentials is None:
        raise ValueError("No hay un Destination service vinculado a la app.")
    connectivity = destinations.connectivity_credentials()
    systems = []
    for tenant in destinations.list_tenants(credentials).values():
        label = f"{tenant['name']} · {tenant['environment']}" if tenant["environment"] else tenant["name"]

        def fetch(name: str = tenant["destination"], label: str = label) -> list[Job]:
            connection = destinations.resolve(credentials, connectivity, name)
            return fetch_jobs(connection, label, statuses=("R",))

        systems.append((label, fetch, tenant["destination"]))
    return systems


def main() -> None:
    mail = mail_settings(os.environ)
    if mail is None:
        log(
            f"Avisos por correo desactivados: faltan {USER_VARIABLE}, {PASSWORD_VARIABLE} "
            f"o {RECIPIENTS_VARIABLE} en las variables de la app."
        )
        # El proceso sigue vivo: si terminara, start.sh reiniciaría toda la app.
        while True:
            time.sleep(3600)
    interval = check_seconds(os.environ)
    log(
        f"Avisos por correo activos: revisión cada {interval_text(interval)}, "
        f"{len(mail.recipients)} destinatario(s), servidor {mail.server}:{mail.port}."
    )
    watcher = Watcher(mail, btp_systems, interval=interval, url=monitor_url(os.environ))
    while True:
        try:
            watcher.check()
        except Exception as exc:  # una revisión fallida no debe tumbar la app
            log(f"La revisión terminó con un error inesperado: {type(exc).__name__}.")
        time.sleep(interval)


if __name__ == "__main__":
    main()
