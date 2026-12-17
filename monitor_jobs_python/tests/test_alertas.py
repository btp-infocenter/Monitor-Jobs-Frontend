"""Comprobaciones de los avisos por correo; usan cuentas ficticias y no envían nada."""

import os
import smtplib
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

from streamlit.testing.v1 import AppTest

import alertas
from jobs import SAP_TIME, Job

PROJECT = Path(__file__).resolve().parents[1]
MAIL = alertas.Mail("avisos@example.invalid", "clave-de-aplicacion", ("uno@example.invalid", "dos@example.invalid"))
NOW = datetime(2026, 11, 30, 15, 0, 0, tzinfo=timezone.utc)
VARIABLES = {
    alertas.USER_VARIABLE: "avisos@example.invalid",
    alertas.PASSWORD_VARIABLE: "clave-de-aplicacion",
    alertas.RECIPIENTS_VARIABLE: "uno@example.invalid, dos@example.invalid",
}


def plain(message):
    """La versión de texto simple del correo."""
    return message.get_body(preferencelist=("plain",)).get_content()


def html(message):
    """La versión HTML del correo."""
    return message.get_body(preferencelist=("html",)).get_content()


def job(count="1", seconds=600, status="R", name="ZJOB_LARGO", start=NOW - timedelta(minutes=10)):
    return Job("Cliente · PRD", name, count, "BATCH", status, start, None, seconds, NOW)


class MailSettingsTests(unittest.TestCase):
    def test_reads_account_recipients_and_gmail_defaults(self):
        self.assertEqual(alertas.mail_settings(VARIABLES), MAIL)
        self.assertEqual((MAIL.server, MAIL.port), ("smtp.gmail.com", 587))
        custom = alertas.mail_settings({
            **VARIABLES, alertas.RECIPIENTS_VARIABLE: " a@x.invalid ;b@x.invalid,, ",
            alertas.SERVER_VARIABLE: "smtp.example.invalid", alertas.PORT_VARIABLE: "2525",
        })
        self.assertEqual(custom.recipients, ("a@x.invalid", "b@x.invalid"))
        self.assertEqual((custom.server, custom.port), ("smtp.example.invalid", 2525))
        self.assertEqual(alertas.mail_settings({**VARIABLES, alertas.PORT_VARIABLE: "abc"}).port, 587)

    def test_missing_data_disables_alerts(self):
        self.assertIsNone(alertas.mail_settings({}))
        for missing in VARIABLES:
            with self.subTest(missing=missing):
                self.assertIsNone(alertas.mail_settings({**VARIABLES, missing: " "}))


class IntervalTests(unittest.TestCase):
    def test_default_is_five_minutes(self):
        self.assertEqual(alertas.check_seconds({}), 300)
        self.assertEqual(alertas.interval_text(300), "5 minutos")

    def test_variable_sets_the_interval_in_minutes(self):
        cases = {"1": 60, " 2 ": 120, "0.5": 30, "0,5": 30, "0.25": 15, "60": 3600, "1.5": 90}
        for value, seconds in cases.items():
            with self.subTest(value=value):
                self.assertEqual(alertas.check_seconds({alertas.INTERVAL_VARIABLE: value}), seconds)
        self.assertEqual(
            [alertas.interval_text(x) for x in (60, 120, 30, 90, 3600)],
            ["1 minuto", "2 minutos", "30 segundos", "90 segundos", "60 minutos"],
        )

    def test_invalid_values_fall_back_to_five_minutes(self):
        for value in ("", "abc", "0", "-1", "0.1", "61", "nan", "inf"):
            with self.subTest(value=value):
                self.assertEqual(alertas.check_seconds({alertas.INTERVAL_VARIABLE: value}), 300)


class MinutesTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "ajustes.json"

    def test_default_is_five_minutes_until_something_is_saved(self):
        self.assertEqual(alertas.read_minutes(self.path), 5)
        alertas.write_minutes(45, self.path)
        self.assertEqual(alertas.read_minutes(self.path), 45)
        self.assertFalse(self.path.with_name("ajustes.json.tmp").exists())

    def test_invalid_values_are_rejected_and_bad_files_fall_back(self):
        for invalid in (0, -5, 1441, 2.5, "10", True, None):
            with self.subTest(minutes=invalid), self.assertRaises(ValueError):
                alertas.write_minutes(invalid, self.path)
        for content in ("", "no es json", "[]", '{"minutes": "10"}', '{"minutes": 0}', '{"otra": 3}'):
            with self.subTest(content=content):
                self.path.write_text(content, encoding="utf-8")
                self.assertEqual(alertas.read_minutes(self.path), 5)

    def test_alerts_are_on_until_switched_off_and_each_setting_keeps_the_other(self):
        self.assertTrue(alertas.read_enabled(self.path))
        alertas.write_minutes(45, self.path)
        alertas.write_enabled(False, self.path)
        self.assertFalse(alertas.read_enabled(self.path))
        self.assertEqual(alertas.read_minutes(self.path), 45)
        alertas.write_minutes(20, self.path)
        self.assertFalse(alertas.read_enabled(self.path))
        alertas.write_enabled(True, self.path)
        self.assertTrue(alertas.read_enabled(self.path))
        self.assertEqual(alertas.read_minutes(self.path), 20)
        for content in ("", "no es json", "[]", '{"enabled": "no"}', '{"enabled": 0}'):
            with self.subTest(content=content):
                self.path.write_text(content, encoding="utf-8")
                self.assertTrue(alertas.read_enabled(self.path))

    def test_excluded_jobs_are_normalised_and_kept_with_the_other_settings(self):
        self.assertEqual(alertas.read_excluded(self.path), [])
        alertas.write_minutes(45, self.path)
        alertas.write_excluded(" zfi_cierre, ZMM* ;\n/iwfnd/metering_agg,, * , ** ,ZMM*", self.path)
        self.assertEqual(alertas.read_excluded(self.path), ["ZFI_CIERRE", "ZMM*", "/IWFND/METERING_AGG"])
        self.assertEqual(alertas.read_minutes(self.path), 45)
        alertas.write_enabled(False, self.path)
        self.assertEqual(alertas.read_excluded(self.path), ["ZFI_CIERRE", "ZMM*", "/IWFND/METERING_AGG"])
        alertas.write_excluded("", self.path)
        self.assertEqual(alertas.read_excluded(self.path), [])
        for content in ("", "[]", '{"excluded": "ZFI"}', '{"excluded": [1, null, "*"]}'):
            with self.subTest(content=content):
                self.path.write_text(content, encoding="utf-8")
                self.assertEqual(alertas.read_excluded(self.path), [])

    def test_excluded_names_match_whole_names_and_wildcards(self):
        excluded = ["ZFI_CIERRE", "ZMM*", "*_NOCTURNO"]
        for name in ("ZFI_CIERRE", "zfi_cierre", "ZMM", "ZMM_REPOSICION", "ZSD_CARGA_NOCTURNO"):
            with self.subTest(name=name):
                self.assertTrue(alertas.is_excluded(name, excluded))
        for name in ("ZFI_CIERRE_2", "XZMM", "ZSD_NOCTURNO_2"):
            with self.subTest(name=name):
                self.assertFalse(alertas.is_excluded(name, excluded))
        self.assertFalse(alertas.is_excluded("ZFI_CIERRE", []))


class LinkTests(unittest.TestCase):
    def test_monitor_url_comes_from_the_deployment(self):
        self.assertEqual(alertas.monitor_url({"APPROUTER_URL": "https://monitor.example.invalid/"}),
                         "https://monitor.example.invalid")
        for value in ("", "  ", "monitor.example.invalid", "javascript:alert(1)", "ftp://x"):
            with self.subTest(value=value):
                self.assertEqual(alertas.monitor_url({"APPROUTER_URL": value}), "")
        self.assertEqual(alertas.monitor_url({}), "")

    def test_link_carries_the_system_and_the_job_safely_encoded(self):
        self.assertEqual(
            alertas.monitor_link("https://monitor.example.invalid", "s4_prd", "ZJOB_LARGO"),
            "https://monitor.example.invalid/?sistema=s4_prd&job=ZJOB_LARGO",
        )
        self.assertEqual(
            alertas.monitor_link("https://m.invalid", "Cliente S.A. & Cía", "/PLMB/JOB A&B=1#x"),
            "https://m.invalid/?sistema=Cliente%20S.A.%20%26%20C%C3%ADa&job=%2FPLMB%2FJOB%20A%26B%3D1%23x",
        )
        self.assertEqual(alertas.monitor_link("", "s4_prd", "ZJOB"), "")
        self.assertEqual(alertas.monitor_link("https://m.invalid", "", "ZJOB"), "")


class MessageTests(unittest.TestCase):
    def test_first_message_for_a_single_job(self):
        message = alertas.jobs_message(MAIL, "Cliente · PRD", [(job(), 615, False)], 5)
        self.assertEqual(message["From"], "avisos@example.invalid")
        self.assertEqual(message["To"], "uno@example.invalid, dos@example.invalid")
        self.assertEqual(message["Subject"], "[Monitor de jobs] ZJOB_LARGO lleva más de 5 min en ejecución · Cliente · PRD")
        body = plain(message)
        for expected in ("ZJOB_LARGO", "Estado:              Superó el límite", "Número (JobCount):   1",
                         "Usuario:             BATCH", "Inicio (Paraguay):   30/11/2026 11:50:00",
                         "Tiempo en ejecución: 10 min 15 s", "Límite configurado: 5 minutos",
                         "se repite en cada revisión (cada 5 minutos)"):
            self.assertIn(expected, body)
        self.assertIn("Job demorado", html(message))
        self.assertNotIn("Ver en el monitor", body)

    def test_reminder_says_the_job_is_still_running(self):
        message = alertas.jobs_message(MAIL, "Cliente · PRD", [(job(), 735, True)], 5, 60)
        self.assertEqual(
            message["Subject"], "[Monitor de jobs] ZJOB_LARGO sigue en ejecución: lleva 12 min 15 s · Cliente · PRD",
        )
        self.assertIn("Estado:              Sigue en ejecución", plain(message))
        self.assertIn("se repite en cada revisión (cada 1 minuto)", plain(message))
        page = html(message)
        self.assertIn("Sigue en ejecución", page)
        self.assertNotIn("Job demorado", page)

    def test_several_jobs_share_one_message_and_each_keeps_its_state(self):
        late = [(job("1"), 600, True), (job("2", name="ZOTRO"), 7500, False)]
        message = alertas.jobs_message(MAIL, "Cliente · PRD", late, 5)
        self.assertEqual(message["Subject"], "[Monitor de jobs] 2 jobs llevan más de 5 min en ejecución · Cliente · PRD")
        body = plain(message)
        self.assertIn("ZOTRO", body)
        self.assertIn("2 h 05 min", body)
        self.assertEqual(body.count("Sigue en ejecución"), 1)
        self.assertEqual(body.count("Superó el límite"), 1)
        reminders = alertas.jobs_message(MAIL, "Cliente · PRD", [(job("1"), 600, True), (job("2"), 700, True)], 5)
        self.assertEqual(
            reminders["Subject"], "[Monitor de jobs] 2 jobs siguen en ejecución, por encima de 5 min · Cliente · PRD",
        )

    def test_each_job_links_to_the_monitor_filtered_by_it(self):
        late = [(job("1"), 600, False), (job("2", name="/PLMB/OTRO JOB"), 700, True)]
        message = alertas.jobs_message(
            MAIL, "Cliente · PRD", late, 5,
            link=lambda item: alertas.monitor_link("https://monitor.example.invalid", "s4_prd", item.name),
        )
        first = "https://monitor.example.invalid/?sistema=s4_prd&job=ZJOB_LARGO"
        second = "https://monitor.example.invalid/?sistema=s4_prd&job=%2FPLMB%2FOTRO%20JOB"
        self.assertIn(f"Ver en el monitor:   {first}", plain(message))
        self.assertIn(f"Ver en el monitor:   {second}", plain(message))
        page = html(message)
        self.assertIn(f'<a href="{first.replace("&", "&amp;")}"', page)
        self.assertIn(f'<a href="{second.replace("&", "&amp;")}"', page)
        self.assertEqual(page.count("Ver en el monitor</a>"), 2)

    def test_line_breaks_in_sap_text_cannot_add_mail_headers(self):
        odd = job(name="ZJOB\r\nBcc: otro@example.invalid")
        message = alertas.jobs_message(MAIL, "Cliente\n· PRD", [(odd, 600, False)], 5)
        self.assertNotIn("\n", message["Subject"])
        self.assertIsNone(message["Bcc"])

    def test_failure_message(self):
        message = alertas.failure_message(MAIL, "Cliente · PRD", "el servicio respondió HTTP 503.")
        self.assertEqual(message["Subject"], "[Monitor de jobs] No se puede consultar Cliente · PRD")
        self.assertIn("últimas 3 revisiones", plain(message))
        self.assertIn("HTTP 503", plain(message))

    def test_failure_message_names_the_configured_interval(self):
        message = alertas.failure_message(MAIL, "Cliente · PRD", "No se pudo conectar.", 60)
        self.assertIn("una cada 1 minuto", plain(message))
        self.assertIn("una cada 1 minuto", html(message))

    def test_messages_carry_an_html_version_with_the_same_data(self):
        late = [(job("1"), 615, False), (job("2", name="ZOTRO"), 7500, False)]
        message = alertas.jobs_message(MAIL, "Cliente · PRD", late, 5)
        self.assertEqual(message.get_content_type(), "multipart/alternative")
        page = html(message)
        self.assertTrue(page.startswith("<!DOCTYPE html>"))
        for expected in ("Monitor de jobs SAP", "Job demorado", "2 jobs llevan más de 5 min en ejecución",
                         "Cliente · PRD", "ZJOB_LARGO", "ZOTRO", "10 min 15 s", "2 h 05 min",
                         "30/11/2026 11:50:00", "BATCH", "Límite configurado: 5 minutos"):
            self.assertIn(expected, page)
        # Sin recursos externos ni enlaces cuando no se conoce la dirección del monitor.
        for forbidden in ("<img", "<script", "http://", "https://", "<link", "<a "):
            self.assertNotIn(forbidden, page)

    def test_only_the_monitor_address_is_linked(self):
        message = alertas.jobs_message(
            MAIL, "Cliente · PRD", [(job(), 600, False)], 5,
            link=lambda item: alertas.monitor_link("https://monitor.example.invalid", "s4_prd", item.name),
        )
        page = html(message)
        self.assertEqual(page.count("https://"), 1)
        self.assertEqual(page.count("https://monitor.example.invalid/"), 1)
        for forbidden in ("<img", "<script", "http://", "<link"):
            self.assertNotIn(forbidden, page)

    def test_sap_text_is_escaped_in_the_html_version(self):
        odd = job(name='Z<b>X</b>&"', count="<i>7</i>")
        odd = Job(odd.tenant, odd.name, odd.count, "<script>alert(1)</script>", odd.status, odd.start, odd.end, 600, odd.refreshed)
        page = html(alertas.jobs_message(
            MAIL, "A<br>B", [(odd, 600, False)], 5,
            link=lambda item: alertas.monitor_link("https://m.invalid", 's"><script>', item.name),
        ))
        for raw in ("<b>X</b>", "<i>7</i>", "<script>", "A<br>B", '"><script'):
            self.assertNotIn(raw, page)
        self.assertIn("Z&lt;b&gt;X&lt;/b&gt;&amp;&quot;", page)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", page)
        failure = html(alertas.failure_message(MAIL, "A<br>B", "error <b>raro</b>"))
        self.assertNotIn("<b>raro</b>", failure)
        self.assertIn("error &lt;b&gt;raro&lt;/b&gt;", failure)

    def test_running_seconds_uses_sap_value_or_the_start_time(self):
        self.assertEqual(alertas.running_seconds(job(seconds=42), NOW), 42)
        self.assertEqual(alertas.running_seconds(job(seconds=None), NOW), 600)
        self.assertIsNone(alertas.running_seconds(job(seconds=None, start=None), NOW))


class SendTests(unittest.TestCase):
    def test_sends_over_starttls_with_the_account(self):
        message = alertas.jobs_message(MAIL, "Cliente · PRD", [(job(), 600, False)], 5)
        with patch("smtplib.SMTP") as smtp:
            alertas.send(MAIL, message)
        smtp.assert_called_once_with("smtp.gmail.com", 587, timeout=alertas.SMTP_TIMEOUT)
        server = smtp.return_value.__enter__.return_value
        self.assertEqual([call[0] for call in server.method_calls], ["starttls", "login", "send_message"])
        server.login.assert_called_once_with("avisos@example.invalid", "clave-de-aplicacion")
        server.send_message.assert_called_once_with(message)
        self.assertIsNotNone(server.starttls.call_args.kwargs["context"])


class WatcherTests(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.running = {"Cliente · PRD": []}
        self.errors = {}
        self.minutes = 5
        self.list_error = None
        self.send_fails = False
        self.enabled = True
        self.excluded = []
        log_patch = patch("alertas.log")
        self.log = log_patch.start()
        self.addCleanup(log_patch.stop)
        self.watcher = alertas.Watcher(
            MAIL, self.systems, send_message=self.send, minutes=lambda: self.minutes, now=lambda: NOW,
            interval=60, url="https://monitor.example.invalid", enabled=lambda: self.enabled,
            excluded=lambda: self.excluded,
        )

    def test_excluded_jobs_are_not_reported_and_start_over_when_included_again(self):
        self.running["Cliente · PRD"] = [job("1", seconds=900, name="ZMM_REPOSICION"), job("2", seconds=900)]
        self.excluded = ["ZMM*"]
        self.watcher.check()
        self.assertEqual(self.subjects(), ["[Monitor de jobs] ZJOB_LARGO lleva más de 5 min en ejecución · Cliente · PRD"])
        self.assertNotIn("ZMM_REPOSICION", plain(self.sent[0]))
        # Con todos excluidos no sale nada.
        self.excluded = ["ZMM*", "ZJOB_LARGO"]
        self.watcher.check()
        self.assertEqual(len(self.sent), 1)
        # Al sacarlos de la lista, los dos llegan como primer aviso.
        self.excluded = []
        self.watcher.check()
        self.assertEqual(self.subjects()[1], "[Monitor de jobs] 2 jobs llevan más de 5 min en ejecución · Cliente · PRD")
        self.assertEqual(plain(self.sent[1]).count("Superó el límite"), 2)

    def test_nothing_is_sent_while_switched_off_and_resuming_starts_over(self):
        self.running["Cliente · PRD"] = [job("2", seconds=300)]
        self.watcher.check()
        self.enabled = False
        self.errors["Cliente · PRD"] = "sin conexión"
        for _ in range(alertas.FAILURES_BEFORE_ALERT + 1):
            self.watcher.check()
        self.assertEqual(len(self.sent), 1)
        # Al encender, el job que seguía corriendo llega como un primer aviso.
        self.enabled = True
        del self.errors["Cliente · PRD"]
        self.running["Cliente · PRD"] = [job("2", seconds=900)]
        self.watcher.check()
        self.assertEqual(
            self.subjects()[1], "[Monitor de jobs] ZJOB_LARGO lleva más de 5 min en ejecución · Cliente · PRD",
        )

    def systems(self):
        if self.list_error:
            raise ValueError(self.list_error)
        return [(name, lambda name=name: self.fetch(name), f"destino {name[-3:]}") for name in self.running]

    def fetch(self, name):
        if name in self.errors:
            raise ValueError(self.errors[name])
        return list(self.running[name])

    def send(self, mail, message):
        if self.send_fails:
            raise smtplib.SMTPAuthenticationError(535, b"clave incorrecta")
        self.sent.append(message)

    def subjects(self):
        return [message["Subject"] for message in self.sent]

    def test_job_over_the_limit_is_reported_on_every_check_while_it_runs(self):
        self.running["Cliente · PRD"] = [job("1", seconds=299), job("2", seconds=300), job("3", seconds=4000, status="F")]
        self.watcher.check()
        self.assertEqual(self.subjects(), ["[Monitor de jobs] ZJOB_LARGO lleva más de 5 min en ejecución · Cliente · PRD"])
        self.assertIn("Número (JobCount):   2", plain(self.sent[0]))
        self.assertNotIn("JobCount):   1", plain(self.sent[0]))
        self.assertNotIn("JobCount):   3", plain(self.sent[0]))
        # Sigue corriendo: la revisión siguiente manda un recordatorio.
        self.running["Cliente · PRD"] = [job("1", seconds=299), job("2", seconds=360)]
        self.watcher.check()
        self.assertEqual(
            self.subjects()[1], "[Monitor de jobs] ZJOB_LARGO sigue en ejecución: lleva 6 min 00 s · Cliente · PRD",
        )
        # Otro job cruza el límite: un solo correo con los dos, cada uno con su estado.
        self.running["Cliente · PRD"] = [job("1", seconds=301), job("2", seconds=420)]
        self.watcher.check()
        self.assertEqual(len(self.sent), 3)
        body = plain(self.sent[2])
        self.assertEqual((body.count("Superó el límite"), body.count("Sigue en ejecución")), (1, 1))
        # Y así en cada revisión, sin tope, hasta que terminan.
        for _ in range(5):
            self.watcher.check()
        self.assertEqual(len(self.sent), 8)
        self.running["Cliente · PRD"] = []
        self.watcher.check()
        self.assertEqual(len(self.sent), 8)

    def test_a_job_under_the_limit_sends_nothing(self):
        self.running["Cliente · PRD"] = [job("1", seconds=120)]
        for _ in range(3):
            self.watcher.check()
        self.assertEqual(self.sent, [])

    def test_mail_links_to_the_monitor_with_the_system_and_job(self):
        self.running["Cliente · PRD"] = [job("1")]
        self.watcher.check()
        self.assertIn(
            "Ver en el monitor:   https://monitor.example.invalid/?sistema=destino%20PRD&job=ZJOB_LARGO",
            plain(self.sent[0]),
        )

    def test_changing_the_limit_on_screen_applies_on_the_next_check(self):
        self.running["Cliente · PRD"] = [job("1", seconds=600)]
        self.minutes = 30
        self.watcher.check()
        self.assertEqual(self.sent, [])
        self.minutes = 10
        self.watcher.check()
        self.assertIn("más de 10 min", self.subjects()[0])
        # Subir el límite por encima de lo que lleva el job corta los recordatorios.
        self.minutes = 30
        self.watcher.check()
        self.assertEqual(len(self.sent), 1)

    def test_finished_jobs_are_forgotten_and_each_system_is_separate(self):
        self.running = {"Cliente · PRD": [job("1")], "Cliente · QAS": [job("1")]}
        self.watcher.check()
        self.assertEqual(len(self.sent), 2)
        self.running["Cliente · PRD"] = []
        self.watcher.check()
        self.assertEqual(len(self.sent), 3)
        self.assertEqual(self.watcher.notified, {"Cliente · PRD": set(), "Cliente · QAS": {"ZJOB_LARGO/1"}})
        del self.running["Cliente · QAS"]
        self.watcher.check()
        self.assertEqual(list(self.watcher.notified), ["Cliente · PRD"])

    def test_failed_delivery_does_not_count_as_a_first_notice(self):
        self.running["Cliente · PRD"] = [job("1")]
        self.send_fails = True
        self.watcher.check()
        self.assertEqual(self.sent, [])
        self.assertNotIn("clave incorrecta", " ".join(str(call) for call in self.log.call_args_list))
        self.send_fails = False
        self.watcher.check()
        self.assertIn("lleva más de 5 min", self.subjects()[0])

    def test_three_failed_checks_in_a_row_send_one_warning(self):
        self.errors["Cliente · PRD"] = "el servicio de jobs de SAP respondió HTTP 503."
        self.watcher.check()
        self.watcher.check()
        self.assertEqual(self.sent, [])
        self.watcher.check()
        self.assertEqual(self.subjects(), ["[Monitor de jobs] No se puede consultar Cliente · PRD"])
        self.assertIn("una cada 1 minuto", plain(self.sent[0]))
        self.watcher.check()
        self.watcher.check()
        self.assertEqual(len(self.sent), 1)
        # Al volver no se avisa, pero una nueva caída sí.
        del self.errors["Cliente · PRD"]
        self.watcher.check()
        self.assertEqual(len(self.sent), 1)
        self.errors["Cliente · PRD"] = "No se pudo conectar."
        for _ in range(3):
            self.watcher.check()
        self.assertEqual(len(self.sent), 2)

    def test_one_failing_system_does_not_stop_the_others(self):
        self.running = {"Cliente · DEV": [], "Cliente · PRD": [job("1")]}
        self.errors["Cliente · DEV"] = "No se pudo conectar."
        self.watcher.check()
        self.assertEqual(len(self.sent), 1)
        self.assertIn("Cliente · PRD", self.subjects()[0])

    def test_failing_to_list_the_systems_also_warns(self):
        self.list_error = "el Destination service respondió HTTP 401."
        for _ in range(3):
            self.watcher.check()
        self.assertEqual(self.subjects(), ["[Monitor de jobs] No se puede consultar la lista de sistemas"])

    def test_isolated_failures_do_not_warn(self):
        self.errors["Cliente · PRD"] = "No se pudo conectar."
        self.watcher.check()
        self.watcher.check()
        del self.errors["Cliente · PRD"]
        self.watcher.check()
        self.errors["Cliente · PRD"] = "No se pudo conectar."
        self.watcher.check()
        self.watcher.check()
        self.assertEqual(self.sent, [])


class BtpSystemsTests(unittest.TestCase):
    def test_lists_destinations_and_asks_sap_only_for_running_jobs(self):
        tenants = {
            "s4_prd": {"name": "Cliente", "environment": "PRD", "destination": "s4_prd"},
            "s4_x": {"name": "Otro", "environment": "", "destination": "s4_x"},
        }
        with patch("destinations.service_credentials", return_value={"c": 1}), \
                patch("destinations.connectivity_credentials", return_value={"p": 2}), \
                patch("destinations.list_tenants", return_value=tenants), \
                patch("destinations.resolve", return_value="conexión") as resolve, \
                patch("alertas.fetch_jobs", return_value=[job()]) as fetch:
            systems = alertas.btp_systems()
            self.assertEqual([(name, key) for name, _, key in systems], [("Cliente · PRD", "s4_prd"), ("Otro", "s4_x")])
            self.assertEqual(systems[1][1](), [job()])
        resolve.assert_called_once_with({"c": 1}, {"p": 2}, "s4_x")
        fetch.assert_called_once_with("conexión", "Otro", statuses=("R",))

    def test_without_destination_service_it_reports_the_problem(self):
        with patch("destinations.service_credentials", return_value=None):
            with self.assertRaisesRegex(ValueError, "Destination service"):
                alertas.btp_systems()


class MainTests(unittest.TestCase):
    def test_without_mail_variables_it_idles_instead_of_exiting(self):
        with patch.dict(os.environ, {alertas.USER_VARIABLE: ""}), patch("alertas.log") as log, \
                patch("alertas.time.sleep", side_effect=KeyboardInterrupt), patch("alertas.Watcher") as watcher:
            with self.assertRaises(KeyboardInterrupt):
                alertas.main()
        watcher.assert_not_called()
        self.assertIn("desactivados", log.call_args.args[0])

    def test_an_unexpected_error_in_a_check_does_not_end_the_process(self):
        checks = MagicMock(side_effect=[RuntimeError("inesperado"), None])
        sleeps = MagicMock(side_effect=[None, KeyboardInterrupt])
        with patch.dict(os.environ, {**VARIABLES, alertas.INTERVAL_VARIABLE: ""}), patch("alertas.log") as log, \
                patch("alertas.time.sleep", sleeps), patch("alertas.Watcher") as watcher:
            watcher.return_value.check = checks
            with self.assertRaises(KeyboardInterrupt):
                alertas.main()
        self.assertEqual(checks.call_count, 2)
        sleeps.assert_called_with(300)
        logged = " ".join(str(call) for call in log.call_args_list)
        self.assertIn("RuntimeError", logged)
        self.assertNotIn("clave-de-aplicacion", logged)


class MainIntervalTests(unittest.TestCase):
    def test_the_configured_interval_drives_the_loop_and_the_warning_text(self):
        sleeps = MagicMock(side_effect=KeyboardInterrupt)
        with patch.dict(os.environ, {**VARIABLES, alertas.INTERVAL_VARIABLE: "1", "APPROUTER_URL": "https://monitor.example.invalid/"}), patch("alertas.log") as log, \
                patch("alertas.time.sleep", sleeps), patch("alertas.Watcher") as watcher:
            with self.assertRaises(KeyboardInterrupt):
                alertas.main()
        sleeps.assert_called_once_with(60)
        self.assertEqual(watcher.call_args.kwargs["interval"], 60)
        self.assertEqual(watcher.call_args.kwargs["url"], "https://monitor.example.invalid")
        self.assertIn("revisión cada 1 minuto", log.call_args_list[0].args[0])


class AlertSettingsUITests(unittest.TestCase):
    """El límite de minutos se cambia en el engranaje de la pantalla."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "ajustes.json"
        for patcher in (
            patch("alertas.SETTINGS_FILE", self.path),
            patch("alertas.read_minutes", lambda: alertas_read(self.path)),
            patch("alertas.write_minutes", lambda minutes: alertas_write(minutes, self.path)),
            patch("alertas.read_enabled", lambda: alertas_read_enabled(self.path)),
            patch("alertas.write_enabled", lambda enabled: alertas_write_enabled(enabled, self.path)),
            patch("alertas.read_excluded", lambda: alertas_read_excluded(self.path)),
            patch("alertas.write_excluded", lambda text: alertas_write_excluded(text, self.path)),
            patch("fiori_table.fiori_table", return_value=None),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def app(self, environ):
        environ_patch = patch.dict(os.environ, environ)
        environ_patch.start()
        self.addCleanup(environ_patch.stop)
        app = AppTest.from_file(str(PROJECT / "app.py"), default_timeout=20)
        app.secrets["systems"] = {"dev": {"name": "P", "url": "http://h:8000", "username": "f", "password": "f"}}
        app.run()
        self.assertFalse(bool(app.exception))
        return app

    def test_setting_is_hidden_without_mail_variables(self):
        app = self.app({alertas.USER_VARIABLE: ""})
        self.assertFalse(bool(app.number_input))

    def test_setting_shows_the_saved_limit_and_saves_changes(self):
        app = self.app(VARIABLES)
        [field] = app.number_input
        self.assertEqual(field.value, 5)
        self.assertTrue(any("2 destinatarios" in caption.value for caption in app.caption))
        field.set_value(20).run()
        self.assertFalse(bool(app.exception))
        self.assertEqual(alertas_read(self.path), 20)
        self.assertEqual(app.number_input[0].value, 20)
        # Otra sesión, u otro usuario, ve el valor guardado.
        other = self.app(VARIABLES)
        self.assertEqual(other.number_input[0].value, 20)

    def test_switch_starts_on_and_switching_it_off_is_saved_for_everyone(self):
        app = self.app(VARIABLES)
        [switch] = app.toggle
        self.assertTrue(switch.value)
        switch.set_value(False).run()
        self.assertFalse(bool(app.exception))
        self.assertFalse(alertas_read_enabled(self.path))
        self.assertTrue(any("están apagados" in caption.value for caption in app.caption))
        other = self.app(VARIABLES)
        self.assertFalse(other.toggle[0].value)
        other.toggle[0].set_value(True).run()
        self.assertTrue(alertas_read_enabled(self.path))
        self.assertEqual(alertas_read(self.path), 5)

    def test_excluded_jobs_are_saved_tidied_up_and_shown_to_everyone(self):
        app = self.app(VARIABLES)
        [field] = [item for item in app.text_input if item.key == "alert_excluded"]
        self.assertEqual(field.value, "")
        field.set_value("zfi_cierre; ZMM*, *").run()
        self.assertFalse(bool(app.exception))
        self.assertEqual(alertas_read_excluded(self.path), ["ZFI_CIERRE", "ZMM*"])
        [field] = [item for item in app.text_input if item.key == "alert_excluded"]
        self.assertEqual(field.value, "ZFI_CIERRE, ZMM*")
        other = self.app(VARIABLES)
        [field] = [item for item in other.text_input if item.key == "alert_excluded"]
        self.assertEqual(field.value, "ZFI_CIERRE, ZMM*")
        field.set_value("").run()
        self.assertEqual(alertas_read_excluded(self.path), [])
        self.assertEqual(alertas_read(self.path), 5)

    def test_switch_is_hidden_without_mail_variables(self):
        app = self.app({alertas.USER_VARIABLE: ""})
        self.assertFalse(bool(app.toggle))


alertas_read = alertas.read_minutes
alertas_write = alertas.write_minutes
alertas_read_enabled = alertas.read_enabled
alertas_write_enabled = alertas.write_enabled
alertas_read_excluded = alertas.read_excluded
alertas_write_excluded = alertas.write_excluded


if __name__ == "__main__":
    unittest.main()
