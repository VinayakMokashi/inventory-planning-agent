"""Start the three agents and the web page; Ctrl+C stops them all.

    python run_agents.py

Works on Windows, macOS and Linux. Every service runs with the same Python as this
script, so start it from the environment that has requirements.txt installed.
Ports come from common/settings.py (override with DEMAND_AGENT_URL and friends).
"""

import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx

from common.settings import DEMAND_AGENT_URL, FRONTEND_PORT, INVENTORY_AGENT_URL, PRICING_AGENT_URL, port_of

ROOT = Path(__file__).resolve().parent
AGENTS = [  # (name, script, port)
    ("Demand Agent", "agents/demand_agent/agent.py", port_of(DEMAND_AGENT_URL)),
    ("Pricing Agent", "agents/pricing_agent/agent.py", port_of(PRICING_AGENT_URL)),
    ("Inventory Agent", "agents/inventory_agent/agent.py", port_of(INVENTORY_AGENT_URL)),
]
FRONTEND = ("Web page", "frontend/app.py", FRONTEND_PORT)


def port_in_use(port: int) -> bool:
    with socket.socket() as sock:
        return sock.connect_ex(("127.0.0.1", port)) == 0


def wait_until_up(url: str, proc: subprocess.Popen, timeout: float = 90) -> bool:
    """Poll url until it answers 200. Give up if the process exits or time runs out."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and proc.poll() is None:
        try:
            if httpx.get(url, timeout=2).status_code == 200:
                return True
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    return False


def stop(procs: list[subprocess.Popen]) -> None:
    for proc in procs:
        if proc.poll() is None:
            proc.terminate()
    for proc in procs:
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


def start(name: str, script: str, port: int) -> subprocess.Popen:
    print(f"Starting {name} on port {port}...", flush=True)
    return subprocess.Popen([sys.executable, script], cwd=ROOT)


def main() -> int:
    busy = [port for _, _, port in AGENTS + [FRONTEND] if port_in_use(port)]
    if busy:
        print(f"Port(s) {busy} already in use. Is an earlier run still going? Stop it and try again.")
        return 1

    # Treat Ctrl+Break (Windows) and SIGTERM like Ctrl+C, so the services stop too.
    for sig in ("SIGBREAK", "SIGTERM"):
        if hasattr(signal, sig):
            signal.signal(getattr(signal, sig), signal.default_int_handler)

    procs: list[subprocess.Popen] = []
    try:
        # Start all four at once (importing Gradio is the slow part), then wait for each.
        checks = [(name, f"http://127.0.0.1:{port}/.well-known/agent.json", start(name, script, port))
                  for name, script, port in AGENTS]
        name, script, port = FRONTEND
        checks.append((name, f"http://127.0.0.1:{port}/", start(name, script, port)))
        procs += [proc for _, _, proc in checks]
        for name, url, proc in checks:
            if not wait_until_up(url, proc):
                print(f"{name} did not start; see the messages above.")
                return 1
            print(f"  {name} is up.", flush=True)

        print("\nThe multi-agent system is running:")
        for name, _, port in AGENTS:
            print(f"  {name:<16} http://127.0.0.1:{port}/.well-known/agent.json")
        print(f"  {FRONTEND[0]:<16} http://127.0.0.1:{FRONTEND[2]}   <- open this in your browser")
        print("Press Ctrl+C to stop everything.\n", flush=True)

        while all(proc.poll() is None for proc in procs):
            time.sleep(1)
        print("A service stopped unexpectedly; shutting the others down.")
        return 1
    except KeyboardInterrupt:
        print("\nShutting down...")
        return 0
    finally:
        stop(procs)


if __name__ == "__main__":
    sys.exit(main())
