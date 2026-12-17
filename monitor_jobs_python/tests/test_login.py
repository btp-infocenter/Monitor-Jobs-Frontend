"""Comprobaciones del acceso con usuario y contraseña; solo usan credenciales ficticias."""

import os
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

import login
from jobs import SAP_TIME, Job

PROJECT = Path(__file__).resolve().parents[1]
ACCESS = login.Access("monitor", "clave-ficticia")
NOW = 1_800_000_000.0
CF = {"VCAP_APPLICATION": "{}"}


class SettingsTests(unittest.TestCase):
    def test_local_without_variables_runs_without_login(self):
        self.assertIsNone(login.settings({}))
        self.assertIsNone(login.settings({login.USER_VARIABLE: "monitor"}))

    def test_in_btp_missing_variables_block_everyone(self):
        for environ in (CF, {**CF, login.USER_VARIABLE: "monitor"}, {**CF, login.PASSWORD_VARIABLE: "x"},
                        {**CF, login.USER_VARIABLE: "  ", login.PASSWORD_VARIABLE: "x"}):
            with self.subTest(environ=environ), self.assertRaisesRegex(ValueError, "no está configurado"):
                login.settings(environ)

    def test_reads_credentials_and_session_hours(self):
        environ = {**CF, login.USER_VARIABLE: " monitor ", login.PASSWORD_VARIABLE: " con espacios "}
        self.assertEqual(login.settings(environ), login.Access("monitor", " con espacios ", 8.0))
        self.assertEqual(login.settings({**environ, login.HOURS_VARIABLE: "1"}).seconds, 3600)
        for invalid in ("", "ocho", "0", "-2", "100000"):
            with self.subTest(hours=invalid):
                self.assertEqual(login.settings({**environ, login.HOURS_VARIABLE: invalid}).hours, 8.0)


class CredentialTests(unittest.TestCase):
    def test_only_the_configured_user_and_password_pass(self):
        self.assertTrue(login.check(ACCESS, "monitor", "clave-ficticia"))
        self.assertTrue(login.check(ACCESS, " monitor ", "clave-ficticia"))
        for user, password in (("monitor", "otra"), ("otro", "clave-ficticia"), ("", ""),
                               ("monitor", "clave-ficticia "), ("MONITOR", "clave-ficticia"), ("monitor", "ñandú")):
            with self.subTest(user=user, password=password):
                self.assertFalse(login.check(ACCESS, user, password))


class TokenTests(unittest.TestCase):
    def test_token_is_valid_until_it_expires(self):
        token = login.issue_token(ACCESS, NOW)
        self.assertTrue(login.valid_token(ACCESS, token, NOW))
        self.assertTrue(login.valid_token(ACCESS, token, NOW + 8 * 3600 - 1))
        self.assertFalse(login.valid_token(ACCESS, token, NOW + 8 * 3600))

    def test_changing_the_password_or_user_invalidates_tokens(self):
        token = login.issue_token(ACCESS, NOW)
        self.assertFalse(login.valid_token(login.Access("monitor", "clave-nueva"), token, NOW))
        self.assertFalse(login.valid_token(login.Access("otro", "clave-ficticia"), token, NOW))

    def test_altered_or_malformed_tokens_are_rejected(self):
        token = login.issue_token(ACCESS, NOW)
        expires, signature = token.split(".")
        later = f"{int(expires) + 3600}.{signature}"
        for bad in (None, "", 5, "abc", ".", f"{expires}.", f".{signature}", later, token[:-1] + "0", token + "0",
                    f"{expires}.{'0' * 64}", f"١٢٣.{signature}"):
            with self.subTest(token=bad):
                self.assertFalse(login.valid_token(ACCESS, bad, NOW))

    def test_shorter_session_setting_rejects_longer_tokens(self):
        token = login.issue_token(ACCESS, NOW)
        self.assertFalse(login.valid_token(login.Access("monitor", "clave-ficticia", 1.0), token, NOW))


class FailureTests(unittest.TestCase):
    def setUp(self):
        login._failures.clear()
        self.addCleanup(login._failures.clear)

    def test_five_failures_make_that_client_wait(self):
        for _ in range(login.MAX_FAILURES - 1):
            login.record_failure("10.0.0.1", NOW)
        self.assertEqual(login.wait_seconds("10.0.0.1", NOW), 0)
        login.record_failure("10.0.0.1", NOW)
        self.assertEqual(login.wait_seconds("10.0.0.1", NOW), login.BLOCK_SECONDS)
        self.assertEqual(login.wait_seconds("10.0.0.1", NOW + 29.5), 1)
        self.assertEqual(login.wait_seconds("10.0.0.1", NOW + 30), 0)
        self.assertEqual(login.wait_seconds("10.0.0.2", NOW), 0)

    def test_success_forgets_previous_failures(self):
        for _ in range(login.MAX_FAILURES - 1):
            login.record_failure("10.0.0.1", NOW)
        login.record_success("10.0.0.1")
        login.record_failure("10.0.0.1", NOW)
        self.assertEqual(login.wait_seconds("10.0.0.1", NOW), 0)

    def test_tracked_clients_are_bounded(self):
        for index in range(login.TRACKED_CLIENTS + 50):
            login.record_failure(f"cliente-{index}", NOW)
        self.assertEqual(len(login._failures), login.TRACKED_CLIENTS)


class LoginUITests(unittest.TestCase):
    """La pantalla: formulario, sesión guardada en el navegador y cierre de sesión."""

    def setUp(self):
        login._failures.clear()
        self.addCleanup(login._failures.clear)
        environ = patch.dict(os.environ, {login.USER_VARIABLE: "monitor", login.PASSWORD_VARIABLE: "clave-ficticia"})
        environ.start()
        self.addCleanup(environ.stop)
        for target, kwargs in (
            ("jobs.fetch_jobs", {"return_value": [Job(
                "Prueba · DEV", "ZTEST", "1", "ABAP", "F",
                datetime(2026, 11, 19, 9, 0, tzinfo=SAP_TIME), None, 0, datetime(2026, 11, 19, 12, 0, tzinfo=timezone.utc),
            )]}),
            ("fiori_table.fiori_table", {"return_value": None}),
            # El navegador contesta que no hay ningún pase guardado.
            ("login.browser_session", {"return_value": ""}),
        ):
            patcher = patch(target, **kwargs)
            setattr(self, target.split(".")[1], patcher.start())
            self.addCleanup(patcher.stop)
        self.app = AppTest.from_file(str(PROJECT / "app.py"), default_timeout=20)
        self.app.secrets["systems"] = {
            "dev": {"name": "Prueba", "environment": "DEV", "url": "http://10.20.10.144:8000",
                    "username": "ficticio", "password": "ficticio"},
        }

    def run_app(self):
        self.app.run()
        self.assertFalse(bool(self.app.exception), "La aplicación mostró una excepción")

    def sign_in(self, user="monitor", password="clave-ficticia"):
        self.app.text_input[0].input(user)
        self.app.text_input[1].input(password)
        next(b for b in self.app.button if b.label == "Iniciar sesión").click()
        self.run_app()

    def monitor_is_shown(self):
        return any(b.label == "Ir" for b in self.app.button)

    def test_monitor_is_hidden_until_signing_in(self):
        self.run_app()
        self.assertFalse(self.monitor_is_shown())
        self.assertFalse(bool(self.app.selectbox))
        self.assertEqual([x.label for x in self.app.text_input], ["Usuario", "Contraseña"])
        self.assertFalse(any(b.key == "log_out" for b in self.app.button))
        self.fetch_jobs.assert_not_called()

    def test_wrong_credentials_are_rejected_without_saying_which(self):
        self.run_app()
        self.sign_in(password="otra")
        self.assertFalse(self.monitor_is_shown())
        self.assertEqual([e.value for e in self.app.error], ["Usuario o contraseña incorrectos."])
        self.sign_in(user="otro")
        self.assertEqual([e.value for e in self.app.error], ["Usuario o contraseña incorrectos."])
        self.assertIsNone(self.browser_session.call_args.kwargs["set_token"])

    def test_right_credentials_open_the_monitor_and_save_a_token(self):
        self.run_app()
        self.sign_in()
        self.assertTrue(self.monitor_is_shown())
        self.assertTrue(any(b.key == "log_out" for b in self.app.button))
        saved = [c.kwargs["set_token"] for c in self.browser_session.call_args_list if c.kwargs["set_token"]]
        self.assertEqual(len(saved), 1)
        self.assertTrue(login.valid_token(ACCESS, saved[0], login.now()))
        self.assertEqual(self.browser_session.call_args.kwargs["max_age"], 8 * 3600)
        # La pestaña abierta sigue con sesión aunque el pase del navegador desaparezca.
        self.run_app()
        self.assertTrue(self.monitor_is_shown())

    def test_saved_token_skips_the_form_after_a_reload(self):
        self.browser_session.return_value = login.issue_token(ACCESS, login.now())
        self.run_app()
        self.assertTrue(self.monitor_is_shown())
        self.assertFalse(any(x.label == "Contraseña" for x in self.app.text_input))

    def test_expired_or_foreign_tokens_show_the_form(self):
        for token in (login.issue_token(ACCESS, login.now() - 9 * 3600),
                      login.issue_token(login.Access("monitor", "clave-vieja"), login.now()), "basura", None):
            with self.subTest(token=token):
                self.app = AppTest.from_file(str(PROJECT / "app.py"), default_timeout=20)
                self.browser_session.return_value = token
                self.run_app()
                self.assertFalse(self.monitor_is_shown())
                self.assertEqual(len(self.app.text_input), 2)

    def test_five_failures_block_even_the_right_password(self):
        self.run_app()
        for _ in range(login.MAX_FAILURES):
            self.sign_in(password="otra")
        self.sign_in()
        self.assertFalse(self.monitor_is_shown())
        self.assertIn("Demasiados intentos", self.app.error[0].value)

    def test_signing_out_clears_the_token_and_the_results(self):
        self.browser_session.return_value = login.issue_token(ACCESS, login.now())
        self.run_app()
        self.app.text_input[0].input("Z*")
        next(b for b in self.app.button if b.label == "Ir").click()
        self.run_app()
        self.assertIn("snapshot", self.app.session_state)
        next(b for b in self.app.button if b.key == "log_out").click()
        self.run_app()
        self.assertFalse(self.monitor_is_shown())
        self.assertNotIn("snapshot", self.app.session_state)
        self.assertTrue(any(c.kwargs["clear"] for c in self.browser_session.call_args_list))
        # El navegador todavía informa el pase viejo en esta sesión: no debe volver a entrar solo.
        self.run_app()
        self.assertFalse(self.monitor_is_shown())
        self.sign_in()
        self.assertTrue(self.monitor_is_shown())

    def test_mail_link_is_applied_after_signing_in(self):
        self.app.query_params["sistema"] = "dev"
        self.app.query_params["job"] = "ZTEST"
        self.run_app()
        self.assertFalse(self.monitor_is_shown())
        self.fetch_jobs.assert_not_called()
        self.sign_in()
        self.assertTrue(self.monitor_is_shown())
        self.fetch_jobs.assert_called_once()
        self.assertEqual(self.fetch_jobs.call_args.kwargs["job_name"], "ZTEST")

    def test_in_btp_without_variables_nobody_gets_in(self):
        with patch.dict(os.environ, {"VCAP_APPLICATION": "{}", login.PASSWORD_VARIABLE: ""}):
            self.run_app()
            self.assertFalse(self.monitor_is_shown())
            self.assertFalse(bool(self.app.text_input))
            self.assertIn("no está configurado", self.app.error[0].value)


if __name__ == "__main__":
    unittest.main()
