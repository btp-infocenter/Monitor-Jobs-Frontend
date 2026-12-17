"""Acceso al monitor con un usuario y una contraseña propios.

El usuario y la contraseña son variables de la app en BTP (MONITOR_USUARIO y
MONITOR_CLAVE); no están en el código. Quien inicia sesión recibe un pase firmado
que se guarda en una cookie del navegador, para no pedir la contraseña en cada
recarga. El pase vence a las horas indicadas (8 por defecto) y deja de valer en
cuanto cambia la contraseña, porque la firma se calcula con ella.
"""

import hashlib
import hmac
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import streamlit as st

USER_VARIABLE = "MONITOR_USUARIO"
PASSWORD_VARIABLE = "MONITOR_CLAVE"
HOURS_VARIABLE = "MONITOR_SESION_HORAS"
DEFAULT_HOURS = 8.0
COOKIE = "monitor_jobs_sesion"
# Después de MAX_FAILURES errores seguidos desde un mismo origen, hay que esperar.
MAX_FAILURES = 5
BLOCK_SECONDS = 30
# Orígenes distintos que se recuerdan a la vez para contar errores.
TRACKED_CLIENTS = 1000


@dataclass(frozen=True)
class Access:
    """Credenciales configuradas y duración de la sesión."""

    user: str
    password: str
    hours: float = DEFAULT_HOURS

    @property
    def seconds(self) -> int:
        return int(self.hours * 3600)


def settings(environ: Mapping[str, str]) -> Access | None:
    """Configuración del acceso, o None si el monitor corre sin login.

    En BTP el login es obligatorio: si faltan las variables se lanza ValueError y
    nadie entra. En una máquina local solo se pide login si las variables están.
    """
    user = environ.get(USER_VARIABLE, "").strip()
    password = environ.get(PASSWORD_VARIABLE, "")
    if not user or not password:
        if "VCAP_APPLICATION" in environ:
            raise ValueError(
                f"El acceso no está configurado. Cargá las variables {USER_VARIABLE} y "
                f"{PASSWORD_VARIABLE} de la app en el BTP Cockpit y reiniciala."
            )
        return None
    try:
        hours = float(environ.get(HOURS_VARIABLE, "") or DEFAULT_HOURS)
    except ValueError:
        hours = DEFAULT_HOURS
    return Access(user, password, hours if 0 < hours <= 24 * 30 else DEFAULT_HOURS)


def check(access: Access, user: str, password: str) -> bool:
    """Si el usuario y la contraseña son los configurados. No revela cuál falló."""
    same_user = hmac.compare_digest(user.strip().encode("utf-8"), access.user.encode("utf-8"))
    same_password = hmac.compare_digest(password.encode("utf-8"), access.password.encode("utf-8"))
    return same_user and same_password


def _signature(access: Access, expires: int) -> str:
    # La clave de firma sale de la contraseña: al cambiarla, los pases anteriores dejan de valer.
    key = hashlib.sha256(f"monitor-jobs|{access.user}|{access.password}".encode("utf-8")).digest()
    return hmac.new(key, f"{access.user}|{expires}".encode("utf-8"), hashlib.sha256).hexdigest()


def issue_token(access: Access, now: float) -> str:
    """Pase firmado que vence a las horas configuradas desde ahora."""
    expires = int(now) + access.seconds
    return f"{expires}.{_signature(access, expires)}"


def valid_token(access: Access, token: object, now: float) -> bool:
    """Si el pase es auténtico, corresponde a la contraseña actual y no venció."""
    if not isinstance(token, str):
        return False
    expires, _, signature = token.partition(".")
    if not expires.isascii() or not expires.isdecimal() or not signature:
        return False
    if int(expires) <= now or int(expires) > now + access.seconds:
        return False
    return hmac.compare_digest(signature.encode("utf-8"), _signature(access, int(expires)).encode("utf-8"))


# Errores de contraseña por origen: {origen: (errores seguidos, hora hasta la que espera)}.
# Vive en la memoria de la app: se reinicia con ella, y alcanza porque hay una sola instancia.
_failures: dict[str, tuple[int, float]] = {}


def wait_seconds(client: str, now: float) -> int:
    """Segundos que ese origen todavía tiene que esperar para volver a intentar."""
    blocked_until = _failures.get(client, (0, 0.0))[1]
    return max(0, int(blocked_until - now + 0.999))


def record_failure(client: str, now: float) -> None:
    count = _failures.get(client, (0, 0.0))[0] + 1
    if count >= MAX_FAILURES:
        _failures[client] = (0, now + BLOCK_SECONDS)
    else:
        _failures[client] = (count, 0.0)
    while len(_failures) > TRACKED_CLIENTS:
        _failures.pop(next(iter(_failures)))


def record_success(client: str) -> None:
    _failures.pop(client, None)


def client_id() -> str:
    """Origen del pedido, para contar los errores por separado. Detrás del approuter es X-Forwarded-For."""
    try:
        forwarded = st.context.headers.get("X-Forwarded-For", "")
        candidates = (forwarded.split(",")[0].strip() if isinstance(forwarded, str) else "", st.context.ip_address)
    except Exception:  # sin un pedido del navegador (por ejemplo, en pruebas)
        candidates = ()
    # Si no se puede saber el origen, todos comparten un mismo contador.
    return next((value for value in candidates if isinstance(value, str) and value), "desconocido")


_browser = st.components.v2.component(
    "monitor_jobs_sesion",
    js=(Path(__file__).with_name("login.js")).read_text(encoding="utf-8"),
)


def browser_session(set_token: str | None = None, clear: bool = False, max_age: int = 0) -> str | None:
    """Lee, guarda o borra el pase en la cookie del navegador.

    Devuelve el pase guardado, "" si no hay ninguno, o None mientras el navegador
    todavía no contestó (la primera vez que se dibuja la página).
    """
    result = _browser(
        key="monitor_jobs_sesion",
        data={"name": COOKIE, "set": set_token, "clear": clear, "maxAge": max_age},
        default={"token": None},
        on_token_change=lambda: None,
    )
    return result.token


def now() -> float:
    return time.time()
