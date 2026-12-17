"""Lectura de jobs de fondo de SAP desde el servicio OData V4 ZSD_JOB_MONITOR.

Todas las consultas son de solo lectura (GET). La URL siempre se arma con el host
configurado: las credenciales nunca viajan a un enlace recibido en una respuesta.
"""

import base64
import json
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from zoneinfo import ZoneInfo


SERVICE_PATH = "/sap/opu/odata4/sap/z_api_job_monitor_o4/srvd_a2x/sap/zsd_job_monitor/0001/JobMonitor"
# Zona horaria del sistema SAP: StartDate/StartTime y EndDate/EndTime llegan en hora
# local del sistema. LastRefresh es un timestamp UTC (AAAAMMDDhhmmss).
SAP_TIME = ZoneInfo("America/Asuncion")
# Estados de job de SAP (TBTCO-STATUS), como los muestra SM37.
STATUS_LABELS = {
    "R": "Activo",
    "F": "Finalizado",
    "A": "Cancelado",
    "Y": "Listo",
    "S": "Liberado",
    "P": "Planificado",
    "Z": "Suspendido",
}
# Nombres técnicos de SAP para los estados (campos de BTCSELECT), en el orden del ciclo de un job.
STATUS_NAMES = {
    "P": "PRELIM",
    "S": "SCHEDUL",
    "Y": "READY",
    "R": "RUNNING",
    "F": "FINISHED",
    "A": "ABORTED",
}
JOB_NAME_LENGTH = 32
TIMEOUT = 30
MAX_PAGES = 500
ERROR_BODY_LIMIT = 64_000
ERROR_MESSAGE_LIMIT = 300
PROBLEM_VALUE_LIMIT = 60
STAGE = "el servicio de jobs de SAP"
HTTP_HINTS = {
    401: "Revisá el usuario y la contraseña configurados para el sistema.",
    403: "El usuario no tiene autorización para el servicio de jobs.",
    404: "Verificá la URL del sistema y que el servicio esté publicado (/IWFND/V4_ADMIN).",
    502: "Revisá que el Cloud Connector esté conectado y exponga el host y puerto del sistema.",
    503: "Revisá que el Cloud Connector esté conectado y exponga el host y puerto del sistema.",
    504: "El sistema SAP no respondió a tiempo.",
}


@dataclass(frozen=True)
class Job:
    tenant: str
    name: str
    count: str
    user: str
    status: str
    start: datetime | None
    end: datetime | None
    elapsed_secs: int | None
    refreshed: datetime | None

    @property
    def key(self) -> str:
        """Un job se identifica por nombre y número (JobName + JobCount)."""
        return f"{self.name}/{self.count}"

    @property
    def status_label(self) -> str:
        return STATUS_LABELS.get(self.status, self.status or "Desconocido")


@dataclass(frozen=True)
class Connection:
    """Cómo llegar al sistema SAP: URL base, cabeceras de autenticación y proxy."""

    url: str
    headers: Mapping[str, str] = field(default_factory=dict)
    sap_client: str = ""
    # host:puerto del proxy del Connectivity service para sistemas on-premise.
    proxy: str = ""


class NoRedirect(HTTPRedirectHandler):
    """Las credenciales solo se envían al servidor configurado."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# Respeta los proxies del entorno (por ejemplo, el de BAS en uso local).
DIRECT = build_opener(NoRedirect())
# Sin proxies del entorno: cada solicitud define el proxy de Connectivity.
TUNNEL = build_opener(ProxyHandler({}), NoRedirect())


def https_url(value: object) -> str:
    return value if _url(value, ("https",)) else ""


def http_url(value: object) -> str:
    """URL http o https sin usuario en la URL, sin la barra final."""
    return value.rstrip("/") if _url(value, ("http", "https")) else ""


def _url(value: object, schemes: tuple[str, ...]) -> bool:
    if not isinstance(value, str):
        return False
    try:
        parsed = urlsplit(value)
        return parsed.scheme in schemes and bool(parsed.hostname) and parsed.username is None
    except ValueError:
        return False


def local_connection(config: Mapping) -> Connection:
    """Conexión directa para uso local, desde una sección de secrets.toml."""
    url = http_url(config.get("url"))
    if not url:
        raise ValueError("Revisá url en la configuración: debe empezar con http:// o https:// e incluir el host.")
    username = config.get("username", "")
    password = config.get("password", "")
    if not isinstance(username, str) or not isinstance(password, str):
        raise ValueError("Revisá username y password en la configuración.")
    headers = {}
    if username or password:
        basic = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
        headers["Authorization"] = f"Basic {basic}"
    return Connection(url, headers, sap_client(config.get("sap_client", "")))


def sap_client(value: object) -> str:
    client = str(value).strip() if isinstance(value, (str, int)) and not isinstance(value, bool) else None
    if client is None or (client and not re.fullmatch(r"\d{3}", client)):
        raise ValueError("El mandante (sap-client) debe tener tres dígitos, por ejemplo 100.")
    return client


def _http_error(exc: HTTPError, stage: str) -> ValueError:
    message = ""
    try:
        error = json.loads(exc.read(ERROR_BODY_LIMIT)).get("error")
        message = error.get("message")
        if isinstance(message, Mapping):  # formato OData V2
            message = message.get("value")
    except (AttributeError, OSError, TypeError, UnicodeError, ValueError):
        pass
    text = f"{stage} respondió HTTP {exc.code}."
    if isinstance(message, str) and message.strip():
        text += f" Mensaje de SAP: {message.strip()[:ERROR_MESSAGE_LIMIT]}"
    if exc.code in HTTP_HINTS:
        text += f" {HTTP_HINTS[exc.code]}"
    return ValueError(text)


def send_json(request: Request, stage: str, opener=DIRECT) -> object:
    try:
        with opener.open(request, timeout=TIMEOUT) as response:
            return json.load(response)
    except HTTPError as exc:
        raise _http_error(exc, stage) from None
    except (URLError, TimeoutError, ConnectionError):
        raise ValueError(f"No se pudo conectar con {stage}.") from None
    except (UnicodeError, ValueError):
        raise ValueError(f"{stage} devolvió una respuesta que no es JSON.") from None


def _get_json(connection: Connection, url: str) -> dict:
    request = Request(url, headers={"Accept": "application/json", **connection.headers})
    opener = DIRECT
    if connection.proxy:
        # On-premise: la solicitud va al proxy de Connectivity, que la reenvía al Cloud Connector.
        request.set_proxy(connection.proxy, "http")
        opener = TUNNEL
    body = send_json(request, STAGE, opener)
    if not isinstance(body, dict):
        raise ValueError(f"{STAGE} devolvió un formato inesperado.")
    return body


def _sap_datetime(day: object, clock: object) -> datetime | None:
    if day is None or clock is None:
        return None
    if not isinstance(day, str) or not isinstance(clock, str):
        raise ValueError
    day, clock = day.strip(), clock.strip()
    # Una fecha u hora vacía llega solo con separadores, con o sin espacios según el
    # sistema: "--" o " - - ", "::" o " : : ". La fecha también puede llegar en ceros.
    if re.fullmatch(r"[\s\-0]*", day) or re.fullmatch(r"[\s:]*", clock):
        return None
    # Edm.TimeOfDay puede traer fracciones de segundo: 09:11:57.000
    clock = clock.split(".")[0]
    return datetime.strptime(f"{day} {clock}", "%Y-%m-%d %H:%M:%S").replace(tzinfo=SAP_TIME)


def _timestamp(value: object) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, bool):
        _invalid()
    if isinstance(value, (int, float)):
        text = str(int(value))
    elif isinstance(value, str):
        text = value.strip().split(".")[0]
    else:
        _invalid()
    if text in ("", "0"):
        return None
    if not re.fullmatch(r"\d{14}", text):
        _invalid()
    return datetime.strptime(text, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)


def _count(value: object) -> int | None:
    if value is None:
        return None
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        return int(value)
    _invalid()


def _invalid():
    raise ValueError


def _shown(value: object) -> str:
    """Un valor de SAP tal como llegó, acortado, para mostrarlo en un aviso."""
    text = repr(value)
    return text if len(text) <= PROBLEM_VALUE_LIMIT else text[:PROBLEM_VALUE_LIMIT] + "…"


def parse_jobs(payload: object, tenant: str, problems: list[str] | None = None) -> list[Job]:
    """Jobs de una página de la respuesta.

    Un job se identifica por JobName y JobCount: si falta alguno, la respuesta no
    sirve y la consulta falla indicando el valor. Los demás campos son datos del job:
    si SAP manda uno que no se puede interpretar, el job se conserva con ese dato
    vacío y el caso se agrega a problems, para avisar sin perder el resto de la lista.
    """
    results = payload.get("value") if isinstance(payload, Mapping) else None
    if not isinstance(results, list):
        raise ValueError("Se esperaba una respuesta OData V4 de JobMonitor con la lista value.")
    problems = problems if problems is not None else []
    jobs = []
    for item in results:
        if not isinstance(item, Mapping):
            raise ValueError(f"Hay un job con datos inválidos en la respuesta de SAP: {_shown(item)}.")
        name = item.get("JobName")
        count = item.get("JobCount")
        count = str(count) if type(count) is int else count
        for field_name, value in (("JobName", name), ("JobCount", count)):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(
                    "Hay un job con datos inválidos en la respuesta de SAP: "
                    f"{field_name} = {_shown(item.get(field_name))}."
                )
        name, count = name.strip(), count.strip()

        def read(fields: tuple[str, ...], convert: Callable[..., object]) -> object:
            values = [item.get(x) for x in fields]
            try:
                return convert(*values)
            except (AttributeError, OverflowError, TypeError, ValueError):
                detail = ", ".join(f"{x} = {_shown(value)}" for x, value in zip(fields, values))
                problems.append(f"job {name} ({count}): {detail}")
                return None

        def text(value: object) -> str:
            if value is None:
                return ""
            if not isinstance(value, str):
                raise ValueError
            return value.strip()

        def moment(date_field: str, time_field: str) -> datetime | None:
            known = len(problems)
            value = read((date_field, time_field), _sap_datetime)
            if value is None and len(problems) > known:
                # Si solo la hora es inválida se conserva la fecha, a las 00:00:00, para
                # que el job siga apareciendo en su día.
                try:
                    return _sap_datetime(item.get(date_field), "00:00:00")
                except (AttributeError, TypeError, ValueError):
                    return None
            return value

        jobs.append(Job(
            tenant=tenant,
            name=name,
            count=count,
            user=read(("Username",), text) or "",
            status=read(("JobStatus",), text) or "",
            start=moment("StartDate", "StartTime"),
            end=moment("EndDate", "EndTime"),
            elapsed_secs=read(("ElapsedSecs",), _count),
            refreshed=read(("LastRefresh",), _timestamp),
        ))
    return jobs


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def job_name_pattern(value: str) -> str:
    """Nombre de job obligatorio para consultar, en mayúsculas como lo guarda SAP.

    Admite * como comodín (Z*, ZY*), pero no un nombre vacío ni solo comodines.
    """
    pattern = value.strip().upper()
    if not pattern.replace("*", ""):
        raise ValueError("Ingresá el nombre del job.")
    return pattern


def _name_filters(pattern: str) -> list[str]:
    """Condiciones OData del nombre: exacto sin comodín; con *, por inicio, contenido y fin."""
    first, *rest = pattern.split("*")
    if not rest:
        return [f"JobName eq {_literal(first)}"]
    *middle, last = rest
    filters = [f"startswith(JobName,{_literal(first)})"] if first else []
    filters += [f"contains(JobName,{_literal(part)})" for part in middle if part]
    if last:
        filters.append(f"endswith(JobName,{_literal(last)})")
    return filters


def name_matches(pattern: str, name: str) -> bool:
    """Si el nombre cumple el patrón con comodines *, respetando el orden de las partes."""
    return re.fullmatch(".*".join(re.escape(part) for part in pattern.split("*")), name, re.DOTALL) is not None


def _status_codes(statuses: Iterable[str] | str) -> tuple[str, ...]:
    codes = (statuses,) if isinstance(statuses, str) else tuple(statuses)
    codes = tuple(dict.fromkeys(code for code in codes if code))
    if any(code not in STATUS_LABELS for code in codes):
        raise ValueError("Elegí un estado de job válido.")
    return codes


def query_parameters(
    job_name: str = "",
    statuses: Iterable[str] | str = (),
    date_from: date | None = None,
    date_to: date | None = None,
    limit: int | None = None,
) -> dict[str, str]:
    """Parámetros OData. Los filtros se aplican en SAP para traer solo lo necesario.

    job_name admite * como comodín y statuses, uno o más códigos de estado.
    Con limit, SAP devuelve solo los jobs más recientes por fecha y hora de inicio.
    """
    if limit is not None and (type(limit) is not int or limit < 1):
        raise ValueError("La cantidad de jobs debe ser un número mayor que cero.")
    job_name = job_name.strip()
    if len(job_name) > JOB_NAME_LENGTH:
        raise ValueError(f"El nombre del job admite hasta {JOB_NAME_LENGTH} caracteres.")
    codes = _status_codes(statuses)
    if date_from is not None and date_to is not None and date_from > date_to:
        raise ValueError("La fecha desde debe ser anterior o igual a la fecha hasta.")
    filters = _name_filters(job_name) if job_name else []
    if codes:
        # El servicio no admite el operador in: varios estados van unidos con or.
        options = " or ".join(f"JobStatus eq {_literal(code)}" for code in codes)
        filters.append(f"({options})" if len(codes) > 1 else options)
    # StartDate es Edm.Date: el literal de fecha va sin comillas (AAAA-MM-DD).
    if date_from is not None:
        filters.append(f"StartDate ge {date_from.isoformat()}")
    if date_to is not None:
        filters.append(f"StartDate le {date_to.isoformat()}")
    params = {"$format": "json", "$count": "true"}
    if filters:
        params["$filter"] = " and ".join(filters)
    if limit is not None:
        params["$top"] = str(limit)
        params["$orderby"] = "StartDate desc,StartTime desc"
    return params


def jobs_url(connection: Connection, params: Mapping[str, str]) -> str:
    if connection.sap_client:
        params = {**params, "sap-client": connection.sap_client}
    # %20 para los espacios, igual que en las URLs de Postman y SAP Gateway.
    query = "&".join(f"{key}={quote(str(value), safe='')}" for key, value in params.items())
    return f"{connection.url}{SERVICE_PATH}?{query}"


def _next_url(connection: Connection, link: object) -> str:
    """Página siguiente con el host configurado; solo se toma la consulta del enlace."""
    base = f"{connection.url}{SERVICE_PATH}"
    if not isinstance(link, str) or not link.strip():
        raise ValueError(f"{STAGE} devolvió un enlace de paginación inválido.")
    parts = urlsplit(urljoin(base, link.strip()))
    if parts.path != urlsplit(base).path or not parts.query:
        raise ValueError(f"{STAGE} devolvió un enlace de paginación inesperado.")
    query = parts.query
    if connection.sap_client and "sap-client=" not in query:
        query += f"&sap-client={connection.sap_client}"
    return f"{base}?{query}"


def in_dates(job: Job, date_from: date | None, date_to: date | None) -> bool:
    if date_from is None and date_to is None:
        return True
    if job.start is None:
        return False
    day = job.start.astimezone(SAP_TIME).date()
    return (date_from is None or day >= date_from) and (date_to is None or day <= date_to)


def fetch_jobs(
    connection: Connection,
    tenant: str,
    *,
    job_name: str = "",
    statuses: Iterable[str] | str = (),
    date_from: date | None = None,
    date_to: date | None = None,
    limit: int | None = None,
    on_progress: Callable[[int, int | None], None] | None = None,
    problems: list[str] | None = None,
) -> list[Job]:
    """Los jobs que cumplen los filtros, siguiendo la paginación del servidor.

    Con limit, solo los más recientes. on_progress recibe los jobs cargados y el
    total de jobs que cumplen los filtros en SAP. En problems se agregan los datos
    de jobs que SAP devolvió y no se pudieron interpretar (ver parse_jobs).
    """
    job_name = job_name.strip()
    url = jobs_url(connection, query_parameters(job_name, statuses, date_from, date_to, limit))
    jobs: list[Job] = []
    seen: set[str] = set()
    total = None
    for _ in range(MAX_PAGES):
        payload = _get_json(connection, url)
        page = parse_jobs(payload, tenant, problems)
        if total is None:
            try:
                total = _count(payload.get("@odata.count"))
            except ValueError:
                raise ValueError(f"{STAGE} devolvió un total de jobs inválido.") from None
        for job in page:
            if job.key not in seen:
                seen.add(job.key)
                jobs.append(job)
        if on_progress is not None:
            on_progress(len(jobs), total)
        link = payload.get("@odata.nextLink")
        if not link or (limit is not None and len(jobs) >= limit):
            break
        if not page:
            raise ValueError("La paginación de SAP no avanzó. Volvé a consultar.")
        url = _next_url(connection, link)
    else:
        raise ValueError("La consulta tiene demasiadas páginas. Usá filtros más acotados.")
    # Si el servicio no aplicara el filtro de fechas, el resultado igual respeta el período.
    jobs = [job for job in jobs if in_dates(job, date_from, date_to)]
    if "*" in job_name:
        # SAP filtra cada parte del patrón por separado; acá se confirma el orden.
        jobs = [job for job in jobs if name_matches(job_name, job.name)]
    return jobs if limit is None else jobs[:limit]
