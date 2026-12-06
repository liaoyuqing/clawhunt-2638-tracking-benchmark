"""Run the ingest service as a separate process and talk to it over HTTP.

The service runs in a child process so the load generator and the service do
not share one interpreter: with both on the same GIL, 50 concurrent requests
mostly measure lock concurrency instead of the service.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time

import httpx

from . import config


class BenchServer:
    """One uvicorn worker in a child process on an ephemeral loopback port."""

    def __init__(self) -> None:
        self._proc: subprocess.Popen | None = None
        self._pump: threading.Thread | None = None
        self._lines: list[str] = []
        self.port = 0

    def start(self, timeout: float = 60.0) -> None:
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        env["BENCH_BIND_HOST"] = config.LOOPBACK_HOST
        self._proc = subprocess.Popen(
            [sys.executable, "-X", "utf8", "-m", "bench.serve"],
            cwd=str(config.REPO_ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        self._pump = threading.Thread(target=self._read_output, name="bench-serve-log", daemon=True)
        self._pump.start()
        deadline = time.time() + timeout
        while self.port == 0:
            if self._proc.poll() is not None:
                raise RuntimeError("ingest service exited: " + " | ".join(self._lines[-6:]))
            if time.time() > deadline:
                self.stop()
                raise RuntimeError("ingest service did not report a port: " + " | ".join(self._lines[-6:]))
            time.sleep(0.02)

    def _read_output(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        for line in self._proc.stdout:
            text = line.rstrip()
            self._lines.append(text)
            if text.startswith("PORT ") and self.port == 0:
                try:
                    self.port = int(text.split()[1])
                except (IndexError, ValueError):
                    self.port = 0

    @property
    def base_url(self) -> str:
        return "http://" + config.LOOPBACK_HOST + ":" + str(self.port)

    @property
    def output_lines(self) -> list[str]:
        return list(self._lines)

    def stats(self, timeout: float = 60.0) -> dict:
        response = httpx.get(self.base_url + "/v1/stats", timeout=timeout)
        response.raise_for_status()
        return response.json()

    async def drain(self, timeout: float = 1800.0) -> dict:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.post(self.base_url + "/v1/drain")
            response.raise_for_status()
            return response.json()

    def stop(self, timeout: float = 30.0) -> None:
        if self._proc is None:
            return
        if self._proc.poll() is None:
            self._proc.terminate()
        try:
            self._proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self._proc.kill()
            self._proc.wait(timeout=timeout)
        self._proc = None
