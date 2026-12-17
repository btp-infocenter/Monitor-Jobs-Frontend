"""Comprobaciones offline del cliente OData de jobs; solo usan credenciales ficticias."""

import io
import json
import unittest
from datetime import date, datetime, timezone
from unittest.mock import patch
from urllib.error import HTTPError, URLError

import jobs
from jobs import SAP_TIME, SERVICE_PATH, Connection


SAMPLE = {
    "@odata.context": "$metadata#JobMonitor",
    "@odata.metadataEtag": 'W/"20261118193859"',
    "@odata.count": 1,
    "value": [
        {
            "JobName": "ZTEST_JOB_ACTIVO",
            "JobCount": "9115700",
            "Username": "ABAP",
            "JobStatus": "R",
            "StartDate": "2026-11-19",
            "StartTime": "09:11:57",
            "ElapsedSecs": 1,
            "EndDate": "--",
            "EndTime": "::",
            "LastRefresh": 20261119121158,
        }
    ],
}
CONNECTION = Connection("http://sap.example.invalid:8000", {"Authorization": "Basic ZmljdGljaW86ZmljdGljaW8="})


def response(payload):
    return io.BytesIO(json.dumps(payload).encode("utf-8"))


def job(**changes):
    return {**SAMPLE["value"][0], **changes}


class ParseJobsTests(unittest.TestCase):
    def test_reads_the_service_sample(self):
        [item] = jobs.parse_jobs(SAMPLE, "Cliente · DEV")
        self.assertEqual(item.name, "ZTEST_JOB_ACTIVO")
        self.assertEqual(item.count, "9115700")
        self.assertEqual(item.user, "ABAP")
        self.assertEqual(item.status_label, "Activo")
        self.assertEqual(item.start, datetime(2026, 11, 19, 9, 11, 57, tzinfo=SAP_TIME))
        self.assertIsNone(item.end)
        self.assertEqual(item.elapsed_secs, 1)
        self.assertEqual(item.refreshed, datetime(2026, 11, 19, 12, 11, 58, tzinfo=timezone.utc))
        self.assertEqual(item.key, "ZTEST_JOB_ACTIVO/9115700")
        self.assertEqual(item.tenant, "Cliente · DEV")

    def test_last_refresh_in_utc_matches_start_plus_elapsed_in_paraguay(self):
        [item] = jobs.parse_jobs(SAMPLE, "x")
        self.assertEqual((item.refreshed - item.start).total_seconds(), 1)

    def test_accepts_odata_numbers_sent_as_text(self):
        [item] = jobs.parse_jobs({"value": [job(ElapsedSecs="42", LastRefresh="20261119121158.1234567")]}, "x")
        self.assertEqual(item.elapsed_secs, 42)
        self.assertEqual(item.refreshed, datetime(2026, 11, 19, 12, 11, 58, tzinfo=timezone.utc))

    def test_empty_dates_and_unknown_status(self):
        [item] = jobs.parse_jobs({"value": [job(
            JobStatus="X", StartDate="0000-00-00", StartTime="00:00:00", ElapsedSecs=None, LastRefresh=0,
        )]}, "x")
        self.assertIsNone(item.start)
        self.assertIsNone(item.elapsed_secs)
        self.assertIsNone(item.refreshed)
        self.assertEqual(item.status_label, "X")

    def test_finished_job_has_end(self):
        [item] = jobs.parse_jobs({"value": [job(JobStatus="F", EndDate="2026-11-19", EndTime="09:12:30")]}, "x")
        self.assertEqual(item.end, datetime(2026, 11, 19, 9, 12, 30, tzinfo=SAP_TIME))
        self.assertEqual(item.status_label, "Finalizado")

    def test_rejects_invalid_payloads(self):
        for payload in (None, [], {"d": {"results": []}}, {"value": {}}):
            with self.subTest(payload=payload), self.assertRaisesRegex(ValueError, "value"):
                jobs.parse_jobs(payload, "x")
        # Sin nombre o número no se puede identificar el job: la consulta falla y dice qué llegó.
        for item, detail in (
            ("texto", "'texto'"), (job(JobName=""), "JobName = ''"), (job(JobName=None), "JobName = None"),
            (job(JobCount=None), "JobCount = None"), (job(JobCount="  "), "JobCount = '  '"),
        ):
            with self.subTest(item=item), self.assertRaisesRegex(ValueError, "datos inválidos") as raised:
                jobs.parse_jobs({"value": [item]}, "x")
            self.assertIn(detail, str(raised.exception))

    def test_uninterpretable_job_data_is_kept_empty_and_reported(self):
        cases = (
            (job(ElapsedSecs=-1), "elapsed_secs", None, "ElapsedSecs = -1"),
            (job(ElapsedSecs=True), "elapsed_secs", None, "ElapsedSecs = True"),
            (job(LastRefresh="ayer"), "refreshed", None, "LastRefresh = 'ayer'"),
            (job(Username=5), "user", "", "Username = 5"),
            (job(JobStatus=7), "status", "", "JobStatus = 7"),
            (job(StartDate="19/11/2026"), "start", None, "StartDate = '19/11/2026', StartTime = '09:11:57'"),
            # Con la fecha válida y la hora inválida, el job conserva su día.
            (job(StartTime="24:00:00"), "start", datetime(2026, 11, 19, tzinfo=SAP_TIME),
             "StartDate = '2026-11-19', StartTime = '24:00:00'"),
            (job(EndDate="2026-11-19", EndTime="ayer"), "end", datetime(2026, 11, 19, tzinfo=SAP_TIME),
             "EndDate = '2026-11-19', EndTime = 'ayer'"),
        )
        for item, attribute, expected, detail in cases:
            with self.subTest(detail=detail):
                problems = []
                [parsed] = jobs.parse_jobs({"value": [item]}, "x", problems)
                self.assertEqual(getattr(parsed, attribute), expected)
                self.assertEqual(problems, [f"job ZTEST_JOB_ACTIVO (9115700): {detail}"])
                self.assertEqual(parsed.key, "ZTEST_JOB_ACTIVO/9115700")

    def test_valid_jobs_report_no_problems_and_long_values_are_shortened(self):
        problems = []
        jobs.parse_jobs({"value": [job(), job(JobCount="1", StartTime="09:11:57.000")]}, "x", problems)
        self.assertEqual(problems, [])
        [item] = jobs.parse_jobs({"value": [job(StartTime="09:11:57.123")]}, "x")
        self.assertEqual(item.start, datetime(2026, 11, 19, 9, 11, 57, tzinfo=SAP_TIME))
        jobs.parse_jobs({"value": [job(LastRefresh="x" * 500)]}, "x", problems)
        self.assertLess(len(problems[0]), 140)
        self.assertTrue(problems[0].endswith("…"))

    def test_empty_dates_and_times_in_every_format_sap_sends(self):
        # Según el sistema, una fecha u hora vacía llega con o sin espacios entre los separadores.
        for day, clock in (
            ("--", "::"), (" - - ", " : : "), ("    -  -  ", "  :  :  "), ("", ""), ("0000-00-00", "00:00:00"),
            ("2026-11-19", " : : "), (" - - ", "09:11:57"),
        ):
            with self.subTest(day=day, clock=clock):
                problems = []
                [item] = jobs.parse_jobs({"value": [job(
                    StartDate=day, StartTime=clock, EndDate=day, EndTime=clock,
                )]}, "x", problems)
                self.assertIsNone(item.start)
                self.assertIsNone(item.end)
                self.assertEqual(problems, [])
        # La medianoche es una hora válida, no una hora vacía.
        [item] = jobs.parse_jobs({"value": [job(StartTime="00:00:00")]}, "x")
        self.assertEqual(item.start, datetime(2026, 11, 19, tzinfo=SAP_TIME))

    def test_one_odd_job_does_not_hide_the_rest_of_the_query(self):
        payload = {"value": [job(), job(JobCount="1", ElapsedSecs=-30), job(JobCount="2")]}
        problems = []
        with patch.object(jobs.DIRECT, "open", return_value=response(payload)):
            result = jobs.fetch_jobs(CONNECTION, "x", problems=problems)
        self.assertEqual([x.count for x in result], ["9115700", "1", "2"])
        self.assertEqual(problems, ["job ZTEST_JOB_ACTIVO (1): ElapsedSecs = -30"])


class QueryTests(unittest.TestCase):
    def test_url_matches_the_service_format(self):
        params = jobs.query_parameters("ZTEST_JOB_ACTIVO", "R")
        self.assertEqual(
            jobs.jobs_url(Connection("http://10.20.10.144:8000"), params),
            "http://10.20.10.144:8000" + SERVICE_PATH
            + "?$format=json&$count=true&$filter=JobName%20eq%20%27ZTEST_JOB_ACTIVO%27"
            "%20and%20JobStatus%20eq%20%27R%27",
        )

    def test_date_filter_escaping_and_sap_client(self):
        params = jobs.query_parameters("Z'X", date_from=date(2026, 11, 1), date_to=date(2026, 11, 19))
        self.assertEqual(
            params["$filter"],
            "JobName eq 'Z''X' and StartDate ge 2026-11-01 and StartDate le 2026-11-19",
        )
        self.assertNotIn("$filter", jobs.query_parameters())
        url = jobs.jobs_url(Connection("http://h:8000", sap_client="100"), jobs.query_parameters())
        self.assertTrue(url.endswith("?$format=json&$count=true&sap-client=100"))

    def test_wildcards_in_the_job_name(self):
        cases = {
            "ZTEST": "JobName eq 'ZTEST'",
            "Z*": "startswith(JobName,'Z')",
            "ZY*": "startswith(JobName,'ZY')",
            "*ACTIVO": "endswith(JobName,'ACTIVO')",
            "*TEST*": "contains(JobName,'TEST')",
            "Z*JOB*ACTIVO": "startswith(JobName,'Z') and contains(JobName,'JOB') and endswith(JobName,'ACTIVO')",
            "Z'*": "startswith(JobName,'Z''')",
        }
        for pattern, expected in cases.items():
            with self.subTest(pattern=pattern):
                self.assertEqual(jobs.query_parameters(pattern)["$filter"], expected)
        self.assertTrue(jobs.name_matches("Z*JOB*ACTIVO", "ZTEST_JOB_ACTIVO"))
        self.assertFalse(jobs.name_matches("Z*ACTIVO*JOB", "ZTEST_JOB_ACTIVO"))
        self.assertFalse(jobs.name_matches("Z.*", "ZTEST"))

    def test_job_name_pattern_is_required_and_upper_case(self):
        self.assertEqual(jobs.job_name_pattern(" zy* "), "ZY*")
        for value in ("", "  ", "*", "**"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "nombre del job"):
                jobs.job_name_pattern(value)

    def test_several_statuses_are_joined_with_or(self):
        self.assertEqual(
            jobs.query_parameters("Z*", ["R", "A", "R"])["$filter"],
            "startswith(JobName,'Z') and (JobStatus eq 'R' or JobStatus eq 'A')",
        )
        self.assertEqual(jobs.query_parameters(statuses=("F",))["$filter"], "JobStatus eq 'F'")
        self.assertNotIn("$filter", jobs.query_parameters(statuses=()))

    def test_limit_asks_sap_for_the_most_recent_jobs(self):
        params = jobs.query_parameters(statuses="F", limit=10)
        self.assertEqual(params["$top"], "10")
        self.assertEqual(params["$orderby"], "StartDate desc,StartTime desc")
        self.assertNotIn("$top", jobs.query_parameters())
        self.assertNotIn("$orderby", jobs.query_parameters())
        for limit in (0, -1, True, "10"):
            with self.subTest(limit=limit), self.assertRaises(ValueError):
                jobs.query_parameters(limit=limit)

    def test_invalid_filters(self):
        with self.assertRaises(ValueError):
            jobs.query_parameters(statuses=["F", "Q"])
        with self.assertRaises(ValueError):
            jobs.query_parameters("X" * 33)
        with self.assertRaises(ValueError):
            jobs.query_parameters(date_from=date(2026, 11, 2), date_to=date(2026, 11, 1))


class LocalConnectionTests(unittest.TestCase):
    def test_builds_basic_authentication(self):
        connection = jobs.local_connection({
            "url": "http://10.20.10.144:8000/", "username": "ficticio", "password": "ficticio", "sap_client": 100,
        })
        self.assertEqual(connection.url, "http://10.20.10.144:8000")
        self.assertEqual(connection.headers, {"Authorization": "Basic ZmljdGljaW86ZmljdGljaW8="})
        self.assertEqual(connection.sap_client, "100")
        self.assertEqual(connection.proxy, "")

    def test_rejects_invalid_configuration(self):
        for config in (
            {}, {"url": "ftp://h"}, {"url": "http://usuario:clave@h"},
            {"url": "http://h", "sap_client": "1"}, {"url": "http://h", "password": 5},
        ):
            with self.subTest(config=config), self.assertRaises(ValueError):
                jobs.local_connection(config)


class FetchJobsTests(unittest.TestCase):
    def test_direct_request_sends_credentials_and_reports_progress(self):
        progress = []
        with patch.object(jobs.DIRECT, "open", return_value=response(SAMPLE)) as opened:
            result = jobs.fetch_jobs(CONNECTION, "x", job_name="ZTEST_JOB_ACTIVO", on_progress=lambda *a: progress.append(a))
        request = opened.call_args.args[0]
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(request.get_header("Authorization"), CONNECTION.headers["Authorization"])
        self.assertEqual(request.host, "sap.example.invalid:8000")
        self.assertEqual([x.name for x in result], ["ZTEST_JOB_ACTIVO"])
        self.assertEqual(progress, [(1, 1)])

    def test_on_premise_request_goes_through_the_connectivity_proxy(self):
        connection = Connection(
            "http://10.20.10.144:8000",
            {"Authorization": "Basic x", "Proxy-Authorization": "Bearer proxy-token"},
            proxy="connectivityproxy.internal.example:20003",
        )
        with patch.object(jobs.TUNNEL, "open", return_value=response(SAMPLE)) as opened, \
                patch.object(jobs.DIRECT, "open") as direct:
            jobs.fetch_jobs(connection, "x")
        direct.assert_not_called()
        request = opened.call_args.args[0]
        self.assertEqual(request.host, "connectivityproxy.internal.example:20003")
        self.assertEqual(request.selector, request.full_url)
        self.assertTrue(request.full_url.startswith("http://10.20.10.144:8000" + SERVICE_PATH))
        self.assertEqual(request.get_header("Proxy-authorization"), "Bearer proxy-token")

    def test_follows_next_links_only_on_the_configured_host(self):
        first = {**SAMPLE, "@odata.count": 2, "@odata.nextLink": "JobMonitor?$skiptoken=1"}
        second = {"value": [job(JobCount="9115701")]}
        connection = Connection("http://h:8000", sap_client="100")
        with patch.object(jobs.DIRECT, "open", side_effect=[response(first), response(second)]) as opened:
            result = jobs.fetch_jobs(connection, "x")
        self.assertEqual([x.count for x in result], ["9115700", "9115701"])
        self.assertEqual(
            opened.call_args_list[1].args[0].full_url,
            f"http://h:8000{SERVICE_PATH}?$skiptoken=1&sap-client=100",
        )

        hostile = {**SAMPLE, "@odata.nextLink": "https://otro.example/robar?$skiptoken=1"}
        with patch.object(jobs.DIRECT, "open", return_value=response(hostile)):
            with self.assertRaisesRegex(ValueError, "paginación"):
                jobs.fetch_jobs(connection, "x")

    def test_absolute_next_link_keeps_the_configured_host(self):
        first = {**SAMPLE, "@odata.nextLink": f"http://virtual-host:8000{SERVICE_PATH}?$skiptoken=1"}
        with patch.object(jobs.DIRECT, "open", side_effect=[response(first), response({"value": []})]) as opened:
            jobs.fetch_jobs(CONNECTION, "x")
        self.assertTrue(opened.call_args_list[1].args[0].full_url.startswith(CONNECTION.url + SERVICE_PATH))

    def test_limit_stops_paging_and_reports_the_matching_total(self):
        page = {
            "@odata.count": 500, "@odata.nextLink": "JobMonitor?$skiptoken=1",
            "value": [job(JobCount=str(number)) for number in range(3)],
        }
        progress = []
        with patch.object(jobs.DIRECT, "open", return_value=response(page)) as opened:
            result = jobs.fetch_jobs(CONNECTION, "x", limit=2, on_progress=lambda *a: progress.append(a))
        self.assertEqual(opened.call_count, 1)
        self.assertIn("$top=2&$orderby=StartDate%20desc%2CStartTime%20desc", opened.call_args.args[0].full_url)
        self.assertEqual([x.count for x in result], ["0", "1"])
        self.assertEqual(progress, [(3, 500)])

    def test_wildcard_order_is_checked_locally(self):
        payload = {"value": [job(), job(JobName="ZACTIVO_JOB_X", JobCount="1")]}
        with patch.object(jobs.DIRECT, "open", return_value=response(payload)):
            result = jobs.fetch_jobs(CONNECTION, "x", job_name="Z*JOB*ACTIVO")
        self.assertEqual([x.name for x in result], ["ZTEST_JOB_ACTIVO"])

    def test_dates_are_also_checked_locally(self):
        payload = {"value": [job(), job(JobCount="1", StartDate="2026-11-01"), job(JobCount="2", StartDate="--")]}
        with patch.object(jobs.DIRECT, "open", return_value=response(payload)):
            result = jobs.fetch_jobs(CONNECTION, "x", date_from=date(2026, 11, 19), date_to=date(2026, 11, 19))
        self.assertEqual([x.count for x in result], ["9115700"])
        with patch.object(jobs.DIRECT, "open", return_value=response(payload)):
            self.assertEqual(len(jobs.fetch_jobs(CONNECTION, "x")), 3)

    def test_http_errors_include_the_sap_message_and_a_hint(self):
        body = json.dumps({"error": {"code": "/IWBEP/CM_V4_RUNTIME/021", "message": "Filtro no soportado"}})
        error = HTTPError("http://h", 400, "Bad Request", {}, io.BytesIO(body.encode()))
        with patch.object(jobs.DIRECT, "open", side_effect=error):
            with self.assertRaisesRegex(ValueError, "HTTP 400. Mensaje de SAP: Filtro no soportado"):
                jobs.fetch_jobs(CONNECTION, "x")
        error = HTTPError("http://h", 401, "Unauthorized", {}, io.BytesIO(b"<html/>"))
        with patch.object(jobs.DIRECT, "open", side_effect=error):
            with self.assertRaisesRegex(ValueError, "HTTP 401. Revisá el usuario"):
                jobs.fetch_jobs(CONNECTION, "x")
        with patch.object(jobs.DIRECT, "open", side_effect=URLError("sin red")):
            with self.assertRaisesRegex(ValueError, "No se pudo conectar"):
                jobs.fetch_jobs(CONNECTION, "x")
        with patch.object(jobs.DIRECT, "open", return_value=io.BytesIO(b"<html/>")):
            with self.assertRaisesRegex(ValueError, "no es JSON"):
                jobs.fetch_jobs(CONNECTION, "x")


if __name__ == "__main__":
    unittest.main()
