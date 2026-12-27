"""A sandbox moved with `sandy --rsync` takes its hook data with it.

Rolled-up hook days (monthly-*.json, kept after the 90-day statusline
retention) carry no session ids, so before 0.13.1 the same sandbox's summary on
two hosts was added twice, and a host whose transcript copies dedup billed to
another machine also added its rolled day on top of the transcript cost.
"""

import copy
import io
import json
import os
import re
import sys
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import pytest

import cctrack

sys.path.insert(0, str(Path(__file__).parent))
from test_detail import claude_line  # noqa: E402

OLD = "2026-08-15"
BOX = "web-1a2b3c4d"


def src(name, monthly=None):
    return {"name": name, "agent": "claude", "daily": {}, "hook_daily": {},
            "install_date": None, "deltas": [], "_hook_rows": [],
            "_hook_monthly": copy.deepcopy(monthly or {})}


def rolled(cost, box=BOX, sessions=1, day=OLD):
    entry = cctrack._monthly_entry({"cost": cost, "sessions": sessions}, box)
    return {day: entry}


def month_cost(events, sources, month="2026-08"):
    events = cctrack.reconcile_sources(events, sources)
    daily, monthly = cctrack.aggregate(events)
    buf = io.StringIO()
    with redirect_stdout(buf):
        cctrack.print_report(daily, monthly, sources=sources)
    line = next(l for l in buf.getvalue().splitlines() if l.lstrip().startswith(month))
    return float(re.findall(r"\$\s*([\d,]+\.\d\d)", line)[0].replace(",", ""))


def transcript(source):
    lines = [claude_line(f"{OLD}T10:{i:02d}:00Z", f"req_{i}", sid="s1",
                         inp=200_000, out=20_000) for i in range(5)]
    return cctrack.parse_lines(lines, source=source)


def transcript_cost():
    return month_cost(transcript("local"), [src("local")])


# ── which folder a summary belongs to ──────────────────────────────────────

@pytest.mark.parametrize("path, box", [
    ("/h/.sandy/sandboxes/web-1a2b3c4d/claude/cctrack", "web-1a2b3c4d"),
    ("/Users/u/.sandy/sandboxes/.dotfiles-0f0f0f0f/claude/cctrack", ".dotfiles-0f0f0f0f"),
    ("/home/u/.claude/cctrack", None),           # a host's own: never rsynced
    ("/somewhere/else", None),
])
def test_hook_dir_box(path, box):
    assert cctrack._hook_dir_box(path) == box


def test_local_summaries_are_tagged_with_their_sandbox(tmp_path):
    box_dir = tmp_path / "sandboxes" / BOX / "claude" / "cctrack"
    home_dir = tmp_path / "home" / ".claude" / "cctrack"
    for d in (box_dir, home_dir):
        d.mkdir(parents=True)
        (d / "monthly-2026-08.json").write_text(json.dumps({"days": {OLD: {"cost": 2.5, "sessions": 1}}}))
    assert cctrack.load_monthly_hook_summaries(box_dir) == {
        OLD: {"cost": 2.5, "sessions": 1, "by_box": {BOX: {"cost": 2.5, "sessions": 1}}}}
    assert cctrack.load_monthly_hook_summaries(home_dir) == {OLD: {"cost": 2.5, "sessions": 1}}


def test_blob_reads_the_sandbox_from_the_separator_line():
    day = json.dumps({"days": {OLD: {"cost": 3.0, "sessions": 2}}})
    sep = cctrack.MONTHLY_FILE_SEP
    raw = (f"{sep} /h/.sandy/sandboxes/{BOX}/claude/cctrack/monthly-2026-08.json\n{day}\n"
           f"{sep} /h/.claude/cctrack/monthly-2026-08.json\n{day}\n"
           f"{sep}\n{day}\n")                       # older stream: no path
    _, monthly, _ = cctrack.parse_hook_blob(raw)
    assert monthly == {OLD: {"cost": 9.0, "sessions": 6,
                             "by_box": {BOX: {"cost": 3.0, "sessions": 2}}}}


def test_merging_keeps_sandboxes_apart_and_copies_nothing_shared():
    a, b = rolled(1.0), rolled(2.0, box="api-2b3c4d5e")
    target: dict = {}
    cctrack.merge_monthly_summaries(target, a)
    cctrack.merge_monthly_summaries(target, b)
    assert target[OLD]["cost"] == 3.0 and target[OLD]["sessions"] == 2
    assert set(target[OLD]["by_box"]) == {BOX, "api-2b3c4d5e"}
    target[OLD]["by_box"][BOX]["cost"] = 99.0
    assert a[OLD]["by_box"][BOX]["cost"] == 1.0


# ── counting ───────────────────────────────────────────────────────────────

def test_one_sandbox_on_two_hosts_counts_once():
    assert month_cost([], [src("local", rolled(50.0)), src("dgx", rolled(50.0))]) == 50.0


def test_the_larger_figure_wins_and_is_attributed_to_its_host():
    sources = [src("local", rolled(50.0)), src("dgx", rolled(70.0))]
    assert month_cost([], sources) == 70.0
    assert OLD not in sources[0]["hook_rolled_daily"]
    assert sources[1]["hook_rolled_daily"][OLD] == 70.0
    assert OLD not in sources[0]["hook_daily"]


def test_ties_go_to_the_local_machine():
    sources = [src("dgx", rolled(50.0)), src("local", rolled(50.0))]
    month_cost([], sources)
    assert sources[1]["hook_rolled_daily"] == {OLD: 50.0}
    assert sources[0]["hook_rolled_daily"] == {}


def test_different_sandboxes_on_two_hosts_both_count():
    assert month_cost([], [src("local", rolled(50.0)),
                           src("dgx", rolled(20.0, box="api-2b3c4d5e"))]) == 70.0


def test_host_home_summaries_are_never_treated_as_copies():
    assert month_cost([], [src("local", rolled(50.0, box=None)),
                           src("dgx", rolled(50.0, box=None))]) == 100.0


def test_only_the_copied_sandbox_is_removed_from_a_host_day():
    dgx: dict = {}
    cctrack.merge_monthly_summaries(dgx, rolled(50.0))
    cctrack.merge_monthly_summaries(dgx, rolled(8.0, box="api-2b3c4d5e"))
    cctrack.merge_monthly_summaries(dgx, rolled(1.0, box=None))
    sources = [src("local", rolled(50.0)), src("dgx", dgx)]
    assert month_cost([], sources) == 59.0
    assert sources[1]["_hook_monthly"][OLD]["cost"] == pytest.approx(9.0)
    assert sources[1]["_hook_monthly"][OLD]["sessions"] == 2
    assert sources[1]["hook_daily"][OLD]["rolled_sessions"] == 2


def test_reconciling_twice_changes_nothing():
    sources = [src("local", rolled(50.0)), src("dgx", rolled(50.0))]
    cctrack.reconcile_sources([], sources)
    first = copy.deepcopy([s["hook_rolled_daily"] for s in sources])
    cctrack.reconcile_sources([], sources)
    assert [s["hook_rolled_daily"] for s in sources] == first


def test_a_copied_transcript_stops_the_other_hosts_rolled_day():
    """dedup bills the copy to the Mac; dgx still holds it, so its summary is no gap."""
    expected = transcript_cost()
    assert month_cost(transcript("local") + transcript("dgx"),
                      [src("local"), src("dgx", rolled(50.0))]) == expected


def test_a_rolled_day_with_no_transcript_anywhere_still_counts():
    expected = transcript_cost()
    other_day = rolled(50.0, day="2026-08-16")
    assert month_cost(transcript("local"), [src("local"), src("dgx", other_day)]) == expected + 50.0


# ── end to end: a local sandbox and the same one on a host ─────────────────

def _write_box_hook(root: Path, cost: float) -> None:
    d = root / BOX / "claude" / "cctrack"
    d.mkdir(parents=True, exist_ok=True)
    (d / "monthly-2026-08.json").write_text(json.dumps({"days": {OLD: {"cost": cost, "sessions": 1}}}))


@pytest.mark.real_remote_bundle
@pytest.mark.parametrize("remote_parse", ["1", "0"])
def test_report_counts_an_rsynced_sandbox_once(tmp_path, monkeypatch, remote_parse):
    from test_remote_parse import _fake_host, _fake_ssh
    env = _fake_host(tmp_path)
    _write_box_hook(Path(env["SANDY_HOME"]) / "sandboxes", 40.0)
    monkeypatch.setenv("PATH", f"{_fake_ssh(tmp_path, env)}:{os.environ['PATH']}")
    local_sandy = tmp_path / "local-sandy"
    _write_box_hook(local_sandy / "sandboxes", 40.0)
    monkeypatch.setenv("SANDY_HOME", str(local_sandy))
    monkeypatch.setenv("HOME", str(tmp_path / "local-home"))
    monkeypatch.setenv("CCTRACK_REMOTE_PARSE", remote_parse)
    monkeypatch.setenv("CCTRACK_NO_PROGRESS", "1")
    monkeypatch.setattr(cctrack, "CCTRACK_DIR", tmp_path / "local-home" / ".claude" / "cctrack")
    monkeypatch.setattr(cctrack, "is_hook_installed", lambda: True)
    monkeypatch.setattr(sys, "argv", ["cctrack", "--no-cache", "--remote", "dgx"])
    out = io.StringIO()
    with patch("sys.stdout", out):
        cctrack.main()
    line = next(l for l in out.getvalue().splitlines() if l.lstrip().startswith("2026-08"))
    # $40 for the sandbox (once, not $80) + $4.50 from the host's own ~/.claude/cctrack.
    assert "$  44.50" in line, out.getvalue()
