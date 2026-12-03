"""Where each agent listens. Override with environment variables, for example to use other ports:

    DEMAND_AGENT_URL=http://127.0.0.1:9001 python agents/demand_agent/agent.py
"""

import os
from urllib.parse import urlparse

# 127.0.0.1 rather than localhost: on Windows, localhost tries IPv6 first, and the
# agents listen on IPv4 only, which would slow every call.
DEMAND_AGENT_URL = os.getenv("DEMAND_AGENT_URL", "http://127.0.0.1:8001").rstrip("/")
PRICING_AGENT_URL = os.getenv("PRICING_AGENT_URL", "http://127.0.0.1:8002").rstrip("/")
INVENTORY_AGENT_URL = os.getenv("INVENTORY_AGENT_URL", "http://127.0.0.1:8003").rstrip("/")
FRONTEND_PORT = int(os.getenv("FRONTEND_PORT", "7860"))

# The agents have no login, so they listen on this computer only.
HOST = "127.0.0.1"


def port_of(url: str) -> int:
    return urlparse(url).port or 80
