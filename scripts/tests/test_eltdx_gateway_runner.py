import importlib.util
import io
import sys
import tempfile
import tracemalloc
import unittest
import warnings
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


RUNNER_PATH = Path(__file__).resolve().parents[1] / "eltdx_gateway_runner.py"
SPEC = importlib.util.spec_from_file_location("eltdx_gateway_runner", RUNNER_PATH)
assert SPEC is not None and SPEC.loader is not None
RUNNER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(RUNNER)


class RotatingLogFileTests(unittest.TestCase):
    def test_rotates_large_stream_with_a_fixed_disk_limit(self):
        with tempfile.TemporaryDirectory() as temporary:
            active_path = Path(temporary) / "gateway-3022.err.log"
            writer = RUNNER.RotatingLogFile(
                active_path,
                max_bytes=1024,
                backup_count=2,
            )
            payload = b"a" * 1800 + b"b" * 1600 + b"c" * 1400

            writer.write(payload)
            writer.close()

            current_logs = [
                active_path.with_name(f"{active_path.name}.{index}")
                for index in (2, 1)
            ] + [active_path]
            self.assertTrue(all(path.stat().st_size <= 1024 for path in current_logs))
            retained = b"".join(path.read_bytes() for path in current_logs if path.exists())
            self.assertTrue(payload.endswith(retained))
            self.assertGreaterEqual(len(retained), 2 * 1024)

    def test_oversized_existing_logs_keep_their_latest_tail(self):
        with tempfile.TemporaryDirectory() as temporary:
            active_path = Path(temporary) / "gateway-3022.err.log"
            active_path.write_bytes(b"x" * 256 + b"newest active tail")
            active_path.with_name(f"{active_path.name}.1").write_bytes(
                b"y" * 256 + b"newest rotated tail"
            )

            writer = RUNNER.RotatingLogFile(
                active_path,
                max_bytes=128,
                backup_count=2,
            )
            writer.close()

            backup = active_path.with_name(f"{active_path.name}.1")
            self.assertLessEqual(active_path.stat().st_size, 128)
            self.assertLessEqual(backup.stat().st_size, 128)
            self.assertEqual(
                active_path.read_bytes(),
                (b"x" * 256 + b"newest active tail")[-128:],
            )
            self.assertTrue(backup.read_bytes().endswith(b"newest rotated tail"))


class WarningThrottleTests(unittest.TestCase):
    def setUp(self):
        RUNNER._warning_state.update(
            last_report=0.0,
            suppressed=0,
            sampled=0,
            filename="",
            lineno=0,
        )

    def _matching_warning(self):
        return UserWarning(
            "Pydantic serializer warnings:\n"
            "  PydanticSerializationUnexpectedValue(Expected `uuid` - "
            "serialized value may not be as expected)"
        )

    def test_keeps_one_uuid_warning_sample_and_summarizes_repeats(self):
        output = io.StringIO()
        warning = self._matching_warning()
        module_path = "D:/venv/Lib/site-packages/pydantic/type_adapter.py"
        with patch.object(RUNNER.time, "monotonic", side_effect=[10.0, 11.0, 311.0]):
            for _ in range(3):
                RUNNER._bounded_showwarning(
                    warning,
                    UserWarning,
                    module_path,
                    677,
                    file=output,
                )

        text = output.getvalue()
        self.assertEqual(text.count("Pydantic serializer warnings:"), 1)
        self.assertIn("suppressed 2 repeated", text)

    def test_other_warnings_are_forwarded(self):
        output = io.StringIO()
        RUNNER._bounded_showwarning(
            RuntimeWarning("connection reset"),
            RuntimeWarning,
            "D:/venv/Lib/site-packages/pydantic/type_adapter.py",
            10,
            file=output,
        )
        self.assertIn("connection reset", output.getvalue())

    def test_uuid_warnings_from_other_modules_are_forwarded(self):
        output = io.StringIO()
        RUNNER._bounded_showwarning(
            self._matching_warning(),
            UserWarning,
            "D:/application/request.py",
            10,
            file=output,
        )
        self.assertIn("Pydantic serializer warnings:", output.getvalue())

    def test_different_large_messages_do_not_fill_warning_registry(self):
        messages = [
            "Pydantic serializer warnings:\n"
            "PydanticSerializationUnexpectedValue(Expected `uuid` - "
            "serialized value may not be as expected)\n"
            + str(index)
            + "x" * (2 * 1024 * 1024)
            for index in range(3)
        ]
        module_name = "pydantic.type_adapter"
        filename = "D:/venv/Lib/site-packages/pydantic/type_adapter.py"
        registry: dict[object, object] = {}
        captured_messages = 0

        def capture_warning(*args, **kwargs):
            nonlocal captured_messages
            captured_messages += 1

        with warnings.catch_warnings():
            RUNNER.install_warning_throttle()
            with patch.object(RUNNER, "_original_showwarning", capture_warning):
                tracemalloc.start()
                baseline, _ = tracemalloc.get_traced_memory()
                for message in messages:
                    warnings.warn_explicit(
                        message,
                        UserWarning,
                        filename,
                        lineno=677,
                        module=module_name,
                        registry=registry,
                    )
                _, peak = tracemalloc.get_traced_memory()
                tracemalloc.stop()

        self.assertEqual(captured_messages, 1)
        self.assertFalse(
            any(
                isinstance(key, tuple)
                and key
                and len(str(key[0])) > 128
                for key in registry
            )
        )
        self.assertLess(peak - baseline, 1024 * 1024)


class GatewayResponseTests(unittest.TestCase):
    def setUp(self):
        try:
            from eltdx import __version__
            from eltdx.http_server import create_app
            from fastapi._compat.v2 import ModelField
            from fastapi.testclient import TestClient
        except (ImportError, RuntimeError) as error:
            self.skipTest(f"optional gateway test packages unavailable: {error}")
        self.create_app = create_app
        self.installed_version = __version__
        self.model_field = ModelField
        self.test_client = TestClient
        self.client = SimpleNamespace(
            ping=lambda: {"name": "通信ETF", "bars": [{"close": 0.43, "volume": 251}]},
            bars=SimpleNamespace(get=lambda: [{"name": "样例", "amount": float("nan")}]),
        )

    def test_rpc_bypasses_pydantic_response_serialization_and_preserves_contract(self):
        cases = (
            {"id": "normal", "method": "ping", "params": {}},
            {"id": 2, "method": "no_such_method"},
            {"id": "nonfinite", "method": "bars.get"},
            {"id": None, "method": "ping", "params": []},
            {"id": 3, "params": {}},
            ["invalid RPC body"],
        )
        original = self.create_app(client=self.client)
        serializers = []
        serialize_json = self.model_field.serialize_json

        def track_serializer(field, value, **kwargs):
            serializers.append(value)
            return serialize_json(field, value, **kwargs)

        def fetch(app):
            with self.test_client(app) as response_client:
                responses = [response_client.post("/rpc", json=case) for case in cases]
                responses.append(response_client.post(
                    "/rpc", content="{", headers={"Content-Type": "application/json"}
                ))
                return [(item.status_code, item.json()) for item in responses]

        with patch.object(self.model_field, "serialize_json", track_serializer):
            expected = fetch(original)
            self.assertTrue(serializers, "upstream RPC still has a Pydantic response field")
            serializers.clear()
            repaired = RUNNER.use_standard_rpc_response(self.create_app(client=self.client))
            actual = fetch(repaired)
            self.assertEqual(serializers, [])

        self.assertEqual(actual, expected)
        self.assertEqual(actual[0][1]["result"]["name"], "通信ETF")
        self.assertEqual(actual[1][0], 404)
        self.assertEqual(actual[2][1]["result"], [{"name": "样例", "amount": None}])
        self.assertEqual(actual[4][0], 400)
        self.assertEqual(actual[-1][0], 422)
        self.assertEqual(original.openapi(), repaired.openapi())

        with self.test_client(repaired) as response_client:
            self.assertIn(self.installed_version, RUNNER._SUPPORTED_GATEWAY_VERSIONS)
            self.assertEqual(response_client.get("/health").json()["version"], self.installed_version)
            self.assertIn("bars.get", response_client.get("/methods").json()["methods"])
            original_reply = response_client.post("/rpc", json=cases[0]).json()
            with response_client.websocket_connect("/ws") as socket:
                socket.send_json(cases[0])
                self.assertEqual(socket.receive_json(), original_reply)

    def test_worker_uses_supported_upstream_factory_and_keeps_loopback(self):
        import uvicorn

        from eltdx import http_server

        with (
            patch.object(uvicorn, "run") as run_server,
            patch.object(RUNNER, "install_warning_throttle") as install_throttle,
        ):
            self.assertEqual(RUNNER.run_gateway_module([
                "--host", "127.0.0.1", "--port", "39872", "--log-level", "warning"
            ]), 0)
        install_throttle.assert_called_once()
        self.assertIs(http_server.create_app, self.create_app)
        run_server.assert_called_once()
        self.assertEqual(run_server.call_args.kwargs, {
            "host": "127.0.0.1", "port": 39872, "log_level": "warning"
        })
        app = run_server.call_args.args[0]
        rpc = next(route for route in app.router.routes if route.path == "/rpc")
        self.assertTrue(hasattr(rpc.endpoint, "__wrapped__"))

    def test_worker_rejects_unknown_versions_before_server_initialization(self):
        import eltdx
        from eltdx import http_server

        with (
            patch.object(eltdx, "__version__", "3.3.9"),
            patch.object(http_server, "main") as start_server,
            self.assertRaisesRegex(RuntimeError, r"expects 3\.2\.2 or 3\.3\.8"),
        ):
            RUNNER.run_gateway_module([])
        start_server.assert_not_called()


class GatewayRecoveryTests(unittest.TestCase):
    def test_failed_child_is_retried_and_a_clean_exit_stops_supervision(self):
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.object(RUNNER, "_run_gateway_child", side_effect=[0xC0000005, 0]),
            patch.object(RUNNER.time, "sleep") as delay,
        ):
            log_dir = Path(temporary)
            options = RUNNER.parse_arguments(["--log-dir", str(log_dir)])
            self.assertEqual(RUNNER.run_log_relay(options), 0)
            delay.assert_called_once_with(2.0)
            output = (log_dir / "gateway-3022.err.log").read_text()
            self.assertIn("0xc0000005", output)
            self.assertIn("restart 1/3", output)

    def test_repeated_failures_stop_after_three_backed_off_restarts(self):
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.object(RUNNER, "_run_gateway_child", return_value=2) as child,
            patch.object(RUNNER.time, "sleep") as delay,
        ):
            log_dir = Path(temporary)
            options = RUNNER.parse_arguments(["--log-dir", str(log_dir)])
            self.assertEqual(RUNNER.run_log_relay(options), 2)
            self.assertEqual(child.call_count, 4)
            self.assertEqual([call.args[0] for call in delay.call_args_list], [2.0, 6.0, 15.0])
            self.assertIn("restart limit reached", (log_dir / "gateway-3022.err.log").read_text())

    def test_operator_stop_does_not_restart(self):
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.object(RUNNER, "_run_gateway_child", return_value=0xC000013A) as child,
            patch.object(RUNNER.time, "sleep") as delay,
        ):
            options = RUNNER.parse_arguments(["--log-dir", temporary])
            self.assertEqual(RUNNER.run_log_relay(options), 0xC000013A)
            child.assert_called_once()
            delay.assert_not_called()

    def test_log_relay_drains_real_dummy_child_and_keeps_both_streams(self):
        with tempfile.TemporaryDirectory() as temporary:
            log_dir = Path(temporary)
            command = [sys.executable, "-B", "-c",
                       "import sys, time; print('sample output'); "
                       "print('sample error', file=sys.stderr); time.sleep(0.3); sys.exit(8)"]
            result = RUNNER._run_gateway_child(command, log_dir, 3022)
            self.assertEqual(result, 8)
            self.assertIn("sample output", (log_dir / "gateway-3022.out.log").read_text())
            self.assertIn("sample error", (log_dir / "gateway-3022.err.log").read_text())


if __name__ == "__main__":
    unittest.main()
