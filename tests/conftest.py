"""Shared fixtures. The mock server runs as a real HTTP subprocess so Playwright
can actually load it over the network, exactly like production."""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from urllib.request import urlopen

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_healthy(url: str, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urlopen(url, timeout=0.5) as r:
                if r.status == 200:
                    return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError(f"mock server did not become healthy at {url}")


@pytest.fixture(scope="session")
def mock_server() -> Iterator[str]:
    """Spawn the mock workspace as a real uvicorn subprocess. Yields base URL."""
    port = _free_port()
    cmd = [
        sys.executable,
        "-m",
        "uvicorn",
        "apps.mocks.main:app",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--log-level",
        "warning",
    ]
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT)
    proc = subprocess.Popen(cmd, cwd=str(ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    base = f"http://127.0.0.1:{port}"
    try:
        _wait_healthy(base + "/health")
        yield base
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


@pytest.fixture
def reset_mock(mock_server: str) -> str:
    """Reset state before each test that uses it."""
    from urllib.request import Request, urlopen

    req = Request(mock_server + "/__reset", method="POST")
    with urlopen(req, timeout=2):
        pass
    return mock_server
