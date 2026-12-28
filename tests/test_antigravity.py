"""Antigravity (Google) conversation databases: decoding, discovery, pricing,
the report, the parse cache and --remote."""

import io
import json
import os
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

import cctrack

TODAY = datetime.now(timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0)


# ── building conversation databases ─────────────────────────────────────────

def _vi(n: int) -> bytes:
    out = b""
    while True:
        b, n = n & 0x7F, n >> 7
        if n:
            out += bytes([b | 0x80])
        else:
            return out + bytes([b])


def _v(num: int, v: int) -> bytes:
    return _vi(num << 3) + _vi(v)


def _b(num: int, b: bytes) -> bytes:
    return _vi(num << 3 | 2) + _vi(len(b)) + b


def gen_blob(inp=0, out=0, cw=0, cr=0, thinking=0, model=b"gemini-4-neon",
             display=b"Gemini 4 Neon (High)", steps=(0,), extra_usage=True) -> bytes:
    usage = _v(1, 7) + _v(2, inp) + _v(3, out) + _v(5, cr)
    if cw:
        usage += _v(4, cw)
    if extra_usage:
        usage += _v(6, 3) + _v(9, thinking) + _v(10, out - thinking)
    chat = _v(3, 1) + _b(4, usage) + _b(20, _b(1, b"x") + _b(2, b"y"))
    if model:
        chat += _b(19, model)
    if display:
        chat += _b(21, display)
    top = _b(4, b"some text") + _b(1, chat) + _v(10, 2)
    if steps:
        top += _b(2, b"".join(_vi(s) for s in steps))
    return top


def step_blob(when: datetime | None, finished: datetime | None = None) -> bytes:
    out = b""
    if when is not None:
        out += _b(1, _v(1, int(when.timestamp())) + _v(2, when.microsecond * 1000))
    if finished is not None:
        out += _b(7, _v(1, int(finished.timestamp())))
    return out


def make_db(path: Path, calls: list[dict], wal_writer: bool = False):
    """calls: dicts with gen_blob kwargs plus "at" (datetime, or None for an undated
    step). With wal_writer, returns an open connection whose writes sit in the WAL."""
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE `gen_metadata` (`idx` integer,`data` blob,`size` integer NOT NULL "
                "DEFAULT 0,PRIMARY KEY (`idx`))")
    con.execute("CREATE TABLE `steps` (`idx` integer,`step_type` integer NOT NULL DEFAULT 0,"
                "`metadata` blob,PRIMARY KEY (`idx`))")
    con.execute("CREATE TABLE trajectory_meta (k text)")
    con.commit()
    if wal_writer:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA wal_autocheckpoint=0")
    for i, c in enumerate(calls):
        c = dict(c)
        at = c.pop("at")
        steps = c.pop("steps", (2 * i,))
        con.execute("INSERT INTO gen_metadata (idx, data) VALUES (?, ?)", (i, gen_blob(steps=steps, **c)))
        for s in steps:
            con.execute("INSERT OR REPLACE INTO steps (idx, metadata) VALUES (?, ?)",
                        (s, step_blob(at)))
    con.commit()
    if wal_writer:
        return con
    con.close()
    return None


CALLS = [
    dict(at=TODAY, inp=2000, out=300, cr=0, thinking=100),
    dict(at=TODAY + timedelta(minutes=1), inp=500, out=200, cr=2300, thinking=50),
    dict(at=TODAY + timedelta(minutes=2)),                                   # zero usage
]


# ── decoding ─────────────────────────────────────────────────────────────────

def test_calls_decode_with_the_agy_field_layout(tmp_path):
    db = tmp_path / "conversations" / "conv-1.db"
    make_db(db, CALLS)
    r = cctrack._parse_antigravity_file(str(db), want_stats=True)
    ev = r["events"]
    assert len(ev) == 2                                     # the zero-usage call is skipped
    a, b = ev
    assert (a["input"], a["output"], a["cache_read"], a["cache_write"]) == (2000, 300, 0, 0)
    assert (b["input"], b["output"], b["cache_read"]) == (500, 200, 2300)
    assert b["_request_input"] == 2800
    assert a["model"] == "gemini-4-neon" and a["agent"] == "antigravity"
    assert a["session_id"] == "conv-1" and a["_request_id"] == "antigravity:conv-1:0"
    assert a["timestamp"] == TODAY.strftime("%Y-%m-%dT%H:%M:%S.000Z")
    assert a["_source_file"] == str(db)
    st = r["stats"]
    assert (st["lines"], st["records"], st["bad_lines"]) == (3, 2, 0)


def test_model_falls_back_to_the_display_label_then_unknown(tmp_path):
    db = tmp_path / "c.db"
    make_db(db, [dict(at=TODAY, inp=10, out=1, model=b""),
                 dict(at=TODAY, inp=10, out=1, model=b"", display=b"")])
    models = [e["model"] for e in cctrack._parse_antigravity_file(str(db))["events"]]
    assert models == ["Gemini 4 Neon (High)", "antigravity-unknown"]
    assert not cctrack.is_known_model(models[0])
    assert cctrack.get_rates(models[1])["family"] == "gemini-4-neon"     # Google fallback


def test_time_comes_from_any_step_and_undatable_usage_is_counted(tmp_path):
    db = tmp_path / "c.db"
    make_db(db, [dict(at=None, inp=10, out=1, steps=(0,)),
                 dict(at=TODAY, inp=20, out=1, steps=(5, 6))])
    con = sqlite3.connect(db)
    con.execute("UPDATE steps SET metadata=? WHERE idx=0", (step_blob(None, finished=TODAY),))
    con.execute("UPDATE steps SET metadata=? WHERE idx=5", (b"",))
    con.commit()
    con.close()
    r = cctrack._parse_antigravity_file(str(db), want_stats=True)
    assert [e["input"] for e in r["events"]] == [10, 20]    # finished_at; then step 6
    con = sqlite3.connect(db)
    con.execute("DELETE FROM steps")
    con.commit()
    con.close()
    r = cctrack._parse_antigravity_file(str(db), want_stats=True)
    assert r["events"] == [] and r["stats"]["bad_lines"] == 2


def test_garbage_blobs_and_unreadable_files(tmp_path):
    db = tmp_path / "c.db"
    make_db(db, [dict(at=TODAY, inp=10, out=1)])
    con = sqlite3.connect(db)
    con.execute("INSERT INTO gen_metadata (idx, data) VALUES (9, x'ffffffffffffffffffff')")
    con.commit()
    con.close()
    r = cctrack._parse_antigravity_file(str(db), want_stats=True)
    assert len(r["events"]) == 1 and r["stats"]["bad_lines"] == 1
    (tmp_path / "junk.db").write_bytes(b"not sqlite at all" * 100)
    assert cctrack._parse_antigravity_file(str(tmp_path / "junk.db")) is None
    assert cctrack._parse_antigravity_file(str(tmp_path / "missing.db")) is None


def test_live_wal_is_read_and_nothing_is_written(tmp_path):
    db = tmp_path / "conversations" / "live.db"
    writer = make_db(db, CALLS[:2], wal_writer=True)
    try:
        wal = Path(str(db) + "-wal")
        assert wal.stat().st_size > 0
        before = {p.name: (p.stat().st_size, p.stat().st_mtime_ns) for p in db.parent.iterdir()}
        events = cctrack._parse_antigravity_file(str(db))["events"]
        assert len(events) == 2                                     # rows only in the WAL
        after = {p.name: (p.stat().st_size, p.stat().st_mtime_ns) for p in db.parent.iterdir()}
        assert before == after
    finally:
        writer.close()


# ── discovery ────────────────────────────────────────────────────────────────

def _homes(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    sandy = tmp_path / "sandy"
    monkeypatch.setenv("SANDY_HOME", str(sandy))
    host_db = home / ".gemini" / "antigravity-cli" / "conversations" / "h1.db"
    box_db = (sandy / "sandboxes" / "agy-9d28e6d0" / "antigravity" / "gemini" / "antigravity-cli"
              / "conversations" / "s1.db")
    ide_db = home / ".gemini" / "antigravity" / "conversations" / "i1.db"
    for p in (host_db, box_db, ide_db):
        make_db(p, CALLS[:1])
    skills = home / ".gemini" / "antigravity-cli" / "builtin" / "skills" / "conversations"
    skills.mkdir(parents=True)
    (skills / "x.db").write_bytes(b"")
    (home / ".gemini" / "antigravity-cli" / "conversations" / "notes.txt").write_text("x")
    return home, sandy, host_db, box_db, ide_db


def test_discovery_covers_host_and_sandboxes(tmp_path, monkeypatch):
    home, sandy, host_db, box_db, ide_db = _homes(tmp_path, monkeypatch)
    found = cctrack.discover_antigravity_files()
    assert sorted(found) == sorted(map(str, (host_db, box_db, ide_db)))
    assert cctrack.sandbox_of(str(box_db)) == "agy-9d28e6d0"


def test_copies_of_a_conversation_count_once(tmp_path):
    a = tmp_path / "antigravity-cli" / "conversations" / "same.db"
    b = tmp_path / "antigravity-backup" / "conversations" / "same.db"
    make_db(a, CALLS)
    make_db(b, CALLS[:1])                                    # an older snapshot
    events = cctrack.parse_antigravity_events([str(a), str(b)])
    assert len(events) == 2


# ── pricing (Google's page, 2026-12-16) ──────────────────────────────────────

@pytest.mark.parametrize("model,day,inp,cached,out,write", [
    ("gemini-4-neon", "2026-12-16", 3.00, 0.15, 15.00, 3.00),
    ("gemini-4-neon", "2027-01-12", 3.00, 0.15, 15.00, 3.75),
    ("gemini-4-carbon", "2027-01-11", 4.00, 0.20, 20.00, 4.00),
    ("gemini-4-carbon", "2027-01-12", 4.00, 0.20, 20.00, 5.00),
    ("gemini-4-hydrogen", "2027-02-01", 1.50, 0.075, 7.50, 1.875),
    ("gemini-helium", "2027-01-11", 1.50, 0.075, 7.50, 1.50),
    ("gemini-helium", "2027-01-12", 1.50, 0.075, 7.50, 1.875),
    ("gemini-3.8-flash", "2026-12-31", 0.75, 0.075, 3.75, 0.75),
    ("gemini-3.8-flash", "2027-01-01", 1.50, 0.15, 7.50, 1.50),
    ("gemini-3.6-flash", "2026-12-16", 0.75, 0.075, 3.75, 0.75),
    ("gemini-3.5-flash-lite", "2026-12-16", 0.30, 0.03, 2.50, 0.30),
    ("gemini-3.1-flash-lite", "2026-12-16", 0.25, 0.025, 1.50, 0.25),
    ("gemini-3-flash-preview", "2026-12-16", 0.50, 0.05, 3.00, 0.50),
    ("gemini-2.5-flash-lite", "2026-12-16", 0.10, 0.01, 0.40, 0.10),
])
def test_gemini_rows(model, day, inp, cached, out, write):
    r = cctrack.get_rates(model, day)
    assert r["family"] == model and r["provider"] == "google"
    assert (r["input"], r["cache_read"], r["output"], r["cache_write"]) == (inp, cached, out, write)


def test_gemini_3_1_pro_long_prompts_and_unknown_neighbours():
    short = cctrack.get_rates("gemini-3.1-pro-preview", request_input=200_000)
    long_ = cctrack.get_rates("gemini-3.1-pro-preview-customtools", request_input=200_001)
    assert (short["input"], short["output"], short["cache_read"]) == (2.00, 12.00, 0.20)
    assert (long_["input"], long_["output"], long_["cache_read"]) == (4.00, 18.00, 0.40)
    for m in ("gemini-3.1-flash", "gemini-4-neon-lite", "gemini-4", "gemini-3.1-pro"):
        assert not cctrack.is_known_model(m), m
    assert cctrack.RATE_CARD_VERSION == "2026-12-28"


def test_the_surveyed_conversation_costs_what_google_charges():
    # One real 51-call Gemini 4 Neon conversation, summed (2026-12-15).
    cost = cctrack.calculate_cost("gemini-4-neon", 594_290, 108_479, 8_745_666, 0,
                                  date_str="2026-12-15")
    assert cost == pytest.approx(594_290 * 3e-6 + 108_479 * 15e-6 + 8_745_666 * 0.15e-6)
    assert round(cost, 2) == 4.72


# ── end to end ───────────────────────────────────────────────────────────────

def _run(argv, monkeypatch) -> str:
    out = io.StringIO()
    monkeypatch.setattr(sys, "argv", ["cctrack", *argv])
    monkeypatch.setenv("CCTRACK_NO_PROGRESS", "1")
    with patch("sys.stdout", out):
        cctrack.main()
    return out.getvalue()


def _expected_cost():
    return sum(cctrack.calculate_cost("gemini-4-neon", c["inp"], c["out"], c.get("cr", 0), 0,
                                      date_str=TODAY.strftime("%Y-%m-%d"))
               for c in CALLS if c.get("inp"))


def test_report_lists_antigravity_as_its_own_agent(tmp_path, monkeypatch):
    home, *_ = _homes(tmp_path, monkeypatch)
    for p in cctrack.discover_antigravity_files():
        os.remove(p)
    make_db(home / ".gemini" / "antigravity-cli" / "conversations" / "c.db", CALLS)
    text = _run(["--agent", "antigravity", "--no-cache"], monkeypatch)
    assert text.startswith("cctrack — Antigravity Cost Report")
    assert f"${_expected_cost():.2f}" in text
    assert "gemini-4-neon" in text and "?" not in text.split("Previous months")[0].split("Model:")[1][:30]


def test_sessions_json_and_coverage(tmp_path, monkeypatch):
    home, *_ = _homes(tmp_path, monkeypatch)
    doc = json.loads(_run(["--agent", "antigravity", "--json", "--no-cache"], monkeypatch))
    rows = doc["sessions"]
    assert {r["agent"] for r in rows} == {"antigravity"}
    assert {r["sandbox"] for r in rows} == {None, "agy-9d28e6d0"}
    cov = [c for c in doc["coverage"]["data_sources"] if c["agent"] == "antigravity"]
    assert sum(c["files"] for c in cov) == 3
    assert any(r["model"] == "gemini-4-neon" and r["provider"] == "google"
               for r in doc["rate_card"])


def test_cache_reuses_unchanged_conversations_and_notices_wal_writes(tmp_path, monkeypatch):
    db = tmp_path / "antigravity-cli" / "conversations" / "c.db"
    writer = make_db(db, CALLS[:1], wal_writer=True)
    old = (TODAY - timedelta(days=1)).timestamp()
    os.utime(db, (old, old))
    os.utime(str(db) + "-wal", (old, old))
    try:
        store = cctrack.open_cache()
        first = cctrack.parse_antigravity_events([str(db)], cache=store)
        store.close()
        store = cctrack.open_cache()
        again = cctrack.parse_antigravity_events([str(db)], cache=store)
        assert store.counts["hits"] == 1 and again == first
        store.close()
        writer.execute("INSERT INTO gen_metadata (idx, data) VALUES (5, ?)",
                       (gen_blob(inp=7, out=1, steps=(0,)),))
        writer.commit()
        store = cctrack.open_cache()
        later = cctrack.parse_antigravity_events([str(db)], cache=store)
        assert store.counts["hits"] == 0 and len(later) == 2
        store.close()
    finally:
        writer.close()


@pytest.mark.real_remote_bundle
def test_remote_host_parses_antigravity_there(tmp_path, monkeypatch):
    sys.path.insert(0, str(Path(__file__).parent))
    from test_remote_parse import _fake_host, _fake_ssh
    env = _fake_host(tmp_path)
    db = (Path(env["SANDY_HOME"]) / "sandboxes" / "box-1a2b3c4d" / "antigravity" / "gemini"
          / "antigravity-cli" / "conversations" / "r1.db")
    make_db(db, CALLS)
    old = (TODAY - timedelta(days=1)).timestamp()
    os.utime(db, (old, old))
    monkeypatch.setenv("PATH", f"{_fake_ssh(tmp_path, env)}:{os.environ['PATH']}")
    store = cctrack.open_cache()
    try:
        cctrack.fetch_remote_bundle("dgx", True, True, cache=store, want_antigravity=True)
        fs: dict = {}
        events = cctrack.parse_remote_antigravity_events("dgx", fs)
        assert len(events) == 2 and all(e["source"] == "dgx" for e in events)
        assert all(e["_source_file"] == f"dgx:{db}" for e in events)
        assert fs[f"dgx:{db}"]["records"] == 2
        store.flush() if hasattr(store, "flush") else None
    finally:
        store.close()
    cctrack._remote_bundle_cache.clear()
    store = cctrack.open_cache()
    try:
        cctrack.fetch_remote_bundle("dgx", True, True, cache=store, want_antigravity=True)
        again = cctrack.parse_remote_antigravity_events("dgx")
        assert sorted(e["_request_id"] for e in again) == sorted(e["_request_id"] for e in events)
        assert cctrack._remote_bundle_cache["dgx"]["cache_counts"]["reused"] >= 1
    finally:
        store.close()
    # Without the flag the host isn't asked, and a raw-stream fallback has none.
    cctrack._remote_bundle_cache.clear()
    cctrack.fetch_remote_bundle("dgx", True, True)
    assert cctrack.parse_remote_antigravity_events("dgx") == []


def test_explore_a_day_without_claude_code_has_no_hook_column(tmp_path, monkeypatch):
    home, *_ = _homes(tmp_path, monkeypatch)
    text = _run(["--agent", "antigravity", "--no-cache", "--explore", "today"], monkeypatch)
    assert "gemini-4-neon" in text and "Log $" in text
    assert "Hook $" not in text and "statusline" not in text
