"""Make the backend's modules importable and keep the tests offline."""

import os
import sys
from pathlib import Path

# The Prompt Guard classifier is a network call; the rules-only path is what these tests cover.
os.environ["PROMPT_GUARD"] = "off"
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
