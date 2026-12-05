# t6-aaf-checker

## Purpose & Boundaries
- **Purpose**: Public read-only AAF Gate quality-control worker (`src/aaf_qc_worker/`, Python 3.12, NDJSON CLI `aaf-qc-worker`) and native Apple Silicon SwiftUI shell (`app/`).
- **In scope**: AAF container/timeline/audio QC rules (`src/aaf_qc_worker/rules.json`), comparison mode, marker export, SwiftUI UI (`app/Sources/`), and arm64 packaging (`scripts/`).
- **Boundaries**: **Public repository**—all tests and fixtures must generate synthetic AAFs in temp directories; never commit real client AAFs, media, names, or secrets. Read-only against input AAFs.

## Repo Map
- `src/aaf_qc_worker/` — Python 3.12 worker package (`cli`, `check`, `compare`, `container`, `audio`, `timeline`, `markers`, `report`, `src/aaf_qc_worker/rules.json`)
- `tests/` — Synthetic pytest suites (`tests/test_check_cli.py`, `tests/test_compare_cli.py`, `tests/synthetic_aaf.py`, `tests/test_app_bundle.py`, `tests/test_corpus_acceptance.py`)
- `app/` — Native macOS SwiftUI app (`app/Package.swift`, `app/Sources/`, `app/Tests/`)
- `scripts/` — PyInstaller worker and signed `.app` bundle builders (`scripts/build_worker.sh`, `scripts/build_app.sh`, `scripts/worker.spec`)
- `docs/` — Packaging/signing guide (`docs/build.md`) and `docs/agents/`

## Commands
- **Single test**: `uv run --python 3.12 --isolated --with '.[test]' pytest tests/test_check_cli.py -q`
- **Full offline suite**: `uv run --python 3.12 --isolated --with '.[test]' --with pytest-xdist pytest -n auto -m "not packaged and not corpus" -q`

## Guardrails & Gotchas
- **Python version & markers**: Requires Python `==3.12.*`; `-m packaged` requires a built arm64 onedir worker (`scripts/build_worker.sh`), and `-m corpus` requires local `AAF_GATE_CORPUS`.
- **SwiftUI & macOS build**: Run `swift test --package-path app` (serial `--no-parallel` if timing-sensitive) and `./scripts/build_app.sh` on Apple Silicon macOS with Command Line Tools; CI runs Python offline checks on Ubuntu with `OPENBLAS_NUM_THREADS=1`, `OMP_NUM_THREADS=1`, and `--basetemp=/dev/shm/ci-tmp`.
- **Synthetic fixtures only**: Tests invoke `aaf-qc-worker` as a subprocess against temporary synthetic AAFs; never commit real media or client names.

## Agent Skills & Deeper Docs
- `README.md` — Read for NDJSON event schema (`run_started`, `progress`, `finding`, `diff_item`, `terminal`), verdict exit codes, and compare rules.
- `docs/build.md` — Read before modifying PyInstaller specs, Swift app bundling, or codesigning.
- `docs/agents/issue-tracker.md` — Read before creating, triaging, or closing GitHub issues (`mclbautista/t6-aaf-checker`).
- `docs/agents/triage-labels.md`, `docs/agents/domain.md` — Read when triaging issues or exploring ADRs.
