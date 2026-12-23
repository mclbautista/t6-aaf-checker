"""The referee caller workflow (#59): the shared t6-core referee runs on every PR, from main."""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PIN = "41e1785b224b8f2d06029e1c977545901af4c44d"

# The whole file without comments. No branch or path filter, because a required check must
# always report. No steps or checkout, so nothing here runs the pull request's code.
EXPECTED = f"""\
name: Referee

on:
  pull_request_target:
    types: [opened, synchronize, reopened, labeled, unlabeled]

permissions:
  contents: read

jobs:
  referee:
    uses: mclbautista/t6-core/.github/workflows/referee.yml@{PIN}
    with:
      t6-core-ref: {PIN}
"""


def test_only_calls_the_pinned_referee_from_the_base_branch_with_read_access():
    text = (ROOT / ".github/workflows/referee.yml").read_text(encoding="utf-8")
    lines = text.splitlines(keepends=True)
    assert "".join(line for line in lines if not line.startswith("#")) == EXPECTED
