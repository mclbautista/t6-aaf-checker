"""Check reports, observed only through the worker CLI and its output files."""

from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time

from pypdf import PdfReader
import pytest

from test_check_cli import WORKER, check
from sparse_aaf import place_essence_at_boundary
from synthetic_aaf import Clip, Timeline, edit_export, patch_header


@pytest.fixture
def fixed_clock(tmp_path, monkeypatch):
    """Freeze the subprocess's system clock, without replacing worker code."""
    startup = tmp_path / "python-startup"
    startup.mkdir()
    (startup / "sitecustomize.py").write_text(
        "import offline_install\n"
        "import datetime\n"
        "class FixedDatetime(datetime.datetime):\n"
        "    @classmethod\n"
        "    def now(cls, tz=None):\n"
        "        return cls(2026, 11, 18, 9, 45, tzinfo=tz)\n"
        "datetime.datetime = FixedDatetime\n"
    )
    monkeypatch.setenv("PYTHONPATH", str(startup) + os.pathsep + os.environ.get("PYTHONPATH", ""))


def file_hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def startup_code(tmp_path, monkeypatch, code):
    startup = tmp_path / "io-startup"
    startup.mkdir()
    (startup / "sitecustomize.py").write_text("import offline_install\n" + code)
    monkeypatch.setenv("PYTHONPATH", str(startup) + os.pathsep + os.environ.get("PYTHONPATH", ""))


def stop_at_io_then_signal(path, termination, *, flagged=None):
    """Wait for the OS-boundary fixture to suspend the CLI during a write."""
    command = (["check", str(path)] if flagged is None else
               ["compare", "--flagged", str(flagged), "--corrected", str(path)])
    process = subprocess.Popen(
        [sys.executable, str(WORKER), *command],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            pid, status = os.waitpid(process.pid, os.WUNTRACED | os.WNOHANG)
            if pid:
                if os.WIFSTOPPED(status):
                    break
                pytest.fail("Worker exited before reaching the delayed filesystem write")
            time.sleep(0.01)
        else:
            pytest.fail("Worker did not reach the delayed filesystem write")
        process.send_signal(termination)
        if termination != signal.SIGKILL:
            process.send_signal(signal.SIGCONT)
        stdout, _ = process.communicate(timeout=15)
        events = [json.loads(line) for line in stdout.splitlines()]
        assert events[0]["type"] == "run_started"
        assert any(event["type"] == "progress" for event in events)
        assert not any(event["type"] == "terminal" for event in events)
    finally:
        if process.poll() is None:
            process.kill()
        process.communicate()


def reports(events):
    paths = [Path(path) for path in events[-1]["report_paths"]]
    assert len(paths) == 2
    assert {path.suffix for path in paths} == {".pdf", ".json"}
    assert len({path.stem for path in paths}) == 1
    return {path.suffix: path for path in paths}


@pytest.mark.parametrize("verdict", ["PASS", "FAIL", "ERROR"])
def test_check_writes_named_pdf_and_json_and_lists_both_paths(make_aaf, verdict):
    path = make_aaf("Synthetic reel.aaf", major_version=4 if verdict == "FAIL" else 3)
    if verdict == "ERROR":
        path.write_bytes(b"Not an AAF")
    before = datetime.now()

    events = check(path)

    after = datetime.now()
    assert events[-1]["verdict"] == verdict
    saved = reports(events)
    for report in saved.values():
        assert report.parent == path.parent
        match = re.fullmatch(rf"Synthetic reel_AAFGate_{verdict}_(\d{{8}}-\d{{4}})", report.stem)
        assert match
        assert before.strftime("%Y%m%d-%H%M") <= match[1] <= after.strftime("%Y%m%d-%H%M")
    assert PdfReader(saved[".pdf"]).pages
    assert json.loads(saved[".json"].read_text())["verdict"] == verdict


def test_json_contains_provenance_counts_and_complete_event_findings(tmp_path):
    path = (Timeline().with_clip(1, sample_value=0, duration=72)
            .with_clip(2, scene="", bext=False, ixml=(("NOTE", "x"),))
            .with_clip(3, scene="", bext=False, ixml=(("NOTE", "x"),)).export(tmp_path / "findings.aaf"))
    place_essence_at_boundary(path)
    patch_header(path, major_version=4)
    before = datetime.now().astimezone()

    events = check(path)

    after = datetime.now().astimezone()
    saved = reports(events)
    data = json.loads(saved[".json"].read_text())
    assert data["schema_version"] == 1
    assert data["verdict"] == "FAIL"
    assert data["app_version"] == events[0]["worker_version"] == "0.2.0"
    assert data["rule_version"] == events[0]["rule_version"] == "1.1.0"
    assert data["aaf_path"] == str(path)
    with path.open("rb") as stream:
        assert data["aaf_sha256"] == hashlib.file_digest(stream, "sha256").hexdigest()
    assert before <= datetime.fromisoformat(data["run_datetime"]) <= after
    assert datetime.fromisoformat(data["run_datetime"]).strftime("%Y%m%d-%H%M") in saved[".json"].stem
    assert data["user"] == getpass.getuser()
    assert data["counts"] == {
        "by_severity": {"FAIL": 2, "WARN": 2, "INFO": 2},
        "by_rule": {"container_corrupt": 1, "digital_silence": 1,
                    "missing_field_recorder_metadata": 2, "no_broadcast_wav_chunk": 2},
    }
    assert data["findings"] == [
        {key: value for key, value in event.items() if key not in ("schema_version", "type")}
        for event in events if event["type"] == "finding"
    ]
    container = next(f for f in data["findings"] if f["rule_id"] == "container_corrupt")
    assert [clip["clip_name"] for clip in container["likely_empty_clips"]] == ["Clip 2", "Clip 3"]


def test_pdf_leads_with_verdict_and_groups_every_finding_by_severity_and_rule(tmp_path):
    path = (Timeline().with_clip(1, sample_value=0, duration=72, name="Dialogue <one> & two")
            .with_clip(2, scene="", bext=False, ixml=(("NOTE", "x"),))
            .with_clip(3, scene="", bext=False, ixml=(("NOTE", "x"),)).export(tmp_path / "grouped.aaf", major_version=4))

    events = check(path)

    saved = reports(events)
    data = json.loads(saved[".json"].read_text())
    text = "\n".join(page.extract_text() for page in PdfReader(saved[".pdf"]).pages)
    assert text.startswith("Verdict: FAIL\n")
    headings = ["FAIL - Container corrupt (1)", "FAIL - Digital silence (1)",
                "WARN - Missing field-recorder metadata (2)",
                "INFO - No broadcast-WAV chunk (2)"]
    offsets = [text.index(heading) for heading in headings]
    assert offsets == sorted(offsets)
    assert text.count("WARN - Missing field-recorder metadata (2)") == 1
    assert text.count("INFO - No broadcast-WAV chunk (2)") == 1
    # All provenance, summary counts and finding fields survive PDF extraction.
    compact_text = "".join(text.split())
    for key in ("app_version", "rule_version", "aaf_path", "aaf_sha256", "run_datetime", "user"):
        assert "".join(data[key].split()) in compact_text
    assert "FAIL: 2 | WARN: 2 | INFO: 2" in text
    # INFO notes appear as a count only; the JSON keeps every one.
    for finding in (item for item in data["findings"] if item["severity"] != "INFO"):
        for key in ("rule_id", "message", "fix_instruction", "clip_name", "source_file", "record_in_timecode"):
            if finding.get(key):
                assert "".join(finding[key].split()) in compact_text
        if finding["track"]:
            assert f'{finding["track"]["name"]} (slot {finding["track"]["slot_id"]})' in text


def test_pdf_includes_likely_empty_clip_locations_and_error_reason(tmp_path):
    path = Timeline().export(tmp_path / "affected.aaf")
    place_essence_at_boundary(path)
    patch_header(path, major_version=4)

    saved = reports(check(path))

    text = "\n".join(page.extract_text() for page in PdfReader(saved[".pdf"]).pages)
    assert "Likely to import empty (2)" in text
    for clip in ("Clip 2", "Clip 3", "clip_2.wav", "clip_3.wav", "00:00:00:00"):
        assert clip in text
    path.write_bytes(b"Not an AAF")
    events = check(path)
    saved = reports(events)
    text = "\n".join(page.extract_text() for page in PdfReader(saved[".pdf"]).pages)
    assert text.startswith("Verdict: ERROR\n")
    assert "".join(events[-1]["reason"].split()) in "".join(text.split())
    assert json.loads(saved[".json"].read_text())["reason"] == events[-1]["reason"]


def test_same_minute_reruns_keep_previous_reports_and_add_numeric_suffix(make_aaf, fixed_clock):
    path = make_aaf()
    first = reports(check(path))
    original_hashes = {suffix: file_hash(report) for suffix, report in first.items()}

    second = reports(check(path))

    for suffix in (".pdf", ".json"):
        assert second[suffix].stem == first[suffix].stem + "_2"
        assert file_hash(first[suffix]) == original_hashes[suffix]
    third = reports(check(path))
    assert third[".pdf"].stem == first[".pdf"].stem + "_3"


@pytest.mark.parametrize("extension", [".pdf", ".json"])
def test_existing_single_extension_reserves_the_whole_report_pair(make_aaf, fixed_clock, extension):
    path = make_aaf()
    occupied = path.with_name("synthetic_AAFGate_PASS_20261118-0945" + extension)
    occupied.write_bytes(b"Earlier report - preserve me")

    saved = reports(check(path))

    assert occupied.read_bytes() == b"Earlier report - preserve me"
    assert saved[".pdf"].stem == "synthetic_AAFGate_PASS_20261118-0945_2"
    assert saved[".json"].stem == saved[".pdf"].stem


@pytest.mark.parametrize("verdict", ["PASS", "FAIL", "ERROR"])
def test_read_only_folder_preserves_verdict_and_explains_report_not_saved(make_aaf, verdict):
    path = make_aaf(major_version=4 if verdict == "FAIL" else 3)
    if verdict == "ERROR":
        path.write_bytes(b"Not an AAF")
    original = {entry.name: file_hash(entry) for entry in path.parent.iterdir()}
    path.parent.chmod(0o555)
    try:
        events = check(path)
    finally:
        path.parent.chmod(0o755)

    terminal = events[-1]
    assert terminal["verdict"] == verdict
    assert terminal["report_paths"] == []
    assert "report not saved" in terminal["report_error"].lower()
    assert "permission" in terminal["report_error"].lower()
    if verdict == "ERROR":
        assert "Cannot complete check" in terminal["reason"]
    assert {entry.name: file_hash(entry) for entry in path.parent.iterdir()} == original


@pytest.mark.parametrize("termination", [signal.SIGTERM, signal.SIGKILL])
def test_killed_report_build_leaves_delivery_unchanged_even_with_tmpdir_inside_it(
    tmp_path, monkeypatch, termination,
):
    path = Timeline().export(tmp_path / "delivery" / "cancelled.aaf")
    original = {entry.name: file_hash(entry) for entry in path.parent.iterdir()}
    # Suspend at the filesystem boundary when any PDF is opened for writing.
    # No worker module or report function is replaced.
    startup_code(tmp_path, monkeypatch,
        "import builtins, os, signal\n"
        "original_open = builtins.open\n"
        "def delayed_open(file, mode='r', *args, **kwargs):\n"
        "    stream = original_open(file, mode, *args, **kwargs)\n"
        "    if str(file).endswith('.pdf') and 'w' in mode:\n"
        "        os.kill(os.getpid(), signal.SIGSTOP)\n"
        "    return stream\n"
        "builtins.open = delayed_open\n"
    )
    monkeypatch.setenv("TMPDIR", str(path.parent))

    stop_at_io_then_signal(path, termination)

    assert sorted(entry.name for entry in path.parent.iterdir()) == sorted(original)
    assert {entry.name: file_hash(entry) for entry in path.parent.iterdir()} == original


def test_sigterm_during_publication_removes_the_already_published_file(tmp_path, monkeypatch):
    path = Timeline().export(tmp_path / "delivery" / "cancelled.aaf")
    original = {entry.name: file_hash(entry) for entry in path.parent.iterdir()}
    startup_code(tmp_path, monkeypatch,
        "import os, signal\n"
        "original_link = os.link\n"
        "def delayed_link(source, destination, *args, **kwargs):\n"
        "    original_link(source, destination, *args, **kwargs)\n"
        "    os.kill(os.getpid(), signal.SIGSTOP)\n"
        "os.link = delayed_link\n"
    )

    stop_at_io_then_signal(path, signal.SIGTERM)

    assert sorted(entry.name for entry in path.parent.iterdir()) == sorted(original)
    assert {entry.name: file_hash(entry) for entry in path.parent.iterdir()} == original


def test_sigterm_delivered_to_another_thread_during_publication_removes_the_published_file(
    tmp_path, monkeypatch,
):
    # Numeric libraries keep worker threads that can receive the process signal.
    path = Timeline().export(tmp_path / "delivery" / "cancelled.aaf")
    original = {entry.name: file_hash(entry) for entry in path.parent.iterdir()}
    startup_code(tmp_path, monkeypatch,
        "import os, signal, threading\n"
        "threading.Thread(target=threading.Event().wait, daemon=True).start()\n"
        "original_link = os.link\n"
        "def delayed_link(source, destination, *args, **kwargs):\n"
        "    original_link(source, destination, *args, **kwargs)\n"
        "    os.kill(os.getpid(), signal.SIGSTOP)\n"
        "os.link = delayed_link\n"
    )

    stop_at_io_then_signal(path, signal.SIGTERM)

    assert sorted(entry.name for entry in path.parent.iterdir()) == sorted(original)
    assert {entry.name: file_hash(entry) for entry in path.parent.iterdir()} == original


@pytest.mark.parametrize("hook", [
    "event == 'return' and frame.f_code.co_name == 'publish_reports'"
    " and frame.f_code.co_filename.endswith('report.py')",
    "event == 'return' and frame.f_code.co_name == 'write_reports'"
    " and frame.f_code.co_filename.endswith('report.py')",
    "event == 'call' and frame.f_code.co_name == 'emit'"
    " and frame.f_locals.get('event_type') == 'terminal'",
], ids=["publish_returns", "write_reports_returns", "terminal_emission_starts"])
@pytest.mark.parametrize("cancel", [signal.SIGTERM, signal.SIGINT])
def test_cancel_at_a_late_boundary_removes_the_published_pair(tmp_path, monkeypatch, hook, cancel):
    path = Timeline().export(tmp_path / "delivery" / "cancelled.aaf")
    original = {entry.name: file_hash(entry) for entry in path.parent.iterdir()}
    # Suspend at a point after publication where the caller has not yet finished.
    startup_code(tmp_path, monkeypatch,
        "import os, signal, sys\n"
        "def stop_at_boundary(frame, event, arg):\n"
        f"    if {hook}:\n"
        "        os.kill(os.getpid(), signal.SIGSTOP)\n"
        "sys.setprofile(stop_at_boundary)\n"
    )

    stop_at_io_then_signal(path, cancel)

    assert sorted(entry.name for entry in path.parent.iterdir()) == sorted(original)
    assert {entry.name: file_hash(entry) for entry in path.parent.iterdir()} == original


def test_sigterm_during_a_name_collision_still_cancels_without_publishing(tmp_path, monkeypatch):
    path = Timeline().export(tmp_path / "delivery" / "cancelled.aaf")
    original = {entry.name: file_hash(entry) for entry in path.parent.iterdir()}
    # The first link finds its name already taken, as a concurrent run would leave it.
    startup_code(tmp_path, monkeypatch,
        "import os, signal\n"
        "original_link = os.link\n"
        "taken = []\n"
        "def delayed_link(source, destination, *args, **kwargs):\n"
        "    if not taken:\n"
        "        taken.append(destination)\n"
        "        open(destination, 'w').close()\n"
        "        os.kill(os.getpid(), signal.SIGSTOP)\n"
        "    return original_link(source, destination, *args, **kwargs)\n"
        "os.link = delayed_link\n"
    )

    stop_at_io_then_signal(path, signal.SIGTERM)

    # Only the colliding name the fixture itself planted may remain.
    remaining = {entry.name: file_hash(entry) for entry in path.parent.iterdir()
                 if entry.name in original or entry.stat().st_size}
    assert remaining == original


def test_sigterm_during_collision_cleanup_still_removes_the_published_pdf(tmp_path, monkeypatch):
    path = Timeline().export(tmp_path / "delivery" / "cancelled.aaf")
    original = {entry.name: file_hash(entry) for entry in path.parent.iterdir()}
    # An existing JSON report makes the second link collide, so the PDF just
    # linked is cleaned up; the cancel lands as that cleanup starts to unlink.
    startup_code(tmp_path, monkeypatch,
        "import os, pathlib, signal\n"
        "original_link = os.link\n"
        "def colliding_link(source, destination, *args, **kwargs):\n"
        "    if str(destination).endswith('.json') and not os.path.exists(destination):\n"
        "        open(destination, 'w').close()\n"
        "    return original_link(source, destination, *args, **kwargs)\n"
        "os.link = colliding_link\n"
        "original_unlink = pathlib.Path.unlink\n"
        "stopped = []\n"
        "def delayed_unlink(self, *args, **kwargs):\n"
        "    if not stopped and self.suffix == '.pdf' and 'cancelled_AAFGate' in self.name:\n"
        "        stopped.append(1)\n"
        "        os.kill(os.getpid(), signal.SIGSTOP)\n"
        "    return original_unlink(self, *args, **kwargs)\n"
        "pathlib.Path.unlink = delayed_unlink\n"
    )

    stop_at_io_then_signal(path, signal.SIGTERM)

    assert not list(path.parent.glob("*.pdf"))
    assert {entry.name: file_hash(entry) for entry in path.parent.iterdir()
            if entry.name in original} == original


def test_sigterm_during_staging_cleanup_removes_the_published_pair(tmp_path, monkeypatch):
    path = Timeline().export(tmp_path / "delivery" / "cancelled.aaf")
    original = {entry.name: file_hash(entry) for entry in path.parent.iterdir()}
    startup_code(tmp_path, monkeypatch,
        "import os, shutil, signal\n"
        "original_rmtree = shutil.rmtree\n"
        "def delayed_rmtree(*args, **kwargs):\n"
        "    os.kill(os.getpid(), signal.SIGSTOP)\n"
        "    return original_rmtree(*args, **kwargs)\n"
        "shutil.rmtree = delayed_rmtree\n"
    )

    stop_at_io_then_signal(path, signal.SIGTERM)

    assert sorted(entry.name for entry in path.parent.iterdir()) == sorted(original)
    assert {entry.name: file_hash(entry) for entry in path.parent.iterdir()} == original


def wait_until_stopped(process):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        pid, status = os.waitpid(process.pid, os.WUNTRACED | os.WNOHANG)
        if pid:
            if os.WIFSTOPPED(status):
                return
            pytest.fail("Worker exited before reaching the delayed filesystem call")
        time.sleep(0.01)
    pytest.fail("Worker did not reach the delayed filesystem call")


def test_cancelled_rollback_does_not_delete_a_concurrent_runs_reports(tmp_path, monkeypatch):
    path = Timeline().export(tmp_path / "delivery" / "shared.aaf")
    # Both runs share a frozen clock, so they publish under the same names.
    # Only the cancelled run suspends: once as staging is cleaned up after
    # publication, and again after its rollback has unlinked both reports.
    startup_code(tmp_path, monkeypatch,
        "import datetime, os\n"
        "class FixedDatetime(datetime.datetime):\n"
        "    @classmethod\n"
        "    def now(cls, tz=None):\n"
        "        return cls(2026, 11, 18, 9, 45, tzinfo=tz)\n"
        "datetime.datetime = FixedDatetime\n"
        "if os.environ.get('AAF_GATE_TEST_CANCELLED_RUN'):\n"
        "    import pathlib, shutil, signal\n"
        "    original_rmtree = shutil.rmtree\n"
        "    def delayed_rmtree(*args, **kwargs):\n"
        "        os.kill(os.getpid(), signal.SIGSTOP)\n"
        "        return original_rmtree(*args, **kwargs)\n"
        "    shutil.rmtree = delayed_rmtree\n"
        "    original_unlink = pathlib.Path.unlink\n"
        "    unlinked = []\n"
        "    def delayed_unlink(self, *args, **kwargs):\n"
        "        result = original_unlink(self, *args, **kwargs)\n"
        "        if 'AAFGate' in self.name:\n"
        "            unlinked.append(self)\n"
        "            if len(unlinked) == 2:\n"
        "                os.kill(os.getpid(), signal.SIGSTOP)\n"
        "        return result\n"
        "    pathlib.Path.unlink = delayed_unlink\n"
    )
    cancelled = subprocess.Popen(
        [sys.executable, str(WORKER), "check", str(path)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        env=dict(os.environ, AAF_GATE_TEST_CANCELLED_RUN="1"),
    )
    try:
        wait_until_stopped(cancelled)
        cancelled.send_signal(signal.SIGTERM)
        cancelled.send_signal(signal.SIGCONT)
        wait_until_stopped(cancelled)
        assert not list(path.parent.glob("*AAFGate*"))

        # A concurrent run now publishes its reports under the freed names.
        saved = reports(check(path))
        assert saved[".pdf"].stem == "shared_AAFGate_PASS_20261118-0945"
        published = {suffix: file_hash(report) for suffix, report in saved.items()}

        cancelled.send_signal(signal.SIGCONT)
        stdout, _ = cancelled.communicate(timeout=15)
        assert not any(json.loads(line)["type"] == "terminal" for line in stdout.splitlines())
        assert cancelled.returncode != 0
    finally:
        if cancelled.poll() is None:
            cancelled.kill()
        cancelled.communicate()

    assert {suffix: file_hash(report) for suffix, report in saved.items()
            if report.exists()} == published


def test_broken_stdout_at_terminal_emission_keeps_the_finished_reports(tmp_path, monkeypatch):
    path = Timeline().export(tmp_path / "delivery" / "finished.aaf")
    # The reader goes away just before the terminal event; nothing cancels the run.
    startup_code(tmp_path, monkeypatch,
        "import os, sys\n"
        "def break_stdout(frame, event, arg):\n"
        "    if (event == 'call' and frame.f_code.co_name == 'emit'\n"
        "            and frame.f_locals.get('event_type') == 'terminal'):\n"
        "        reader, writer = os.pipe()\n"
        "        os.close(reader)\n"
        "        os.dup2(writer, 1)\n"
        "sys.setprofile(break_stdout)\n"
    )

    process = subprocess.run(
        [sys.executable, str(WORKER), "check", str(path)],
        capture_output=True, text=True, timeout=15,
    )

    assert process.returncode != 0
    assert "BrokenPipeError" in process.stderr
    assert not any(json.loads(line)["type"] == "terminal" for line in process.stdout.splitlines())
    assert len(list(path.parent.glob("finished_AAFGate_PASS_*.pdf"))) == 1
    assert len(list(path.parent.glob("finished_AAFGate_PASS_*.json"))) == 1


def test_concurrent_checks_publish_distinct_complete_pairs(make_aaf, fixed_clock):
    path = make_aaf()

    with ThreadPoolExecutor(max_workers=4) as pool:
        runs = list(pool.map(check, [path] * 4))

    pairs = [reports(events) for events in runs]
    assert len({pair[".pdf"] for pair in pairs}) == 4
    for pair in pairs:
        assert PdfReader(pair[".pdf"]).pages
        assert json.loads(pair[".json"].read_text())["verdict"] == "PASS"
    assert len(list(path.parent.glob("*.pdf"))) == 4
    assert len(list(path.parent.glob("*.json"))) == 4


def test_failed_second_publication_rolls_back_the_pair(tmp_path, monkeypatch):
    path = Timeline().export(tmp_path / "delivery" / "write-failure.aaf")
    original = {entry.name: file_hash(entry) for entry in path.parent.iterdir()}
    startup_code(tmp_path, monkeypatch,
        "import errno, os\n"
        "original_link = os.link\n"
        "def full_disk(source, destination, *args, **kwargs):\n"
        "    if str(destination).endswith('.json'):\n"
        "        raise OSError(errno.ENOSPC, 'No space left on device')\n"
        "    return original_link(source, destination, *args, **kwargs)\n"
        "os.link = full_disk\n"
    )

    events = check(path)

    assert events[-1]["verdict"] == "PASS"
    assert events[-1]["report_paths"] == []
    assert "No space left" in events[-1]["report_error"]
    assert {entry.name: file_hash(entry) for entry in path.parent.iterdir()} == original


def test_1600_findings_render_in_under_ten_seconds_and_all_survive_pagination(tmp_path):
    path = Timeline((Clip("Repeated clip", "clip.wav", 3, duration=72, head=0, tail=0,
                          sample_value=0, scene="", bext=False,
                          ixml=(("NOTE", "x"),)),)).export(tmp_path / "many.aaf")
    with edit_export(path) as aaf:
        sequence = next(aaf.content.compositionmobs()).slot_at(3).segment
        original = sequence.components[0]
        for _ in range(399):
            sequence.components.append(original.copy())

    events = []
    with subprocess.Popen([sys.executable, str(WORKER), "check", str(path)],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as process:
        for line in process.stdout:
            event = json.loads(line)
            events.append(event)
            if event["type"] in ("progress", "finding"):
                rendering_started = time.monotonic()
            elif event["type"] == "terminal":
                rendering_seconds = time.monotonic() - rendering_started
        process.wait(timeout=30)
        assert process.returncode == 1, process.stderr.read()

    saved = reports(events)
    assert rendering_seconds < 10, f"Report rendering took {rendering_seconds:.2f}s"
    data = json.loads(saved[".json"].read_text())
    assert len(data["findings"]) == 1600
    reader = PdfReader(saved[".pdf"])
    assert len(reader.pages) > 1
    text = "\n".join(page.extract_text() for page in reader.pages)
    for message in ("Every sample in the used range plus handles is digital zero.",
                    "Missing field-recorder metadata: scene.",
                    "Short delivered handles"):
        assert text.count(message) == 400
    assert text.count("INFO - No broadcast-WAV chunk (400)") == 1
    for page_number, page in enumerate(reader.pages, 1):
        assert f"AAF Gate | Page {page_number}" in page.extract_text()


def test_pdf_lists_info_findings_as_a_count_only_and_keeps_them_in_the_json(tmp_path):
    path = Timeline().with_clip(2, bext=False).with_clip(3, bext=False).export(
        tmp_path / "info.aaf",
    )

    events = check(path)

    saved = reports(events)
    data = json.loads(saved[".json"].read_text())
    assert [item["rule_id"] for item in data["findings"]] == ["no_broadcast_wav_chunk"] * 2
    text = "\n".join(page.extract_text() for page in PdfReader(saved[".pdf"]).pages)
    assert "INFO - No broadcast-WAV chunk (2)" in text
    assert "listed in the JSON report" in text
    assert "clip_2.wav" not in text
    assert "clip_3.wav" not in text
