"""Importing this blocks outbound network for the life of a Python process a test started."""

from pathlib import Path
import sys

sys.path.append(str(Path(__file__).resolve().parents[1]))

from offline import network_blocked

_blocked = network_blocked()  # keep the reference: a collected context manager unpatches
_blocked.__enter__()
