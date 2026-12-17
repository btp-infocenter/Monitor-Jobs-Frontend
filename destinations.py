"""Sistemas SAP definidos como destinations del Destination service de SAP BTP.

En Cloud Foundry, cada destination de la subcuenta con la propiedad
`monitorjobs.name` aparece como un cliente del monitor. El Destination service
entrega las credenciales del sistema y, para destinations OnPremise, la solicitud
viaja por el proxy del Connectivity service hasta el Cloud Connector.
"""

import base64
import json
import os
from collections.abc import Mapping
from urllib.parse import quote, urlencode
from urllib.request import Request

from jobs import Connection, http_url, https_url, sap_client, send_json


NAME_PROPERTY = "monitorjobs.name"
ENVIRONMENT_PROPERTY = "monitorjobs.environment"
ENABLED_PROPERTY = "monitorjobs.enabled"
SERVICE = "el Destination service"
CONNECTIVITY = "el Connectivity service"
# Requieren el token del usuario conectado; el monitor consulta con un usuario técnico.
USER_BASED_AUTHENTICATION = {"PrincipalPropagation", "OAuth2SAMLBearerAssertion", "OAuth2JWTBearer"}


def _binding(label: str) -> Mapping | None:
    try:
        services = json.loads(os.environ.get("VCAP_SERVICES") or "{}")
    except ValueError:
        raise ValueError("La variable VCAP_SERVICES no es JSON válido.") from None
    instances = services.get(label) if isinstance(services, Mapping) else None
    if not instances:
        return None
    credentials = instances[0].get("credentials") if isinstance(instances[0], Mapping) else None
    if not isinstance(credentials, Mapping):
        raise ValueError(f"El servicio {label} vinculado no tiene credenciales.")
    return credentials


def service_credentials() -> dict | None:
    """Credenciales del Destination service vinculado, o None si no hay ninguno (uso local)."""
    credentials = _binding("destination")
    if credentials is None:
        return None
    values = {
        "token_url": https_url(credentials.get("url")).rstrip("/"),
        "service_url": https_url(credentials.get("uri")).rstrip("/"),
        "client_id": credentials.get("clientid"),
        "client_secret": credentials.get("clientsecret"),
    }
    if not all(isinstance(value, str) and value for value in values.values()):
        raise ValueError(
            "El Destination service vinculado debe tener url, uri, clientid y clientsecret. "
            "Volvé a vincularlo sin credenciales X.509."
        )
    return values


def connectivity_credentials() -> dict | None:
    """Proxy y credenciales del Connectivity service vinculado, o None si no hay ninguno."""
    credentials = _binding("connectivity")
    if credentials is None:
        return None
    host = credentials.get("onpremise_proxy_host")
    port = credentials.get("onpremise_proxy_http_port") or credentials.get("onpremise_proxy_port")
    values = {
        "proxy": f"{host}:{port}" if isinstance(host, str) and host and str(port).isdecimal() else "",
        "token_url": https_url(credentials.get("token_service_url") or credentials.get("url")).rstrip("/"),
        "client_id": credentials.get("clientid"),
        "client_secret": credentials.get("clientsecret"),
    }
    if not all(isinstance(value, str) and value for value in values.values()):
        raise ValueError(
            "El Connectivity service vinculado debe tener onpremise_proxy_host, el puerto del proxy, "
            "token_service_url, clientid y clientsecret."
        )
    return values


def _token(credentials: Mapping[str, str], stage: str) -> str:
    basic = f"{credentials['client_id']}:{credentials['client_secret']}".encode("utf-8")
    body = send_json(Request(
        f"{credentials['token_url']}/oauth/token",
        data=urlencode({"grant_type": "client_credentials"}).encode("ascii"),
        headers={
            "Authorization": f"Basic {base64.b64encode(basic).decode('ascii')}",
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
        },
        method="POST",
    ), f"el servicio de tokens de {stage}")
    token = body.get("access_token") if isinstance(body, Mapping) else None
    if not isinstance(token, str) or not token.strip():
        raise ValueError(f"El servicio de tokens de {stage} no devolvió access_token.")
    return token


def _get(credentials: Mapping[str, str], path: str) -> object:
    return send_json(Request(
        f"{credentials['service_url']}/destination-configuration/v1/{path}",
        headers={"Authorization": f"Bearer {_token(credentials, SERVICE)}", "Accept": "application/json"},
    ), SERVICE)


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def list_tenants(credentials: Mapping[str, str]) -> dict[str, dict[str, str]]:
    """Destinations del monitor, por nombre. Solo devuelve datos visibles, sin credenciales."""
    destinations = _get(credentials, "subaccountDestinations")
    if not isinstance(destinations, list):
        raise ValueError(f"{SERVICE} devolvió un formato inesperado.")
    tenants = {}
    for destination in destinations:
        if not isinstance(destination, Mapping):
            continue
        name = _text(destination.get("Name"))
        label = _text(destination.get(NAME_PROPERTY))
        enabled = _text(destination.get(ENABLED_PROPERTY)).lower() != "false"
        if name and label and enabled:
            tenants[name] = {
                "name": label,
                "environment": _text(destination.get(ENVIRONMENT_PROPERTY)),
                "destination": name,
            }
    return dict(sorted(tenants.items(), key=lambda item: (item[1]["name"], item[1]["environment"])))


def resolve(
    credentials: Mapping[str, str],
    connectivity: Mapping[str, str] | None,
    name: str,
) -> Connection:
    """Conexión al sistema SAP de la destination, con credenciales vigentes."""
    body = _get(credentials, f"destinations/{quote(name, safe='')}")
    if not isinstance(body, Mapping):
        body = {}
    configuration = body.get("destinationConfiguration")
    if not isinstance(configuration, Mapping):
        raise ValueError(f"{SERVICE} no devolvió la configuración de la destination {name}.")

    authentication = _text(configuration.get("Authentication")) or "NoAuthentication"
    if authentication in USER_BASED_AUTHENTICATION:
        raise ValueError(
            f"La destination {name} usa {authentication}. Usá BasicAuthentication con un usuario técnico."
        )
    headers = {}
    tokens = body.get("authTokens")
    for token in tokens if isinstance(tokens, list) else []:
        if not isinstance(token, Mapping):
            continue
        if token.get("error"):
            raise ValueError(f"{SERVICE} no pudo obtener las credenciales de {name}: {token['error']}")
        header = token.get("http_header")
        if isinstance(header, Mapping) and _text(header.get("key")) and _text(header.get("value")):
            headers[_text(header["key"])] = _text(header["value"])
    if authentication != "NoAuthentication" and not headers:
        raise ValueError(f"{SERVICE} no devolvió credenciales para la destination {name}.")

    url = http_url(configuration.get("URL"))
    proxy_type = _text(configuration.get("ProxyType")) or "Internet"
    try:
        client = sap_client(configuration.get("sap-client", ""))
    except ValueError as exc:
        raise ValueError(f"La destination {name}: {exc}") from None
    if proxy_type == "OnPremise":
        if not url:
            raise ValueError(f"La destination {name} debe tener una URL http:// con el host virtual del Cloud Connector.")
        if connectivity is None:
            raise ValueError(
                f"La destination {name} es OnPremise y la app no tiene el Connectivity service vinculado. "
                "Volvé a ejecutar deploy.sh."
            )
        headers["Proxy-Authorization"] = f"Bearer {_token(connectivity, CONNECTIVITY)}"
        location = _text(configuration.get("CloudConnectorLocationId"))
        if location:
            headers["SAP-Connectivity-SCC-Location_ID"] = location
        return Connection(url, headers, client, connectivity["proxy"])
    if proxy_type == "Internet":
        if not url.startswith("https://"):
            raise ValueError(f"La destination {name} es de tipo Internet y debe usar una URL HTTPS.")
        return Connection(url, headers, client)
    raise ValueError(f"La destination {name} debe tener Proxy Type OnPremise o Internet.")
