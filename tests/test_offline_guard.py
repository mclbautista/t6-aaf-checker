"""The suite's network guard, in the test process and in the Python processes it starts."""

import socket
import subprocess
import sys

import pytest

from offline import NetworkBlocked
from test_report_cli import fixed_clock, startup_code


BLOCKED = "Real network call blocked"


@pytest.mark.parametrize("call", [
    lambda: socket.create_connection(("example.invalid", 443), timeout=1),
    lambda: socket.socket().connect(("203.0.113.5", 443)),
    lambda: socket.socket().connect_ex(("203.0.113.5", 443)),
    lambda: socket.getaddrinfo("example.invalid", 443),
    lambda: socket.gethostbyname("example.invalid"),
    lambda: socket.gethostbyname_ex("example.invalid"),
    lambda: socket.gethostbyaddr("203.0.113.5"),
    lambda: socket.getnameinfo(("203.0.113.5", 443), 0),
])
def test_real_network_call_fails_with_a_clear_message(call):
    with pytest.raises(NetworkBlocked, match=BLOCKED):
        call()


def test_loopback_is_allowed():
    socket.gethostbyname("localhost")
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        with socket.create_connection(server.getsockname(), timeout=1):
            pass


def test_code_catching_exception_cannot_swallow_the_block():
    with pytest.raises(NetworkBlocked):
        try:
            socket.create_connection(("203.0.113.5", 443), timeout=1)
        except Exception:
            pass


PROBE = "import socket; socket.create_connection(('203.0.113.5', 443), timeout=1)"


def run_python(code):
    return subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=30,
    )


def test_python_started_by_a_test_is_blocked_too():
    process = run_python(PROBE)

    assert process.returncode != 0
    assert BLOCKED in process.stderr


@pytest.mark.parametrize("own_startup", ["fixed_clock", "startup_code"])
def test_tests_with_their_own_startup_code_keep_the_block(
    request, tmp_path, monkeypatch, own_startup,
):
    if own_startup == "fixed_clock":
        request.getfixturevalue("fixed_clock")
    else:
        startup_code(tmp_path, monkeypatch, "")

    process = run_python(PROBE)

    assert process.returncode != 0
    assert BLOCKED in process.stderr
