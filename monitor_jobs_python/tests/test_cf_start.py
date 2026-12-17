import os
import unittest
from unittest.mock import patch

import cf_start


class CfStartTests(unittest.TestCase):
    def test_starts_streamlit_only_inside_the_container(self):
        env = {
            "PORT": "8080",
            "STREAMLIT_PORT": "8501",
            "APPROUTER_URL": "https://monitor.example/",
        }
        with patch.dict(os.environ, env), patch("os.execv") as execv:
            cf_start.main()
        command = execv.call_args.args[1]
        self.assertEqual(command[2:5], ["streamlit", "run", "app.py"])
        self.assertEqual(command[command.index("--server.port") + 1], "8501")
        self.assertEqual(command[command.index("--server.address") + 1], "127.0.0.1")
        self.assertEqual(command[command.index("--server.corsAllowedOrigins") + 1], "https://monitor.example")


if __name__ == "__main__":
    unittest.main()
