import os
from pathlib import Path

import pytest

from offline import network_blocked
from synthetic_aaf import Timeline


@pytest.fixture(autouse=True)
def block_outbound_network(monkeypatch):
    # The worker runs as a subprocess, so child interpreters install the guard too.
    startup = Path(__file__).parent / "offline_startup"
    monkeypatch.setenv("PYTHONPATH", str(startup), prepend=os.pathsep)
    with network_blocked():
        yield


@pytest.fixture
def make_aaf(tmp_path):
    def build(name="synthetic.aaf", *, sector_size=512, major_version=None):
        return Timeline().export(
            tmp_path / name, sector_size=sector_size, major_version=major_version
        )

    return build
