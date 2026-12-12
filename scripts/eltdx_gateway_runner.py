"""Run the optional ELTDX gateway with bounded logs and crash recovery."""

from __future__ import annotations

import argparse
import atexit
import ctypes
import math
import os
import subprocess
import sys
import threading
import time
import warnings
from functools import wraps
from pathlib import Path
from queue import Empty, SimpleQueue
from typing import BinaryIO

_MAX_LOG_BYTES = 8 * 1024 * 1024
_ROTATED_LOG_COUNT = 2
_STREAM_CHUNK_BYTES = 64 * 1024
_WARNING_REPORT_INTERVAL_SECONDS = 300
_WARNING_SAMPLE_MAX_CHARS = 4096
_WARNING_SIGNATURE_SCAN_CHARS = 8192
_SUPPORTED_GATEWAY_VERSIONS = ("3.2.2", "3.3.8")
_RESTART_DELAYS_SECONDS = (2.0, 6.0, 15.0)
_RESTART_RESET_SECONDS = 15 * 60
_ORDERLY_EXIT_CODES = frozenset({0, 130, 143, -2, -15, -1073741510, 0xC000013A})


class RotatingLogFile:
    """Keep the newest bytes in one active log and two bounded backups."""

    def __init__(
        self,
        path: Path,
        *,
        max_bytes: int = _MAX_LOG_BYTES,
        backup_count: int = _ROTATED_LOG_COUNT,
    ) -> None:
        if max_bytes <= 0 or backup_count < 0:
            raise ValueError("log size and backup count must be non-negative")

        self.directory = path.parent.resolve()
        self.path = self.directory / path.name
        self.max_bytes = max_bytes
        self.backup_count = backup_count
        self._size = 0
        self._file: BinaryIO | None = None
        self.directory.mkdir(parents=True, exist_ok=True)
        self._bound_existing_logs()
        self._open_active()

    def _backup_path(self, index: int) -> Path:
        return self.path.with_name(f"{self.path.name}.{index}")

    def _check_path(self, path: Path) -> Path:
        if path.is_symlink():
            raise OSError(f"gateway log path cannot be a symlink: {path}")
        resolved = path.resolve()
        if resolved.parent != self.directory:
            raise ValueError("rotated log path must stay within the log directory")
        return resolved

    def _tail_existing_file(self, path: Path) -> None:
        path = self._check_path(path)
        if not path.exists():
            return
        if not path.is_file():
            raise OSError(f"log target is not a regular file: {path}")
        size = path.stat().st_size
        if size <= self.max_bytes:
            return

        with path.open("r+b", buffering=0) as current:
            current.seek(-self.max_bytes, os.SEEK_END)
            tail = bytearray(self.max_bytes)
            tail_size = 0
            while tail_size < self.max_bytes:
                chunk = current.read(min(_STREAM_CHUNK_BYTES, self.max_bytes - tail_size))
                if not chunk:
                    break
                tail[tail_size : tail_size + len(chunk)] = chunk
                tail_size += len(chunk)
            current.seek(0)
            view = memoryview(tail)[:tail_size]
            while view:
                written = current.write(view)
                if written is None or written <= 0:
                    raise OSError(f"failed trimming oversized gateway log: {path}")
                view = view[written:]
            current.truncate(tail_size)

    def _bound_existing_logs(self) -> None:
        for index in range(self.backup_count, 0, -1):
            self._tail_existing_file(self._backup_path(index))
        self._tail_existing_file(self.path)

    def _open_active(self) -> None:
        self._check_path(self.path)
        self._file = self.path.open("ab", buffering=0)
        self._size = self.path.stat().st_size

    def _rotate(self) -> None:
        if self._file is not None:
            self._file.close()
            self._file = None

        oldest = self._backup_path(self.backup_count)
        self._check_path(oldest)
        oldest.unlink(missing_ok=True)
        for index in range(self.backup_count - 1, 0, -1):
            source = self._backup_path(index)
            destination = self._backup_path(index + 1)
            self._check_path(source)
            self._check_path(destination)
            if source.exists():
                source.replace(destination)

        if self.backup_count:
            self._check_path(self._backup_path(1))
            if self.path.exists():
                self.path.replace(self._backup_path(1))
        else:
            self.path.write_bytes(b"")

        self._size = 0
        self._open_active()

    def write(self, data: bytes) -> None:
        view = memoryview(data)
        while view:
            if self._size >= self.max_bytes:
                self._rotate()

            available = self.max_bytes - self._size
            chunk = view[:available]
            assert self._file is not None
            written = self._file.write(chunk)
            if written is None or written <= 0:
                raise OSError(f"failed writing gateway log: {self.path}")
            self._size += written
            view = view[written:]

    def close(self) -> None:
        if self._file is not None:
            self._file.close()
            self._file = None


_original_showwarning = warnings.showwarning
_warning_lock = threading.Lock()
_warning_state: dict[str, float | int | str] = {
    "last_report": 0.0,
    "suppressed": 0,
    "sampled": 0,
    "filename": "",
    "lineno": 0,
}


def _is_repetitive_uuid_warning(
    message: Warning | str,
    category: type[Warning],
    filename: str,
) -> bool:
    if category is not UserWarning:
        return False
    module_path = filename.replace("\\", "/").casefold()
    if not (
        module_path.endswith("/pydantic/type_adapter.py")
        or "/fastapi/" in module_path
    ):
        return False

    content = str(message)[:_WARNING_SIGNATURE_SCAN_CHARS].casefold()
    return (
        "pydantic serializer warnings:" in content
        and "pydanticserializationunexpectedvalue" in content
        and "expected `uuid`" in content
    )


def _write_warning_summary(stream: object, suppressed: int) -> None:
    if suppressed <= 0:
        return
    filename = _warning_state["filename"]
    lineno = _warning_state["lineno"]
    message = (
        f"{filename}:{lineno}: UserWarning: suppressed {suppressed} repeated "
        "Pydantic UUID serialization warnings; one full sample was retained.\n"
    )
    stream.write(message)  # type: ignore[attr-defined]
    stream.flush()  # type: ignore[attr-defined]


def _flush_warning_summary() -> None:
    with _warning_lock:
        suppressed = int(_warning_state["suppressed"])
        stream = sys.stderr
        _write_warning_summary(stream, suppressed)
        _warning_state["suppressed"] = 0


def _bounded_showwarning(
    message: Warning | str,
    category: type[Warning],
    filename: str,
    lineno: int,
    file: object | None = None,
    line: str | None = None,
) -> None:
    if not _is_repetitive_uuid_warning(message, category, filename):
        _original_showwarning(
            message,
            category,
            filename,
            lineno,
            file=file,
            line=line,
        )
        return

    stream = file if file is not None else sys.stderr
    now = time.monotonic()
    with _warning_lock:
        _warning_state["filename"] = filename
        _warning_state["lineno"] = lineno
        if int(_warning_state["sampled"]) == 0:
            sample = str(message)
            if len(sample) > _WARNING_SAMPLE_MAX_CHARS:
                sample = sample[:_WARNING_SAMPLE_MAX_CHARS] + "\n[warning sample truncated]"
            _original_showwarning(
                UserWarning(sample),
                category,
                filename,
                lineno,
                file=stream,
                line=line,
            )
            _warning_state["sampled"] = 1
            _warning_state["last_report"] = now
            return

        _warning_state["suppressed"] = int(_warning_state["suppressed"]) + 1
        last_report = float(_warning_state["last_report"])
        if now - last_report >= _WARNING_REPORT_INTERVAL_SECONDS:
            _write_warning_summary(stream, int(_warning_state["suppressed"]))
            _warning_state["suppressed"] = 0
            _warning_state["last_report"] = now


def install_warning_throttle() -> None:
    """Sample only the confirmed UUID serializer warning and count repeats."""
    warnings.filterwarnings(
        "always",
        message=r"^Pydantic serializer warnings:",
        category=UserWarning,
        module=r"^(?:pydantic\.type_adapter|fastapi\..*)$",
    )
    warnings.showwarning = _bounded_showwarning
    atexit.register(_flush_warning_summary)


def _null_nonfinite_numbers(value):
    """Keep the upstream response's JSON null representation of non-finite numbers."""
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {key: _null_nonfinite_numbers(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_null_nonfinite_numbers(item) for item in value]
    return value


def use_standard_rpc_response(app):
    from fastapi.responses import JSONResponse, Response
    from fastapi.routing import APIRoute

    routes = app.router.routes
    matches = [
        (index, route)
        for index, route in enumerate(routes)
        if isinstance(route, APIRoute) and route.path == "/rpc" and route.methods == {"POST"}
    ]
    if len(matches) != 1:
        raise RuntimeError("unexpected ELTDX RPC route layout")
    index, upstream_route = matches[0]
    upstream_rpc = upstream_route.endpoint

    @wraps(upstream_rpc)
    async def rpc_response(*args, **kwargs):
        result = await upstream_rpc(*args, **kwargs)
        if isinstance(result, Response):
            return result
        # ELTDX call_json already returns primitive JSON values. Returning a
        # response directly skips the FastAPI/Pydantic Any field that serialized
        # these values again through the native code implicated in the crashes.
        try:
            return JSONResponse(content=result)
        except ValueError:
            return JSONResponse(content=_null_nonfinite_numbers(result))

    app.router.add_api_route(
        "/rpc", rpc_response, methods=["POST"], name=upstream_route.name,
        response_model=upstream_route.response_model,
    )
    routes[index] = routes.pop()
    return app


def run_gateway_module(arguments: list[str]) -> int:
    from eltdx import __version__, http_server

    if __version__ not in _SUPPORTED_GATEWAY_VERSIONS:
        supported = " or ".join(_SUPPORTED_GATEWAY_VERSIONS)
        raise RuntimeError(f"ELTDX launcher expects {supported}, found {__version__}")
    install_warning_throttle()
    upstream_create_app = http_server.create_app

    def create_local_app(**kwargs):
        return use_standard_rpc_response(upstream_create_app(**kwargs))

    # Scoped to this subprocess so the installed package and panel imports stay unchanged.
    http_server.create_app = create_local_app
    try:
        return http_server.main(arguments)
    finally:
        http_server.create_app = upstream_create_app


class _JobBasicLimitInformation(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_longlong),
        ("PerJobUserTimeLimit", ctypes.c_longlong),
        ("LimitFlags", ctypes.c_ulong),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_ulong),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_ulong),
        ("SchedulingClass", ctypes.c_ulong),
    ]


class _JobIoCounters(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_ulonglong),
        ("WriteOperationCount", ctypes.c_ulonglong),
        ("OtherOperationCount", ctypes.c_ulonglong),
        ("ReadTransferCount", ctypes.c_ulonglong),
        ("WriteTransferCount", ctypes.c_ulonglong),
        ("OtherTransferCount", ctypes.c_ulonglong),
    ]


class _JobExtendedLimitInformation(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JobBasicLimitInformation),
        ("IoInfo", _JobIoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class WindowsKillOnCloseJob:
    """Tie the gateway child lifetime to this log-relay process."""

    _KILL_ON_JOB_CLOSE = 0x00002000
    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
    _PROCESS_SET_QUOTA = 0x0100
    _PROCESS_TERMINATE = 0x0001

    def __init__(self, process_id: int) -> None:
        if os.name != "nt":
            self._handle = None
            return

        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        kernel32.SetInformationJobObject.restype = wintypes.BOOL
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        self._kernel32 = kernel32
        self._handle = kernel32.CreateJobObjectW(None, None)
        if not self._handle:
            raise ctypes.WinError(ctypes.get_last_error())

        information = _JobExtendedLimitInformation()
        information.BasicLimitInformation.LimitFlags = self._KILL_ON_JOB_CLOSE
        if not kernel32.SetInformationJobObject(
            self._handle,
            self._JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(information),
            ctypes.sizeof(information),
        ):
            self.close()
            raise ctypes.WinError(ctypes.get_last_error())

        process_handle = kernel32.OpenProcess(
            self._PROCESS_SET_QUOTA | self._PROCESS_TERMINATE,
            False,
            process_id,
        )
        if not process_handle:
            self.close()
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if not kernel32.AssignProcessToJobObject(self._handle, process_handle):
                raise ctypes.WinError(ctypes.get_last_error())
        except BaseException:
            self.close()
            raise
        finally:
            kernel32.CloseHandle(process_handle)

    def close(self) -> None:
        if self._handle:
            self._kernel32.CloseHandle(self._handle)
            self._handle = None


def _forward_stream(
    source: BinaryIO,
    destination: RotatingLogFile,
    failures: SimpleQueue[BaseException],
    failed: threading.Event,
) -> None:
    try:
        while chunk := source.read(_STREAM_CHUNK_BYTES):
            destination.write(chunk)
    except BaseException as exc:
        failures.put(exc)
        failed.set()
    finally:
        source.close()
        destination.close()


def _run_gateway_child(command: list[str], runtime: Path, port: int) -> int:
    stdout_log = RotatingLogFile(runtime / f"gateway-{port}.out.log")
    stderr_log = RotatingLogFile(runtime / f"gateway-{port}.err.log")
    creation_flags = (
        subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    )
    process: subprocess.Popen[bytes] | None = None
    job: WindowsKillOnCloseJob | None = None
    failures: SimpleQueue[BaseException] = SimpleQueue()
    failed = threading.Event()
    threads: list[threading.Thread] = []

    try:
        process = subprocess.Popen(
            command,
            cwd=Path(__file__).resolve().parent.parent,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=creation_flags,
            bufsize=0,
        )
        try:
            job = WindowsKillOnCloseJob(process.pid)
        except BaseException:
            process.terminate()
            process.wait(timeout=5)
            raise

        assert process.stdout is not None and process.stderr is not None
        threads = [
            threading.Thread(
                target=_forward_stream,
                args=(process.stdout, stdout_log, failures, failed),
                name="eltdx-stdout-log",
                daemon=True,
            ),
            threading.Thread(
                target=_forward_stream,
                args=(process.stderr, stderr_log, failures, failed),
                name="eltdx-stderr-log",
                daemon=True,
            ),
        ]
        for thread in threads:
            thread.start()

        while process.poll() is None:
            if failed.wait(0.1):
                process.terminate()
                break

        return_code = process.wait()
        if job is not None:
            job.close()
        for thread in threads:
            thread.join(timeout=5)
        if any(thread.is_alive() for thread in threads):
            raise RuntimeError("gateway log relay did not drain its output pipes")
        try:
            relay_failure = failures.get_nowait()
        except Empty:
            relay_failure = None
        if relay_failure is not None:
            raise RuntimeError("gateway log relay failed") from relay_failure
        return return_code
    except KeyboardInterrupt:
        if process is not None and process.poll() is None:
            process.terminate()
            process.wait(timeout=5)
        return 130
    finally:
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        if job is not None:
            job.close()
        for thread in threads:
            if thread.is_alive():
                thread.join(timeout=1)
        if process is not None:
            if process.stdout is not None:
                process.stdout.close()
            if process.stderr is not None:
                process.stderr.close()
        stdout_log.close()
        stderr_log.close()


def run_log_relay(arguments: argparse.Namespace) -> int:
    runtime = arguments.log_dir.resolve()
    command = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--_run-server",
        "--host",
        "127.0.0.1",
        "--port",
        str(arguments.port),
        "--timeout",
        str(arguments.timeout),
        "--log-level",
        arguments.log_level,
    ]
    if arguments.pool_size is not None:
        command.extend(("--pool-size", str(arguments.pool_size)))
    if arguments.server_count is not None:
        command.extend(("--server-count", str(arguments.server_count)))
    if arguments.connections_per_server is not None:
        command.extend(("--connections-per-server", str(arguments.connections_per_server)))

    retries = 0
    try:
        while True:
            started = time.monotonic()
            exit_code = _run_gateway_child(command, runtime, arguments.port)
            if exit_code in _ORDERLY_EXIT_CODES:
                return exit_code
            if time.monotonic() - started >= _RESTART_RESET_SECONDS:
                retries = 0

            limit = len(_RESTART_DELAYS_SECONDS)
            delay = _RESTART_DELAYS_SECONDS[retries] if retries < limit else None
            action = ("restart limit reached" if delay is None else
                      f"restart {retries + 1}/{limit} in {delay:g}s")
            status = f"0x{exit_code & 0xFFFFFFFF:08x}" if os.name == "nt" else str(exit_code)
            log = RotatingLogFile(runtime / f"gateway-{arguments.port}.err.log")
            try:
                log.write(f"ELTDX server exited ({status}); {action}\n".encode())
            finally:
                log.close()
            if delay is None:
                return exit_code
            retries += 1
            time.sleep(delay)
    except KeyboardInterrupt:
        return 130


def parse_arguments(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run ELTDX with bounded logs")
    parser.add_argument("--log-dir", type=Path, required=True)
    parser.add_argument("--port", type=int, default=3022)
    parser.add_argument("--timeout", type=float, default=8)
    parser.add_argument("--pool-size", type=int, default=2)
    parser.add_argument("--server-count", type=int, default=2)
    parser.add_argument("--connections-per-server", type=int, default=1)
    parser.add_argument("--log-level", default="warning")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments and arguments[0] == "--_run-server":
        return run_gateway_module(arguments[1:])
    return run_log_relay(parse_arguments(arguments))


def report_runner_error(error: BaseException) -> None:
    parts = []
    current: BaseException | None = error
    while current is not None and len(parts) < 3:
        message = " ".join(str(current).split())
        parts.append(f"{type(current).__name__}: {message}")
        current = current.__cause__ or current.__context__
    line = "ELTDX log runner failed: " + " <- ".join(parts)
    if len(line) > 2048:
        line = line[:2048] + " [truncated]"
    sys.stderr.write(line + "\n")
    sys.stderr.flush()


if __name__ == "__main__":
    command_line = list(sys.argv[1:])
    if command_line and command_line[0] == "--_run-server":
        raise SystemExit(main(command_line))
    try:
        exit_code = main(command_line)
    except Exception as exc:
        report_runner_error(exc)
        exit_code = 1
    raise SystemExit(exit_code)
