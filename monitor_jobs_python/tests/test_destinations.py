"""Comprobaciones offline del Destination y Connectivity service; solo usan credenciales ficticias."""

import io
import json
import os
import unittest
from unittest.mock import patch

import destinations
import jobs


DESTINATION_BINDING = {
    "url": "https://subcuenta.authentication.example.invalid",
    "uri": "https://destination-configuration.example.invalid",
    "clientid": "fictional-destination-client",
    "clientsecret": "fictional-destination-secret",
}
CONNECTIVITY_BINDING = {
    "onpremise_proxy_host": "connectivityproxy.internal.example",
    "onpremise_proxy_http_port": "20003",
    "onpremise_proxy_port": "20003",
    "token_service_url": "https://subcuenta.authentication.example.invalid",
    "clientid": "fictional-connectivity-client",
    "clientsecret": "fictional-connectivity-secret",
}
CREDENTIALS = {
    "token_url": DESTINATION_BINDING["url"],
    "service_url": DESTINATION_BINDING["uri"],
    "client_id": DESTINATION_BINDING["clientid"],
    "client_secret": DESTINATION_BINDING["clientsecret"],
}
CONNECTIVITY = {
    "proxy": "connectivityproxy.internal.example:20003",
    "token_url": CONNECTIVITY_BINDING["token_service_url"],
    "client_id": CONNECTIVITY_BINDING["clientid"],
    "client_secret": CONNECTIVITY_BINDING["clientsecret"],
}
ON_PREMISE = {
    "destinationConfiguration": {
        "Name": "s4_dev",
        "Type": "HTTP",
        "URL": "http://10.20.10.144:8000/",
        "ProxyType": "OnPremise",
        "Authentication": "BasicAuthentication",
        "sap-client": "100",
        "CloudConnectorLocationId": "ASU",
    },
    "authTokens": [{"type": "Basic", "value": "ZmljdGljaW8=",
                    "http_header": {"key": "Authorization", "value": "Basic ZmljdGljaW8="}}],
}


def vcap(**services):
    return json.dumps({label: [{"name": f"monitor-jobs-{label}", "credentials": credentials}]
                       for label, credentials in services.items()})


def json_response(payload):
    return io.BytesIO(json.dumps(payload).encode("utf-8"))


def token(value="fictional-token"):
    return json_response({"access_token": value})


class BindingTests(unittest.TestCase):
    def test_reads_both_bindings(self):
        env = vcap(destination=DESTINATION_BINDING, connectivity=CONNECTIVITY_BINDING)
        with patch.dict(os.environ, {"VCAP_SERVICES": env}):
            self.assertEqual(destinations.service_credentials(), CREDENTIALS)
            self.assertEqual(destinations.connectivity_credentials(), CONNECTIVITY)

    def test_without_bindings_returns_none_for_local_use(self):
        for env in ("", "{}", json.dumps({"xsuaa": [{}]})):
            with self.subTest(env=env), patch.dict(os.environ, {"VCAP_SERVICES": env}):
                self.assertIsNone(destinations.service_credentials())
                self.assertIsNone(destinations.connectivity_credentials())

    def test_incomplete_bindings_are_rejected(self):
        for label, credentials in (
            ("destination", {**DESTINATION_BINDING, "clientsecret": None}),
            ("destination", {**DESTINATION_BINDING, "uri": "http://inseguro.example"}),
            ("connectivity", {**CONNECTIVITY_BINDING, "onpremise_proxy_host": ""}),
            ("connectivity", {**CONNECTIVITY_BINDING, "token_service_url": "http://inseguro.example"}),
        ):
            reader = destinations.service_credentials if label == "destination" else destinations.connectivity_credentials
            with self.subTest(credentials=credentials), \
                    patch.dict(os.environ, {"VCAP_SERVICES": vcap(**{label: credentials})}):
                with self.assertRaises(ValueError):
                    reader()


class ListTenantsTests(unittest.TestCase):
    def test_lists_only_enabled_monitor_destinations_without_secrets(self):
        payload = [
            {"Name": "s4_prd", "monitorjobs.name": "Cliente", "monitorjobs.environment": "PRD", "Password": "x"},
            {"Name": "s4_dev", "monitorjobs.name": "Cliente", "monitorjobs.environment": "DEV"},
            {"Name": "s4_old", "monitorjobs.name": "Viejo", "monitorjobs.enabled": "false"},
            {"Name": "cpi_prd", "monitorcpi.name": "Otro monitor"},
            "inválida",
        ]
        with patch.object(jobs.DIRECT, "open", side_effect=[token(), json_response(payload)]):
            tenants = destinations.list_tenants(CREDENTIALS)
        self.assertEqual(list(tenants), ["s4_dev", "s4_prd"])
        self.assertEqual(tenants["s4_prd"], {"name": "Cliente", "environment": "PRD", "destination": "s4_prd"})


class ResolveTests(unittest.TestCase):
    def resolve(self, payload, connectivity=CONNECTIVITY):
        responses = [token("destination-token"), json_response(payload), token("proxy-token")]
        with patch.object(jobs.DIRECT, "open", side_effect=responses) as opened:
            connection = destinations.resolve(CREDENTIALS, connectivity, "s4_dev")
        return connection, [call.args[0] for call in opened.call_args_list]

    def test_on_premise_destination_uses_connectivity_proxy(self):
        connection, requests = self.resolve(ON_PREMISE)
        self.assertEqual(connection.url, "http://10.20.10.144:8000")
        self.assertEqual(connection.proxy, CONNECTIVITY["proxy"])
        self.assertEqual(connection.sap_client, "100")
        self.assertEqual(connection.headers, {
            "Authorization": "Basic ZmljdGljaW8=",
            "Proxy-Authorization": "Bearer proxy-token",
            "SAP-Connectivity-SCC-Location_ID": "ASU",
        })
        self.assertEqual(requests[1].full_url,
                         f"{CREDENTIALS['service_url']}/destination-configuration/v1/destinations/s4_dev")
        self.assertEqual(requests[1].get_header("Authorization"), "Bearer destination-token")
        self.assertEqual(requests[2].full_url, f"{CONNECTIVITY['token_url']}/oauth/token")

    def test_on_premise_without_connectivity_binding(self):
        with patch.object(jobs.DIRECT, "open", side_effect=[token(), json_response(ON_PREMISE)]):
            with self.assertRaisesRegex(ValueError, "Connectivity service"):
                destinations.resolve(CREDENTIALS, None, "s4_dev")

    def test_internet_destination_requires_https_and_skips_the_proxy(self):
        payload = json.loads(json.dumps(ON_PREMISE))
        payload["destinationConfiguration"].update(ProxyType="Internet", URL="https://s4.example")
        with patch.object(jobs.DIRECT, "open", side_effect=[token(), json_response(payload)]):
            connection = destinations.resolve(CREDENTIALS, CONNECTIVITY, "s4_dev")
        self.assertEqual((connection.url, connection.proxy), ("https://s4.example", ""))
        self.assertNotIn("Proxy-Authorization", connection.headers)
        payload["destinationConfiguration"]["URL"] = "http://s4.example"
        with patch.object(jobs.DIRECT, "open", side_effect=[token(), json_response(payload)]):
            with self.assertRaisesRegex(ValueError, "HTTPS"):
                destinations.resolve(CREDENTIALS, CONNECTIVITY, "s4_dev")

    def test_rejected_configurations(self):
        cases = (
            ({"Authentication": "PrincipalPropagation"}, None, "BasicAuthentication"),
            ({"sap-client": "1"}, None, "tres dígitos"),
            ({"ProxyType": "PrivateLink"}, None, "Proxy Type"),
            ({}, [{"error": "Unauthorized"}], "credenciales"),
            ({}, [], "no devolvió credenciales"),
        )
        for changes, tokens, message in cases:
            payload = json.loads(json.dumps(ON_PREMISE))
            payload["destinationConfiguration"].update(changes)
            if tokens is not None:
                payload["authTokens"] = tokens
            with self.subTest(changes=changes, tokens=tokens), \
                    patch.object(jobs.DIRECT, "open", side_effect=[token(), json_response(payload), token()]):
                with self.assertRaisesRegex(ValueError, message):
                    destinations.resolve(CREDENTIALS, CONNECTIVITY, "s4_dev")


if __name__ == "__main__":
    unittest.main()
