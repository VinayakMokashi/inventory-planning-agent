"""Shared test setup: importable project modules, and the three agents running on spare ports."""

import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# Ports that a normal run (8001-8003, 7860) doesn't use, so tests can run beside the demo.
TEST_URLS = {
    "demand": "http://127.0.0.1:18001",
    "pricing": "http://127.0.0.1:18002",
    "inventory": "http://127.0.0.1:18003",
}
SCRIPTS = {name: f"agents/{name}_agent/agent.py" for name in TEST_URLS}


class Agents:
    """Three agent processes, started for a test module and stopped after it."""

    def __init__(self) -> None:
        self.env = {**os.environ, "DEMAND_AGENT_URL": TEST_URLS["demand"],
                    "PRICING_AGENT_URL": TEST_URLS["pricing"], "INVENTORY_AGENT_URL": TEST_URLS["inventory"]}
        self.procs: dict[str, subprocess.Popen] = {}
        self.urls = TEST_URLS

    def start_all(self) -> None:
        for name, script in SCRIPTS.items():
            self.procs[name] = subprocess.Popen([sys.executable, script], cwd=ROOT, env=self.env,
                                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for name in SCRIPTS:
            self.wait_until_up(name)

    def wait_until_up(self, name: str, timeout: float = 60) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.procs[name].poll() is not None:
                raise RuntimeError(f"The {name} agent exited during start-up")
            try:
                if httpx.get(f"{self.urls[name]}/.well-known/agent.json", timeout=2).status_code == 200:
                    return
            except httpx.HTTPError:
                time.sleep(0.3)
        raise RuntimeError(f"The {name} agent did not start within {timeout} s")

    def stop(self, name: str) -> None:
        proc = self.procs[name]
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=10)

    def stop_all(self) -> None:
        for name in self.procs:
            self.stop(name)


@pytest.fixture(scope="module")
def agents():
    running = Agents()
    try:
        running.start_all()
        yield running
    finally:
        running.stop_all()


@pytest.fixture(scope="module")
def http():
    with httpx.Client(timeout=60) as client:
        yield client
