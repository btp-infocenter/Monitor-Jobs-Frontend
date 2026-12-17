import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from dataclasses import replace

from app import (
    ALL_DATES, CUSTOM_RANGE, date_bounds, duration, duration_alert, job_seconds, jobs_csv, table_rows,
)
from jobs import SAP_TIME, Job


PROJECT = Path(__file__).resolve().parents[1]
TODAY = date(2026, 11, 19)


def make_job(count="9115700", status="R", name="ZTEST_JOB_ACTIVO", user="ABAP", start_day=19):
    start = datetime(2026, 11, start_day, 9, 11, 57, tzinfo=SAP_TIME)
    return Job("Prueba · DEV", name, count, user, status, start, None, 1,
               datetime(2026, 11, 19, 12, 11, 58, tzinfo=timezone.utc))


class DateBoundsTests(unittest.TestCase):
    def test_periods(self):
        self.assertEqual(date_bounds("Hoy", TODAY), (TODAY, TODAY))
        self.assertEqual(date_bounds("Ayer", TODAY), (date(2026, 11, 18), date(2026, 11, 18)))
        self.assertEqual(date_bounds("Últimos 7 días", TODAY), (date(2026, 11, 13), TODAY))
        self.assertEqual(date_bounds("Últimos 30 días", TODAY), (date(2026, 10, 21), TODAY))
        self.assertEqual(date_bounds(ALL_DATES, TODAY), (None, None))
        self.assertEqual(
            date_bounds(CUSTOM_RANGE, TODAY, date(2026, 9, 1), date(2026, 9, 30)),
            (date(2026, 9, 1), date(2026, 9, 30)),
        )

    def test_invalid_periods(self):
        with self.assertRaisesRegex(ValueError, "período válido"):
            date_bounds("Última hora", TODAY)
        with self.assertRaisesRegex(ValueError, "Completá"):
            date_bounds(CUSTOM_RANGE, TODAY, None, TODAY)
        with self.assertRaisesRegex(ValueError, "anterior"):
            date_bounds(CUSTOM_RANGE, TODAY, TODAY, TODAY - timedelta(days=1))

    def test_duration(self):
        self.assertEqual(duration(None), "—")
        self.assertEqual(duration(1), "00:00:01")
        self.assertEqual(duration(3_725), "01:02:05")
        self.assertEqual(duration(90_061), "1 d 01:01:01")


class JobSecondsTests(unittest.TestCase):
    CHECKED = datetime(2026, 11, 19, 12, 12, 0, tzinfo=timezone.utc)

    def test_finished_job_uses_start_and_end_because_sap_sends_zero(self):
        end = datetime(2026, 11, 19, 9, 12, 27, tzinfo=SAP_TIME)
        finished = replace(make_job(status="F"), end=end, elapsed_secs=0)
        self.assertEqual(job_seconds(finished, self.CHECKED, self.CHECKED + timedelta(hours=1)), 30)

    def test_active_job_keeps_counting_after_the_query(self):
        active = replace(make_job(status="R"), elapsed_secs=40)
        self.assertEqual(job_seconds(active, self.CHECKED, self.CHECKED), 40)
        self.assertEqual(job_seconds(active, self.CHECKED, self.CHECKED + timedelta(seconds=25)), 65)
        self.assertEqual(job_seconds(active, self.CHECKED, self.CHECKED - timedelta(seconds=5)), 40)

    def test_active_counter_turns_yellow_at_30_seconds_and_red_at_one_minute(self):
        active = make_job(status="R")
        self.assertEqual(
            [duration_alert(active, secs) for secs in (None, 0, 29, 30, 59, 60, 3_600)],
            [None, None, None, "yellow", "yellow", "red", "red"],
        )
        self.assertIsNone(duration_alert(make_job(status="F"), 3_600))

    def test_job_without_start_has_no_duration(self):
        planned = replace(make_job(status="P"), start=None, elapsed_secs=0)
        self.assertIsNone(job_seconds(planned, self.CHECKED, self.CHECKED))


class ExportTests(unittest.TestCase):
    def test_csv_has_one_line_per_job_and_opens_in_excel(self):
        checked = datetime(2026, 11, 19, 12, 12, 0, tzinfo=timezone.utc)
        rows = table_rows([make_job("7", "F", name="ZÑANDÚ;X")], lambda job: job_seconds(job, checked, checked), "dark")
        text = jobs_csv(rows).decode("utf-8-sig")
        self.assertTrue(jobs_csv(rows).startswith(b"\xef\xbb\xbf"))
        self.assertEqual(text.splitlines(), [
            "Job;Número;Estado;Usuario;Inicio;Fin;Duración",
            '"ZÑANDÚ;X";7;Finalizado (FINISHED);ABAP;19/11/2026 09:11:57;—;00:00:01',
        ])


class AppUITests(unittest.TestCase):
    def setUp(self):
        query_patch = patch("jobs.fetch_jobs", return_value=[])
        self.query = query_patch.start()
        self.addCleanup(query_patch.stop)
        # La tabla es un componente del navegador: se reemplaza para ver qué filas recibe.
        table_patch = patch("fiori_table.fiori_table", return_value=None)
        self.table = table_patch.start()
        self.addCleanup(table_patch.stop)
        self.app = AppTest.from_file(str(PROJECT / "app.py"), default_timeout=20)
        self.app.secrets["systems"] = {
            "dev": {
                "name": "Prueba", "environment": "DEV", "url": "http://10.20.10.144:8000",
                "username": "ficticio", "password": "ficticio", "sap_client": "100",
            },
        }
        self.app.run()
        self.assert_clean()

    def assert_clean(self):
        self.assertFalse(bool(self.app.exception), "La aplicación mostró una excepción")

    def selectbox(self, label):
        return next(widget for widget in self.app.selectbox if widget.label == label)

    def column(self, name):
        """Valores de una columna en las filas que recibió la tabla en la última ejecución."""
        return [row[name] for row in self.table.call_args.args[1]]

    def submit(self, name="Z*"):
        if name is not None:
            self.app.text_input[0].input(name).run()
        next(button for button in self.app.button if button.label == "Ir").click().run()
        self.assert_clean()

    def test_default_query_is_today_without_automatic_requests(self):
        self.assertEqual(
            [widget.label for widget in self.app.selectbox],
            ["Cliente y ambiente", "Período (fecha de inicio)", "Cantidad de jobs", "Actualización automática"],
        )
        self.assertEqual(self.selectbox("Actualización automática").options, [
            "Desactivada", "Cada 5 segundos", "Cada 10 segundos", "Cada 15 segundos", "Cada 20 segundos", "Cada 25 segundos",
            "Cada 30 segundos", "Cada 35 segundos", "Cada 40 segundos", "Cada 45 segundos",
            "Cada 50 segundos", "Cada 55 segundos", "Cada 1 minuto",
        ])
        self.assertEqual(self.app.multiselect[0].label, "Estado en SAP")
        self.assertEqual(self.selectbox("Cantidad de jobs").value, 10)
        self.assertEqual(self.selectbox("Cliente y ambiente").options, ["Prueba · DEV"])
        self.assertEqual(self.selectbox("Período (fecha de inicio)").value, "Hoy")
        self.query.assert_not_called()
        self.submit()
        connection, tenant = self.query.call_args.args
        self.assertEqual(tenant, "Prueba · DEV")
        self.assertEqual(connection.url, "http://10.20.10.144:8000")
        self.assertEqual(connection.sap_client, "100")
        today = datetime.now(SAP_TIME).date()
        kwargs = self.query.call_args.kwargs
        self.assertEqual((kwargs["date_from"], kwargs["date_to"]), (today, today))
        self.assertEqual((kwargs["job_name"], kwargs["statuses"]), ("Z*", ()))
        self.assertEqual(kwargs["limit"], 10)
        self.assertTrue(callable(kwargs["on_progress"]))
        self.assertEqual(len(self.app.info), 1)

    def test_sap_filters_are_sent_to_the_query(self):
        self.app.multiselect[0].select("R").select("A").run()
        self.app.text_input[0].input(" ztest_job* ").run()
        self.selectbox("Período (fecha de inicio)").select(ALL_DATES).run()
        self.selectbox("Cantidad de jobs").select(0).run()
        self.submit(name=None)
        kwargs = self.query.call_args.kwargs
        self.assertIsNone(kwargs["limit"])
        self.assertEqual((kwargs["job_name"], kwargs["statuses"]), ("ZTEST_JOB*", ("R", "A")))
        self.assertEqual((kwargs["date_from"], kwargs["date_to"]), (None, None))

    def test_job_name_is_required_to_query(self):
        for name in (None, "*", " ** "):
            with self.subTest(name=name):
                self.submit(name=name)
                self.query.assert_not_called()
                self.assertEqual(len(self.app.error), 1)
                self.assertIn("Ingresá el nombre del job", self.app.error[0].value)

    def test_reversed_custom_range_is_rejected_without_querying(self):
        self.selectbox("Período (fecha de inicio)").select(CUSTOM_RANGE).run()
        self.app.date_input(key="from_date").set_value(date(2026, 11, 11))
        self.app.date_input(key="to_date").set_value(date(2026, 11, 10))
        self.submit()
        self.query.assert_not_called()
        self.assertEqual(len(self.app.error), 1)

    def test_results_are_listed_newest_first_without_extra_filters(self):
        self.query.return_value = [
            make_job("1", "R", start_day=17), make_job("2", "A", start_day=19), make_job("3", "F", start_day=18),
            make_job("4", "F", name="ZOTRO", user="BATCH", start_day=16),
        ]
        self.submit()
        self.assertEqual(self.column("count"), ["2", "3", "1", "4"])
        self.assertEqual(self.column("status"), [
            "Cancelado (ABORTED)", "Finalizado (FINISHED)", "Activo (RUNNING)", "Finalizado (FINISHED)",
        ])
        self.assertEqual(self.column("name")[-1], "ZOTRO")
        self.assertFalse(bool(self.app.metric))
        # Los únicos desplegables son los de la barra de filtros de la consulta.
        self.assertEqual(
            [widget.label for widget in self.app.selectbox],
            ["Cliente y ambiente", "Período (fecha de inicio)", "Cantidad de jobs", "Actualización automática"],
        )
        self.assertTrue(any("Jobs cargados: 4" in caption.value for caption in self.app.caption))

    def test_selected_row_shows_the_job_detail(self):
        self.query.return_value = [make_job("1", "R"), make_job("2", "A")]
        self.table.return_value = "ZTEST_JOB_ACTIVO/2"
        self.submit()
        detail = " ".join(item.proto.body for item in self.app.get("html"))
        self.assertIn("Cancelado (ABORTED)", detail)
        self.assertIn("Número de job (JobCount)", detail)
        self.assertEqual(self.table.call_args.kwargs["key"][:11], "jobs_table_")

    def test_table_rows_carry_colors_and_sort_values(self):
        self.query.return_value = [replace(make_job("1", "R"), elapsed_secs=75), make_job("2", "F")]
        self.submit()
        columns, rows = self.table.call_args.args
        self.assertEqual([column["label"] for column in columns],
                         ["Job", "Estado", "Usuario", "Inicio", "Fin", "Duración"])
        active = next(row for row in rows if row["count"] == "1")
        self.assertEqual(active["colors"], {"status": "#4db1ff", "duration": "#fa6161"})
        self.assertEqual(active["sort"]["duration"], 75)
        self.assertEqual(active["key"], "ZTEST_JOB_ACTIVO/1")
        download = self.app.get("download_button")
        self.assertEqual(len(download), 1)

    def test_table_shows_real_duration_of_finished_jobs(self):
        end = datetime(2026, 11, 19, 9, 12, 27, tzinfo=SAP_TIME)
        self.query.return_value = [replace(make_job(status="F"), end=end, elapsed_secs=0)]
        self.submit()
        self.assertEqual(self.column("duration"), ["00:00:30"])

    def test_table_renders_with_a_long_running_active_job(self):
        self.query.return_value = [replace(make_job(status="R"), elapsed_secs=75), make_job("2", "F")]
        self.selectbox("Actualización automática").select("Cada 10 segundos").run()
        self.submit()
        self.assertRegex(" ".join(self.column("duration")), r"00:01:1\d")

    def test_active_duration_is_frozen_without_auto_refresh(self):
        self.query.return_value = [replace(make_job(status="R"), elapsed_secs=75)]
        self.submit()
        self.assertEqual(self.column("duration"), ["00:01:15"])
        self.app.session_state["snapshot"] = (
            datetime.now(timezone.utc) - timedelta(minutes=5), *self.app.session_state["snapshot"][1:],
        )
        self.app.run()
        self.assert_clean()
        self.assertEqual(self.column("duration"), ["00:01:15"])
        self.selectbox("Actualización automática").select("Cada 10 segundos").run()
        self.assert_clean()
        self.assertRegex(self.column("duration")[0], r"00:06:1\d")

    def test_caption_shows_how_many_jobs_match_in_sap(self):
        def fetch(*args, on_progress, **kwargs):
            on_progress(1, 14_682)
            return [make_job()]

        self.query.side_effect = fetch
        self.submit()
        self.assertTrue(any(
            "Jobs cargados: 1 de 14682, los más recientes." in caption.value for caption in self.app.caption
        ))

    def test_changing_the_query_discards_previous_results(self):
        self.query.return_value = [make_job()]
        self.submit()
        self.table.assert_called()
        self.table.reset_mock()
        self.app.multiselect[0].select("A").run()
        self.assert_clean()
        self.table.assert_not_called()

    def test_uninterpretable_sap_data_is_warned_with_an_example(self):
        def fetch(*args, problems, **kwargs):
            problems.extend(["job ZRARO (7): ElapsedSecs = -30", "job ZOTRO (8): StartTime = '24:00:00'"])
            return [make_job()]

        self.query.side_effect = fetch
        self.submit()
        self.table.assert_called()
        self.assertEqual(len(self.app.warning), 1)
        self.assertIn("2 datos que no se pudieron interpretar", self.app.warning[0].value)
        self.assertIn("job ZRARO (7): ElapsedSecs = -30", self.app.warning[0].value)
        self.assertFalse(bool(self.app.error))

    def open_link(self, **parameters):
        """Abre el monitor como desde el enlace de un correo de aviso."""
        self.app = AppTest.from_file(str(PROJECT / "app.py"), default_timeout=20)
        self.app.secrets["systems"] = {
            "dev": {"name": "Prueba", "environment": "DEV", "url": "http://10.20.10.144:8000",
                    "username": "ficticio", "password": "ficticio"},
            "prd": {"name": "Prueba", "environment": "PRD", "url": "http://10.20.10.145:8000",
                    "username": "ficticio", "password": "ficticio"},
        }
        for name, value in parameters.items():
            self.app.query_params[name] = value
        self.app.run()
        self.assert_clean()

    def test_mail_link_opens_the_monitor_filtered_by_the_job(self):
        self.query.return_value = [make_job()]
        self.open_link(sistema="prd", job="ztest_job_activo")
        self.query.assert_called_once()
        connection, tenant = self.query.call_args.args
        self.assertEqual((connection.url, tenant), ("http://10.20.10.145:8000", "Prueba · PRD"))
        kwargs = self.query.call_args.kwargs
        self.assertEqual((kwargs["job_name"], kwargs["statuses"]), ("ZTEST_JOB_ACTIVO", ()))
        self.assertEqual((kwargs["date_from"], kwargs["date_to"]), (None, None))
        self.assertEqual(self.selectbox("Cliente y ambiente").value, "prd")
        self.assertEqual(self.selectbox("Período (fecha de inicio)").value, ALL_DATES)
        self.assertEqual(self.app.text_input[0].value, "ztest_job_activo")
        self.table.assert_called()
        # El enlace se aplica una sola vez: después los filtros son del usuario.
        self.selectbox("Cliente y ambiente").select("dev").run()
        self.assert_clean()
        self.assertEqual(self.selectbox("Cliente y ambiente").value, "dev")
        self.assertEqual(self.query.call_count, 1)

    def test_mail_link_to_an_unknown_system_only_warns(self):
        self.open_link(sistema="borrado", job="ZTEST")
        self.query.assert_not_called()
        self.assertEqual(len(self.app.warning), 1)
        self.assertIn("ya no está disponible", self.app.warning[0].value)
        self.assertEqual(self.selectbox("Cliente y ambiente").value, "dev")
        self.app.run()
        self.assertFalse(bool(self.app.warning))

    def test_incomplete_or_absent_link_changes_nothing(self):
        for parameters in ({}, {"sistema": "prd"}, {"job": "ZTEST"}, {"sistema": "prd", "job": "  "}):
            with self.subTest(parameters=parameters):
                self.open_link(**parameters)
                self.query.assert_not_called()
                self.assertEqual(self.selectbox("Cliente y ambiente").value, "dev")
                self.assertEqual(self.selectbox("Período (fecha de inicio)").value, "Hoy")

    def test_query_errors_are_shown(self):
        self.query.side_effect = ValueError("el servicio de jobs de SAP respondió HTTP 401.")
        self.submit()
        self.assertEqual(len(self.app.error), 1)
        self.assertIn("HTTP 401", self.app.error[0].value)


if __name__ == "__main__":
    unittest.main()
