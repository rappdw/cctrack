"""Tests for cctrack.py"""

import json
import os
import tempfile
from pathlib import Path

import cctrack


# ── Helpers ─────────────────────────────────────────────────────────────

def make_event(
    model="claude-sonnet-4-20250514",
    timestamp="2026-03-15T10:00:00Z",
    request_id="req_001",
    session_id="sess_001",
    input_tokens=1000,
    output_tokens=500,
    cache_read=200,
    cache_write=100,
    event_type="assistant",
    cwd="/home/user/myproject",
    git_branch="main",
):
    """Build a JSONL event dict."""
    return {
        "type": event_type,
        "sessionId": session_id,
        "requestId": request_id,
        "timestamp": timestamp,
        "cwd": cwd,
        "gitBranch": git_branch,
        "message": {
            "model": model,
            "role": "assistant",
            "usage": {
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "cache_read_input_tokens": cache_read,
                "cache_creation_input_tokens": cache_write,
            },
        },
    }


def write_jsonl(dir_path: str, filename: str, events: list[dict]) -> str:
    """Write events as JSONL to dir_path/filename, return full path."""
    path = os.path.join(dir_path, filename)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        for e in events:
            f.write(json.dumps(e) + "\n")
    return path


# ── Rate card tests ─────────────────────────────────────────────────────

def test_get_rates_opus_4_7():
    r = cctrack.get_rates("claude-opus-4-7-20260416")
    assert r["family"] == "claude-opus-4-7"
    assert r["input"] == 5.0
    assert r["output"] == 25.0
    assert r["cache_read"] == 0.50
    assert r["cache_write"] == 6.25


def test_get_rates_opus_4_6():
    r = cctrack.get_rates("claude-opus-4-6")
    assert r["family"] == "claude-opus-4-6"
    assert r["input"] == 5.0
    assert r["output"] == 25.0


def test_get_rates_opus_4_5():
    r = cctrack.get_rates("claude-opus-4-5-20250501")
    assert r["family"] == "claude-opus-4-5"
    assert r["input"] == 5.0


def test_get_rates_opus_4():
    """Opus 4 / 4.1 use the older, higher rate."""
    r = cctrack.get_rates("claude-opus-4-20250401")
    assert r["family"] == "claude-opus-4"
    assert r["input"] == 15.0
    assert r["output"] == 75.0


def test_get_rates_opus_4_1():
    r = cctrack.get_rates("claude-opus-4-1-20250501")
    assert r["family"] == "claude-opus-4-1"
    assert r["input"] == 15.0


def test_get_rates_sonnet():
    r = cctrack.get_rates("claude-sonnet-4-20250514")
    assert r["family"] == "claude-sonnet-4"
    assert r["input"] == 3.0
    assert r["output"] == 15.0


def test_get_rates_sonnet_4_6():
    """Sonnet 4.6 has its own row (a minor version never inherits a price)."""
    r = cctrack.get_rates("claude-sonnet-4-6-20260301")
    assert r["family"] == "claude-sonnet-4-6"
    assert r["input"] == 3.0


def test_get_rates_sonnet_3_7():
    """Retired Sonnet 3.7 keeps its own row for historical usage."""
    r = cctrack.get_rates("claude-sonnet-3-7-20250219")
    assert r["family"] == "claude-sonnet-3-7"
    assert r["input"] == 3.0


def test_get_rates_haiku_4_5():
    r = cctrack.get_rates("claude-haiku-4-5-20251001")
    assert r["family"] == "claude-haiku-4-5"
    assert r["input"] == 1.0
    assert r["output"] == 5.0


def test_get_rates_haiku_3_5():
    r = cctrack.get_rates("claude-haiku-3-5-20241022")
    assert r["family"] == "claude-haiku-3-5"
    assert r["input"] == 0.80
    assert r["output"] == 4.0


def test_get_rates_haiku_3():
    r = cctrack.get_rates("claude-haiku-3-20240307")
    assert r["family"] == "claude-haiku-3"
    assert r["input"] == 0.25
    assert r["output"] == 1.25


def test_get_rates_opus_5():
    """Opus 5 must NOT fall through to the legacy claude-opus-4 15/75 entry."""
    r = cctrack.get_rates("claude-opus-5")
    assert r["family"] == "claude-opus-5"
    assert r["input"] == 5.0
    assert r["output"] == 25.0
    assert r["cache_read"] == 0.50
    assert r["cache_write"] == 6.25
    assert r["cache_write_1h"] == 10.0


def test_get_rates_fable_and_mythos():
    for m in ("claude-fable-5", "claude-mythos-5", "claude-mythos-preview"):
        r = cctrack.get_rates(m)
        assert r["input"] == 10.0, m
        assert r["output"] == 50.0, m
        assert r["cache_read"] == 1.00, m
        assert r["cache_write_1h"] == 20.0, m


def test_get_rates_sonnet_5_launch_price_is_permanent():
    """Sonnet 5's $2/$10 launch price became standard — the scheduled Sep 1
    2026 rise to $3/$15 was cancelled. Same price on every date."""
    for d in ("2026-08-31", "2026-09-01", "2026-10-12", None):
        r = cctrack.get_rates("claude-sonnet-5", d)
        assert r["input"] == 2.0 and r["output"] == 10.0
        assert r["cache_read"] == 0.20 and r["cache_write_1h"] == 4.0


def test_intro_pricing_mechanism(monkeypatch):
    """The generic intro-pricing mechanism applies on/before `until` only."""
    row = {"family": "claude-test-9", "tier": "sonnet", "input": 3.0, "output": 15.0,
           "cache_read": 0.3, "cache_write": 3.75, "cache_write_1h": 6.0,
           "intro": {"until": "2026-08-31", "input": 2.0, "output": 10.0}}
    monkeypatch.setattr(cctrack, "RATES", [row] + cctrack.RATES)
    assert cctrack.get_rates("claude-test-9", "2026-08-31")["input"] == 2.0
    assert cctrack.get_rates("claude-test-9", "2026-09-01")["input"] == 3.0
    # No date given → standard rates (never silently apply a past promo).
    assert cctrack.get_rates("claude-test-9")["input"] == 3.0
    assert abs(cctrack.calculate_cost("claude-test-9", 1_000_000, 0, 0, 0,
                                      date_str="2026-07-28") - 2.0) < 1e-9


def test_intro_pricing_does_not_leak_to_other_families():
    assert cctrack.get_rates("claude-sonnet-4-6", "2026-08-01")["input"] == 3.0
    assert cctrack.get_rates("claude-opus-5", "2026-08-01")["input"] == 5.0


def test_new_minor_versions_never_inherit_a_price():
    """claude-opus-5-5 once silently inherited Opus 5's price. Each minor
    version must have its own row; an unlisted one is flagged unknown."""
    r = cctrack.get_rates("claude-opus-5-5")
    assert r["family"] == "claude-opus-5-5"
    assert (r["input"], r["output"], r["cache_read"]) == (4.0, 20.0, 0.20)
    assert cctrack.get_rates("claude-fable-5-1")["cache_read"] == 0.25
    assert cctrack.get_rates("claude-sonnet-5-5")["cache_read"] == 0.10
    assert not cctrack.is_known_model("claude-opus-5-7")      # hypothetical future
    assert not cctrack.is_known_model("claude-haiku-4-9")
    # dated snapshots still belong to their family
    assert cctrack.get_rates("claude-opus-4-20250514")["family"] == "claude-opus-4"


def test_fable_5_2_and_gpt_6_1_terra_rows():
    """Official prices, 2026-11-16 (Anthropic and OpenAI pricing pages)."""
    for m in ("claude-fable-5-2", "claude-mythos-5-2"):
        r = cctrack.get_rates(m)
        assert r["family"] == m and cctrack.is_known_model(m)
        assert (r["input"], r["cache_write"], r["cache_write_1h"], r["cache_read"], r["output"]) \
            == (8.0, 10.0, 16.0, 0.20, 40.0)
        assert "long_context" not in r
        fast = cctrack.get_rates(m, service_tier="fast")
        assert (fast["input"], fast["output"]) == (16.0, 80.0)
    # Fable 5.2 must not fall back to Sonnet, nor 5.1's or 5's prices.
    assert cctrack.get_rates("claude-fable-5-1")["input"] == 10.0
    t = cctrack.get_rates("gpt-6.1-terra")
    assert (t["input"], t["cache_read"], t["output"], t["cache_write"]) == (1.0, 0.05, 5.0, 1.25)
    lc = cctrack.get_rates("gpt-6.1-terra", request_input=300_000)
    assert (lc["input"], lc["cache_read"], lc["output"], lc["cache_write"]) == (2.0, 0.10, 7.5, 2.5)
    assert cctrack.get_rates("gpt-6.1-terra", service_tier="fast")["output"] == 10.0
    assert cctrack.get_rates("gpt-6.1-terra", service_tier="flex")["output"] == 2.5
    # Not on OpenAI's price list: stay flagged rather than guessed.
    assert not cctrack.is_known_model("codex-auto-review")
    assert not cctrack.is_known_model("gpt-daybreak-blue-latest")


def test_haiku_5_5_prompt_length_tier():
    """Haiku 5.5 requests whose prompt (input + cache reads + writes) exceeds
    100K tokens bill at the higher tier."""
    small = cctrack.get_rates("claude-haiku-5-5", request_input=100_000)
    big = cctrack.get_rates("claude-haiku-5-5", request_input=100_001)
    assert (small["input"], small["cache_read"], small["output"]) == (0.10, 0.01, 0.50)
    assert (big["input"], big["cache_read"], big["output"]) == (0.50, 0.05, 2.50)


def test_claude_event_request_input_counts_cache():
    """Prompt length for the tier includes cache reads and writes."""
    import json as _j
    ev = make_event(model="claude-haiku-5-5", input_tokens=1_000,
                    output_tokens=10, cache_read=95_000, cache_write=5_000)
    [e] = cctrack.parse_lines([_j.dumps(ev)])
    assert e["_request_input"] == 101_000
    daily, _ = cctrack.aggregate([e])
    expected = (1_000 * 0.50 + 10 * 2.50 + 95_000 * 0.05 + 5_000 * 0.625) / 1e6
    assert abs(daily["2026-03-15"]["cost"] - expected) < 1e-12


def test_every_rate_entry_has_an_energy_tier():
    for r in cctrack.RATES:
        assert r["tier"] in cctrack.ENERGY_WH_PER_MTOK, r["family"]


def test_get_rates_unknown_falls_back_to_sonnet():
    r = cctrack.get_rates("claude-mystery-99")
    assert r["family"] == "claude-sonnet-4"


def test_get_rates_empty_string():
    r = cctrack.get_rates("")
    assert r["family"] == "claude-sonnet-4"


# ── Cost calculation tests ──────────────────────────────────────────────

def test_calculate_cost_sonnet():
    # 1M input tokens at $3/M = $3.00
    cost = cctrack.calculate_cost("claude-sonnet-4", 1_000_000, 0, 0, 0)
    assert abs(cost - 3.0) < 0.001


def test_calculate_cost_opus_4_output():
    # Opus 4: 1M output tokens at $75/M = $75.00
    cost = cctrack.calculate_cost("claude-opus-4-20250401", 0, 1_000_000, 0, 0)
    assert abs(cost - 75.0) < 0.001


def test_calculate_cost_opus_4_6_output():
    # Opus 4.6: 1M output tokens at $25/M = $25.00
    cost = cctrack.calculate_cost("claude-opus-4-6", 0, 1_000_000, 0, 0)
    assert abs(cost - 25.0) < 0.001


def test_calculate_cost_mixed():
    # Sonnet: 500k input ($1.50) + 100k output ($1.50) + 200k cache_read ($0.06) + 50k cache_write ($0.1875)
    cost = cctrack.calculate_cost("claude-sonnet-4", 500_000, 100_000, 200_000, 50_000)
    expected = 1.50 + 1.50 + 0.06 + 0.1875
    assert abs(cost - expected) < 0.001


def test_calculate_cost_zero_tokens():
    cost = cctrack.calculate_cost("claude-sonnet-4", 0, 0, 0, 0)
    assert cost == 0.0


def test_calculate_cost_1h_cache_write():
    # Opus 4.7: 1M 1h-cache-write tokens at $10/M = $10.00 (2× input rate)
    cost = cctrack.calculate_cost("claude-opus-4-7", 0, 0, 0, 0, 1_000_000)
    assert abs(cost - 10.0) < 0.001


def test_calculate_cost_1h_vs_5m_cache_write_differ():
    # Same 1M tokens priced differently depending on TTL.
    cost_5m = cctrack.calculate_cost("claude-opus-4-7", 0, 0, 0, 1_000_000, 0)
    cost_1h = cctrack.calculate_cost("claude-opus-4-7", 0, 0, 0, 0, 1_000_000)
    assert abs(cost_5m - 6.25) < 0.001
    assert abs(cost_1h - 10.0) < 0.001


def test_get_rates_include_1h_cache_write():
    # Every family exposes cache_write_1h; Anthropic prices it at 2× input
    # (OpenAI and Google have a single cache-write tier, so their rows carry one price).
    for r in cctrack.RATES:
        assert "cache_write_1h" in r
        if r.get("provider") == "anthropic":
            assert abs(r["cache_write_1h"] - 2.0 * r["input"]) < 0.001


def test_parse_lines_extracts_1h_cache_split():
    # Nested cache_creation.ephemeral_{5m,1h}_input_tokens should be picked up.
    event = make_event()
    event["message"]["usage"]["cache_creation_input_tokens"] = 1000
    event["message"]["usage"]["cache_creation"] = {
        "ephemeral_5m_input_tokens": 300,
        "ephemeral_1h_input_tokens": 700,
    }
    events = cctrack.parse_lines([json.dumps(event)])
    assert len(events) == 1
    assert events[0]["cache_write"] == 300
    assert events[0]["cache_write_1h"] == 700


def test_parse_lines_flat_cache_creation_treated_as_5m():
    # Legacy logs without the nested object treat the flat field as 5m.
    event = make_event(cache_write=1000)
    events = cctrack.parse_lines([json.dumps(event)])
    assert len(events) == 1
    assert events[0]["cache_write"] == 1000
    assert events[0]["cache_write_1h"] == 0


def test_aggregate_1h_cache_cost():
    # 1M 1h-cache-write tokens on opus-4-7 → $10 via aggregation.
    events = [
        {"model": "claude-opus-4-7", "timestamp": "2026-03-15T10:00:00Z",
         "input": 0, "output": 0, "cache_read": 0,
         "cache_write": 0, "cache_write_1h": 1_000_000},
    ]
    daily, monthly = cctrack.aggregate(events)
    assert abs(daily["2026-03-15"]["cost"] - 10.0) < 0.001
    assert daily["2026-03-15"]["cache_write_1h"] == 1_000_000


# ── Energy estimation tests ────────────────────────────────────────────

def test_energy_matches_published_per_prompt_anchor():
    """A 1,000-in / 300-out Sonnet-tier prompt should land near the published
    full-stack figures (~0.24-0.34 Wh/query) the model is calibrated against."""
    wh = cctrack.estimate_energy_wh("claude-sonnet-5", 1000, 300, 0, 0)
    assert 0.2 < wh < 0.4


def test_energy_scales_with_model_tier():
    args = (1000, 300, 0, 0)
    haiku = cctrack.estimate_energy_wh("claude-haiku-4-5", *args)
    sonnet = cctrack.estimate_energy_wh("claude-sonnet-5", *args)
    opus = cctrack.estimate_energy_wh("claude-opus-5", *args)
    fable = cctrack.estimate_energy_wh("claude-fable-5", *args)
    assert haiku < sonnet < opus < fable


def test_energy_output_tokens_dominate():
    """Decode is far more energy-intensive per token than prefill."""
    out = cctrack.estimate_energy_wh("claude-opus-5", 0, 1000, 0, 0)
    inp = cctrack.estimate_energy_wh("claude-opus-5", 1000, 0, 0, 0)
    assert out > inp * 10


def test_energy_cache_read_is_cheap():
    read = cctrack.estimate_energy_wh("claude-opus-5", 0, 0, 1000, 0)
    inp = cctrack.estimate_energy_wh("claude-opus-5", 1000, 0, 0, 0)
    assert abs(read - inp * 0.1) < 1e-9


def test_energy_cache_write_ttl_does_not_change_energy():
    """A 1-hour cache write costs more money but the same compute — only the
    storage duration differs, so the energy estimate must be identical."""
    five_min = cctrack.estimate_energy_wh("claude-opus-5", 0, 0, 0, 100_000, 0)
    one_hour = cctrack.estimate_energy_wh("claude-opus-5", 0, 0, 0, 0, 100_000)
    assert abs(five_min - one_hour) < 1e-9


def test_energy_unknown_model_uses_default_tier():
    unknown = cctrack.estimate_energy_wh("claude-brandnew-9", 1000, 300, 0, 0)
    sonnet = cctrack.estimate_energy_wh("claude-sonnet-5", 1000, 300, 0, 0)
    assert abs(unknown - sonnet) < 1e-9


def test_energy_scale_env_var(monkeypatch):
    base = cctrack.estimate_energy_wh("claude-opus-5", 0, 1000, 0, 0)
    monkeypatch.setenv("CCTRACK_ENERGY_SCALE", "2.5")
    assert abs(cctrack.estimate_energy_wh("claude-opus-5", 0, 1000, 0, 0) - base * 2.5) < 1e-9
    monkeypatch.setenv("CCTRACK_ENERGY_SCALE", "not-a-number")
    assert abs(cctrack.estimate_energy_wh("claude-opus-5", 0, 1000, 0, 0) - base) < 1e-9


def test_format_energy_units():
    assert cctrack.format_energy(12.3) == "12.3 Wh"
    assert cctrack.format_energy(2500) == "2.50 kWh"


def test_aggregate_accumulates_energy():
    events = [
        {"model": "claude-opus-5", "timestamp": "2026-07-15T10:00:00Z",
         "input": 0, "output": 1_000_000, "cache_read": 0,
         "cache_write": 0, "cache_write_1h": 0},
    ]
    daily, monthly = cctrack.aggregate(events)
    # 1M output tokens at the opus tier = 2000 Wh.
    assert abs(daily["2026-07-15"]["energy_wh"] - 2000.0) < 0.001
    assert abs(monthly["2026-07"]["energy_wh"] - 2000.0) < 0.001


# ── File discovery tests ───────────────────────────────────────────────

def test_discover_files_finds_jsonl():
    with tempfile.TemporaryDirectory() as d:
        write_jsonl(d, "project1/sess1.jsonl", [make_event()])
        write_jsonl(d, "project1/sess2.jsonl", [make_event()])
        write_jsonl(d, "project2/sess3.jsonl", [make_event()])

        files = cctrack.discover_files([d])
        assert len(files) == 3
        assert all(f.endswith(".jsonl") for f in files)


def test_discover_files_skips_nonexistent():
    files = cctrack.discover_files(["/nonexistent/path/that/doesnt/exist"])
    assert files == []


def test_discover_files_ignores_non_jsonl():
    with tempfile.TemporaryDirectory() as d:
        write_jsonl(d, "project/sess.jsonl", [make_event()])
        Path(os.path.join(d, "project", "readme.txt")).write_text("hello")

        files = cctrack.discover_files([d])
        assert len(files) == 1


def test_discover_files_multiple_dirs():
    with tempfile.TemporaryDirectory() as d1, tempfile.TemporaryDirectory() as d2:
        write_jsonl(d1, "a.jsonl", [make_event()])
        write_jsonl(d2, "b.jsonl", [make_event()])

        files = cctrack.discover_files([d1, d2])
        assert len(files) == 2


def test_discover_files_nested_subagents():
    with tempfile.TemporaryDirectory() as d:
        write_jsonl(d, "project/sess-uuid/subagents/agent-abc.jsonl", [make_event()])
        files = cctrack.discover_files([d])
        assert len(files) == 1


# ── Parsing tests ──────────────────────────────────────────────────────

def test_parse_basic_event():
    with tempfile.TemporaryDirectory() as d:
        path = write_jsonl(d, "s.jsonl", [
            make_event(input_tokens=1000, output_tokens=500),
        ])
        events = cctrack.parse_events([path])
        assert len(events) == 1
        assert events[0]["input"] == 1000
        assert events[0]["output"] == 500


def test_parse_skips_non_assistant():
    with tempfile.TemporaryDirectory() as d:
        path = write_jsonl(d, "s.jsonl", [
            make_event(event_type="user"),
            make_event(event_type="assistant"),
        ])
        events = cctrack.parse_events([path])
        assert len(events) == 1


def test_parse_skips_zero_usage():
    with tempfile.TemporaryDirectory() as d:
        path = write_jsonl(d, "s.jsonl", [
            make_event(input_tokens=0, output_tokens=0, cache_read=0, cache_write=0),
            make_event(input_tokens=100, output_tokens=0, cache_read=0, cache_write=0),
        ])
        events = cctrack.parse_events([path])
        assert len(events) == 1


def test_parse_dedup_by_request_id():
    """Last event with same request_id wins."""
    with tempfile.TemporaryDirectory() as d:
        path = write_jsonl(d, "s.jsonl", [
            make_event(request_id="req_1", input_tokens=100),
            make_event(request_id="req_1", input_tokens=200),  # should win
            make_event(request_id="req_2", input_tokens=300),
        ])
        events = cctrack.parse_events([path])
        assert len(events) == 2
        by_input = {e["input"]: e for e in events}
        assert 200 in by_input  # deduped: second req_1 wins
        assert 300 in by_input


def test_parse_dedup_across_files_resumed_session():
    """A resumed session repeats earlier events (same requestId) in a NEW file —
    they must not be double counted."""
    with tempfile.TemporaryDirectory() as d:
        original = [
            make_event(request_id="req_1", input_tokens=100),
            make_event(request_id="req_2", input_tokens=200),
        ]
        # Resume: new session file replays req_1/req_2 and adds req_3.
        resumed = original + [make_event(request_id="req_3", input_tokens=300)]
        p1 = write_jsonl(d, "sess-original.jsonl", original)
        p2 = write_jsonl(d, "sess-resumed.jsonl", resumed)
        events = cctrack.parse_events([p1, p2])
        assert len(events) == 3
        assert sum(e["input"] for e in events) == 600


def test_parse_no_request_id_not_deduped():
    """Events without request_id are all kept."""
    with tempfile.TemporaryDirectory() as d:
        path = write_jsonl(d, "s.jsonl", [
            make_event(request_id="", input_tokens=100),
            make_event(request_id="", input_tokens=200),
        ])
        events = cctrack.parse_events([path])
        assert len(events) == 2


def test_parse_malformed_jsonl():
    """Malformed lines are skipped without crashing."""
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "s.jsonl")
        with open(path, "w") as f:
            f.write("not json at all\n")
            f.write('{"type": "assistant", "broken json\n')
            f.write(json.dumps(make_event(input_tokens=42)) + "\n")

        events = cctrack.parse_events([path])
        assert len(events) == 1
        assert events[0]["input"] == 42


def test_parse_empty_file():
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "empty.jsonl")
        Path(path).write_text("")
        events = cctrack.parse_events([path])
        assert events == []


# ── parse_lines tests (shared between local and remote) ────────────────

def test_parse_lines_basic():
    lines = [json.dumps(make_event(input_tokens=500))]
    events = cctrack.parse_lines(lines)
    assert len(events) == 1
    assert events[0]["input"] == 500


def test_parse_lines_dedup():
    lines = [
        json.dumps(make_event(request_id="r1", input_tokens=100)),
        json.dumps(make_event(request_id="r1", input_tokens=200)),
    ]
    events = cctrack.parse_lines(lines)
    assert len(events) == 1
    assert events[0]["input"] == 200


# ── Remote support tests ──────────────────────────────────────────────

def test_parse_remote_events_dedups_across_files():
    """Same requestId in two of a host's files (resumed session) counts once."""
    from unittest.mock import patch

    file1 = json.dumps(make_event(request_id="req_1", input_tokens=100))
    file2 = json.dumps(make_event(request_id="req_1", input_tokens=100))
    file3 = json.dumps(make_event(request_id="req_2", input_tokens=300))
    raw = (f"___CCTRACK_FILE_SEP___\n{file1}\n___CCTRACK_FILE_SEP___\n{file2}\n"
           f"___CCTRACK_FILE_SEP___\n{file3}\n")

    with patch("cctrack.fetch_remote_jsonl", return_value=raw):
        events = cctrack.parse_remote_events("fakehost")
    assert len(events) == 2


def test_parse_remote_events_empty():
    from unittest.mock import patch

    with patch("cctrack.fetch_remote_jsonl", return_value=""):
        events = cctrack.parse_remote_events("fakehost")
    assert events == []


def test_fetch_remote_jsonl_timeout():
    from unittest.mock import patch

    with patch("subprocess.run", side_effect=cctrack.subprocess.TimeoutExpired("ssh", 60)):
        result = cctrack.fetch_remote_jsonl("fakehost")
    assert result == ""


def test_fetch_remote_jsonl_ssh_failure():
    from unittest.mock import patch, MagicMock

    mock_result = MagicMock()
    mock_result.returncode = 255
    mock_result.stdout = ""
    mock_result.stderr = "Connection refused"

    with patch("subprocess.run", return_value=mock_result):
        result = cctrack.fetch_remote_jsonl("fakehost")
    assert result == ""


def test_parse_blank_lines():
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "s.jsonl")
        with open(path, "w") as f:
            f.write("\n\n")
            f.write(json.dumps(make_event()) + "\n")
            f.write("\n")

        events = cctrack.parse_events([path])
        assert len(events) == 1


def test_parse_inaccessible_file():
    """Inaccessible files are skipped without crashing."""
    events = cctrack.parse_events(["/nonexistent/file.jsonl"])
    assert events == []


# ── Aggregation tests ──────────────────────────────────────────────────

def test_aggregate_single_day():
    events = [
        {"model": "claude-sonnet-4", "timestamp": "2026-03-15T10:00:00Z",
         "input": 1000, "output": 500, "cache_read": 0, "cache_write": 0},
        {"model": "claude-sonnet-4", "timestamp": "2026-03-15T14:00:00Z",
         "input": 2000, "output": 1000, "cache_read": 0, "cache_write": 0},
    ]
    daily, monthly = cctrack.aggregate(events)
    assert "2026-03-15" in daily
    d = daily["2026-03-15"]
    assert d["input"] == 3000
    assert d["output"] == 1500
    assert cctrack.total_tokens(d) == 4500
    assert "2026-03" in monthly
    assert cctrack.total_tokens(monthly["2026-03"]) == 4500


def test_aggregate_multiple_days():
    events = [
        {"model": "claude-sonnet-4", "timestamp": "2026-03-15T10:00:00Z",
         "input": 1000, "output": 0, "cache_read": 0, "cache_write": 0},
        {"model": "claude-sonnet-4", "timestamp": "2026-03-16T10:00:00Z",
         "input": 2000, "output": 0, "cache_read": 0, "cache_write": 0},
    ]
    daily, monthly = cctrack.aggregate(events)
    assert len(daily) == 2
    assert daily["2026-03-15"]["input"] == 1000
    assert daily["2026-03-16"]["input"] == 2000
    assert monthly["2026-03"]["input"] == 3000


def test_aggregate_multiple_months():
    events = [
        {"model": "claude-sonnet-4", "timestamp": "2026-02-15T10:00:00Z",
         "input": 1000, "output": 0, "cache_read": 0, "cache_write": 0},
        {"model": "claude-sonnet-4", "timestamp": "2026-03-15T10:00:00Z",
         "input": 2000, "output": 0, "cache_read": 0, "cache_write": 0},
    ]
    daily, monthly = cctrack.aggregate(events)
    assert "2026-02" in monthly
    assert "2026-03" in monthly


def test_aggregate_cost_calculation():
    """Verify cost flows through correctly."""
    events = [
        {"model": "claude-sonnet-4", "timestamp": "2026-03-15T10:00:00Z",
         "input": 1_000_000, "output": 0, "cache_read": 0, "cache_write": 0},
    ]
    daily, monthly = cctrack.aggregate(events)
    # 1M input tokens at $3/M
    assert abs(daily["2026-03-15"]["cost"] - 3.0) < 0.001


def test_aggregate_empty_events():
    daily, monthly = cctrack.aggregate([])
    assert daily == {}
    assert monthly == {}


def test_aggregate_skips_empty_timestamp():
    events = [
        {"model": "claude-sonnet-4", "timestamp": "",
         "input": 1000, "output": 0, "cache_read": 0, "cache_write": 0},
    ]
    daily, monthly = cctrack.aggregate(events)
    assert daily == {}


def test_aggregate_skips_bad_timestamp():
    events = [
        {"model": "claude-sonnet-4", "timestamp": "not-a-date",
         "input": 1000, "output": 0, "cache_read": 0, "cache_write": 0},
    ]
    daily, monthly = cctrack.aggregate(events)
    assert daily == {}


# ── Output tests ───────────────────────────────────────────────────────

def test_format_tokens():
    assert cctrack.format_tokens(0) == "0"
    assert cctrack.format_tokens(1234) == "1,234"
    assert cctrack.format_tokens(1_234_567) == "1,234,567"


def test_print_report_empty(capsys):
    cctrack.print_report({}, {})
    out = capsys.readouterr().out
    assert "no log data found" in out


def make_bucket(input=0, output=0, cache_read=0, cache_write=0, cost=0.0):
    return {"input": input, "output": output, "cache_read": cache_read, "cache_write": cache_write, "cost": cost}


def test_print_report_with_data(capsys):
    """Use a date in the current month so it appears in the daily breakdown."""
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    date_str = now.strftime("%Y-%m-%d")
    month_str = now.strftime("%Y-%m")

    daily = {date_str: make_bucket(input=3000, output=2000, cost=1.50)}
    monthly = {month_str: make_bucket(input=3000, output=2000, cost=1.50)}
    cctrack.print_report(daily, monthly)
    out = capsys.readouterr().out
    assert "Claude Code Cost Report" in out
    assert date_str in out
    assert "1.50" in out
    assert "3,000" in out   # input tokens shown
    assert "2,000" in out   # output tokens shown


def test_print_report_month_to_date(capsys):
    """Current month shows MTD stats including avg/day and projected."""
    from unittest.mock import patch
    from datetime import datetime, timezone

    fake_now = datetime(2026, 3, 20, 12, 0, 0, tzinfo=timezone.utc)
    daily = {
        "2026-03-18": make_bucket(input=500, output=500, cost=3.00),
        "2026-03-19": make_bucket(input=1000, output=1000, cost=6.00),
        "2026-03-20": make_bucket(input=750, output=750, cost=4.50),
    }
    monthly = {"2026-03": make_bucket(input=2250, output=2250, cost=13.50)}

    with patch("cctrack.datetime") as mock_dt:
        mock_dt.now.return_value = fake_now
        mock_dt.fromisoformat = datetime.fromisoformat
        mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
        cctrack.print_report(daily, monthly)

    out = capsys.readouterr().out
    assert "month to date" in out
    assert "day 20" in out
    assert "3 active" in out
    assert "Input tokens:" in out
    assert "Output tokens:" in out
    assert "Avg/day" in out
    assert "$4.50" in out  # 13.50 / 3 days
    assert "Projected" in out


def test_print_report_previous_months(capsys):
    """Previous months appear in the report with day counts."""
    from unittest.mock import patch
    from datetime import datetime, timezone

    fake_now = datetime(2026, 3, 20, 12, 0, 0, tzinfo=timezone.utc)
    daily = {
        "2026-03-20": make_bucket(input=1000, cost=3.00),
        "2026-02-10": make_bucket(input=2000, cost=6.00),
        "2026-02-11": make_bucket(input=3000, cost=9.00),
    }
    monthly = {
        "2026-03": make_bucket(input=1000, cost=3.00),
        "2026-02": make_bucket(input=5000, cost=15.00),
    }

    with patch("cctrack.datetime") as mock_dt:
        mock_dt.now.return_value = fake_now
        mock_dt.fromisoformat = datetime.fromisoformat
        mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
        cctrack.print_report(daily, monthly)

    out = capsys.readouterr().out
    assert "Previous months:" in out
    assert "2026-02" in out
    assert "2d" in out
    assert "15.00" in out


def test_print_report_days_limit(capsys):
    from unittest.mock import patch
    from datetime import datetime, timezone

    fake_now = datetime(2026, 3, 20, 12, 0, 0, tzinfo=timezone.utc)
    daily = {
        "2026-03-15": make_bucket(input=1000, cost=0.50),
        "2026-03-14": make_bucket(input=2000, cost=1.00),
        "2026-03-13": make_bucket(input=3000, cost=1.50),
    }
    monthly = {"2026-03": make_bucket(input=6000, cost=3.00)}

    with patch("cctrack.datetime") as mock_dt:
        mock_dt.now.return_value = fake_now
        mock_dt.fromisoformat = datetime.fromisoformat
        mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
        cctrack.print_report(daily, monthly, days=2)

    out = capsys.readouterr().out
    assert "2026-03-15" in out
    assert "2026-03-14" in out
    assert "2026-03-13" not in out


# ── End-to-end test ────────────────────────────────────────────────────

def test_end_to_end():
    """Full pipeline: write JSONL → parse → aggregate → verify numbers."""
    with tempfile.TemporaryDirectory() as d:
        events = [
            make_event(
                model="claude-opus-4-6",
                timestamp="2026-03-15T10:00:00Z",
                request_id="req_1",
                input_tokens=100_000,
                output_tokens=50_000,
                cache_read=10_000,
                cache_write=5_000,
            ),
            make_event(
                model="claude-sonnet-4-20250514",
                timestamp="2026-03-15T12:00:00Z",
                request_id="req_2",
                input_tokens=200_000,
                output_tokens=100_000,
                cache_read=20_000,
                cache_write=10_000,
            ),
            # This is a dupe of req_1 with higher tokens — should replace
            make_event(
                model="claude-opus-4-6",
                timestamp="2026-03-15T10:05:00Z",
                request_id="req_1",
                input_tokens=150_000,
                output_tokens=60_000,
                cache_read=15_000,
                cache_write=8_000,
            ),
        ]
        write_jsonl(d, "project/sess.jsonl", events)

        files = cctrack.discover_files([d])
        parsed = cctrack.parse_events(files)

        # 2 events after dedup (req_1 deduped, req_2 kept)
        assert len(parsed) == 2

        daily, monthly = cctrack.aggregate(parsed)
        assert "2026-03-15" in daily

        d = daily["2026-03-15"]
        # req_1 (deduped, second version): input=150k, output=60k, cr=15k, cw=8k
        # req_2: input=200k, output=100k, cr=20k, cw=10k
        assert d["input"] == 150_000 + 200_000
        assert d["output"] == 60_000 + 100_000
        assert d["cache_read"] == 15_000 + 20_000
        assert d["cache_write"] == 8_000 + 10_000
        assert cctrack.total_tokens(d) == 233_000 + 330_000

        # req_1 cost (opus 4.6): 150k/1M*5 + 60k/1M*25 + 15k/1M*0.5 + 8k/1M*6.25
        opus_cost = 0.15 * 5 + 0.06 * 25 + 0.015 * 0.5 + 0.008 * 6.25
        # req_2 has 230K prompt tokens including caches: the entire request
        # uses Sonnet 4's >200K input/context prices.
        sonnet_cost = 0.2 * 6 + 0.1 * 22.5 + 0.02 * 0.6 + 0.01 * 7.5

        expected_cost = opus_cost + sonnet_cost
        assert abs(daily["2026-03-15"]["cost"] - expected_cost) < 0.001


# ── Attribution: project / session / source on parsed events ────────────

def test_parse_lines_captures_project_and_session():
    lines = [json.dumps(make_event(cwd="/home/user/webapp", session_id="s1"))]
    events = cctrack.parse_lines(lines)
    assert events[0]["project"] == "webapp"
    assert events[0]["cwd"] == "/home/user/webapp"
    assert events[0]["session_id"] == "s1"
    assert events[0]["source"] == "local"
    assert events[0]["git_branch"] == "main"


def test_parse_lines_source_label():
    lines = [json.dumps(make_event())]
    events = cctrack.parse_lines(lines, source="dgx")
    assert events[0]["source"] == "dgx"


def test_parse_lines_missing_cwd_is_unknown_project():
    e = make_event()
    del e["cwd"]
    events = cctrack.parse_lines([json.dumps(e)])
    assert events[0]["project"] == "(unknown)"


def test_project_name_helper():
    assert cctrack._project_name("/a/b/cctrack") == "cctrack"
    assert cctrack._project_name("") == "(unknown)"


# ── Date resolution for --explore ───────────────────────────────────────

def test_resolve_date_explicit():
    assert cctrack.resolve_date("2026-08-03") == "2026-08-03"


def test_resolve_date_keywords():
    from unittest.mock import patch
    from datetime import datetime, timezone
    fake = datetime(2026, 8, 4, 12, 0, 0, tzinfo=timezone.utc)
    with patch("cctrack.datetime") as m:
        m.now.return_value = fake
        m.strptime = datetime.strptime
        assert cctrack.resolve_date("today") == "2026-08-04"
        assert cctrack.resolve_date("yesterday") == "2026-08-03"


def test_resolve_date_invalid_raises():
    import pytest
    with pytest.raises(ValueError):
        cctrack.resolve_date("not-a-date")


# ── Event cost breakdown ────────────────────────────────────────────────

def test_event_cost_breakdown_by_class():
    e = {"model": "claude-opus-5", "input": 1_000_000, "output": 1_000_000,
         "cache_read": 1_000_000, "cache_write": 1_000_000, "cache_write_1h": 1_000_000}
    bd = cctrack._event_cost_breakdown(e, "2026-08-03")
    assert abs(bd["input"] - 5.0) < 1e-9
    assert abs(bd["output"] - 25.0) < 1e-9
    assert abs(bd["cache_read"] - 0.5) < 1e-9
    assert abs(bd["cache_write"] - 6.25) < 1e-9
    assert abs(bd["cache_write_1h"] - 10.0) < 1e-9


def test_event_cost_breakdown_is_date_aware(monkeypatch):
    row = {"family": "claude-test-9", "tier": "sonnet", "input": 3.0, "output": 15.0,
           "cache_read": 0.3, "cache_write": 3.75, "cache_write_1h": 6.0,
           "intro": {"until": "2026-08-31", "input": 2.0}}
    monkeypatch.setattr(cctrack, "RATES", [row] + cctrack.RATES)
    e = {"model": "claude-test-9", "input": 1_000_000, "output": 0,
         "cache_read": 0, "cache_write": 0, "cache_write_1h": 0}
    intro = cctrack._event_cost_breakdown(e, "2026-08-31")
    later = cctrack._event_cost_breakdown(e, "2026-09-01")
    assert abs(intro["input"] - 2.0) < 1e-9
    assert abs(later["input"] - 3.0) < 1e-9


# ── print_explore ───────────────────────────────────────────────────────

def _mk(model, sid, project, out=0, cr=0, cw1h=0, inp=0, source="local",
        ts="2026-08-03T10:00:00Z", cwd=None, git_branch="main", source_file=None):
    return {"model": model, "timestamp": ts, "input": inp, "output": out,
            "cache_read": cr, "cache_write": 0, "cache_write_1h": cw1h,
            "session_id": sid, "project": project, "source": source,
            "cwd": cwd if cwd is not None else f"/home/user/{project}",
            "git_branch": git_branch,
            "_source_file": source_file or f"/logs/{project}/{sid}.jsonl"}


def test_explore_no_data(capsys):
    cctrack.print_explore([], "2026-08-03")
    out = capsys.readouterr().out
    assert "No usage found for 2026-08-03" in out


def test_explore_filters_to_date(capsys):
    events = [
        _mk("claude-opus-5", "s1", "proj", out=1_000_000, ts="2026-08-03T10:00:00Z"),
        _mk("claude-opus-5", "s2", "proj", out=1_000_000, ts="2026-08-02T10:00:00Z"),
    ]
    cctrack.print_explore(events, "2026-08-03")
    out = capsys.readouterr().out
    # Only the 08-03 event: 1M opus output = $25.00
    assert "$25.00" in out
    assert "s2" not in out


def test_explore_token_class_decomposition(capsys):
    # $25 output vs $10 1h-cache-write on opus → output ranks first.
    events = [_mk("claude-opus-5", "s1", "proj", out=1_000_000, cw1h=1_000_000)]
    cctrack.print_explore(events, "2026-08-03")
    out = capsys.readouterr().out
    assert "Where it went" in out
    body = out.split("Where it went")[1]
    assert body.index("Output") < body.index("Cache write 1h")


def test_explore_by_model_and_project(capsys):
    events = [
        _mk("claude-fable-5", "s1", "monorepo", out=1_000_000),   # $50
        _mk("claude-opus-5", "s2", "webapp", out=100_000),        # $2.50
    ]
    cctrack.print_explore(events, "2026-08-03")
    out = capsys.readouterr().out
    assert "fable-5" in out and "opus-5" in out
    assert "monorepo" in out and "webapp" in out
    # fable-5 dominates → listed first
    assert out.index("fable-5") < out.index("opus-5")


def test_explore_hook_reconciliation_and_flag(capsys):
    # The transcript prices this session at $50; the hook says $200 → 4x → warn,
    # and the total stays the transcript's $50.
    events = [_mk("claude-fable-5", "runaway", "monorepo", out=1_000_000, source="air")]
    cctrack.print_explore(
        events, "2026-08-03",
        hook_by_source={"air": 200.0},
        hook_by_session={("air", "runaway"): 200.0},
    )
    out = capsys.readouterr().out
    assert "Total:  $50.00  (transcripts priced at list price)" in out
    assert "for comparison: $200.00" in out
    assert "⚠ The hook recorded 4.00× what the transcripts show" in out
    assert "hook-authoritative" not in out
    # session row shows both figures
    assert "$50.00" in out and "$  200.00" in out


def test_explore_adds_hook_only_sessions(capsys):
    """A session the hook saw that day but with no transcript is added to the
    total (it can't be broken down further)."""
    events = [_mk("claude-fable-5", "seen", "p", out=1_000_000, source="air")]     # $50
    cctrack.print_explore(events, "2026-08-03", hook_by_source={"air": 57.0},
                          hook_by_session={("air", "seen"): 50.0, ("air", "lost"): 7.0})
    out = capsys.readouterr().out
    assert ("Total:  $57.00  (transcripts priced at list price, plus $7.00 from the hook "
            "for 1 session(s) with no transcript)") in out


def test_explore_flags_unknown_model(capsys):
    events = [_mk("claude-brandnew-9", "s1", "proj", out=1_000_000)]
    cctrack.print_explore(events, "2026-08-03")
    out = capsys.readouterr().out
    assert "?" in out
    assert "unrecognized model" in out


def test_explore_by_machine_only_when_multiple(capsys):
    events = [
        _mk("claude-opus-5", "s1", "p", out=1_000_000, source="air"),
        _mk("claude-opus-5", "s2", "p", out=1_000_000, source="dgx"),
    ]
    cctrack.print_explore(events, "2026-08-03",
                          hook_by_source={"air": 20.0})
    out = capsys.readouterr().out
    assert "By machine:" in out
    assert "air" in out and "dgx" in out
    assert "no hook" in out  # dgx has no hook coverage


def test_explore_single_machine_no_machine_section(capsys):
    events = [_mk("claude-opus-5", "s1", "p", out=1_000_000)]
    cctrack.print_explore(events, "2026-08-03")
    out = capsys.readouterr().out
    assert "By machine:" not in out


# ── Explore project drill-down / traceability ──────────────────────────

def test_parse_events_tags_source_file():
    import tempfile, os
    with tempfile.TemporaryDirectory() as d:
        path = write_jsonl(d, "proj/s.jsonl", [make_event(cwd="/home/u/proj")])
        events = cctrack.parse_events([path])
        assert events[0]["_source_file"] == path


def test_explore_project_filter_restricts(capsys):
    events = [
        _mk("claude-opus-5", "s1", "team-inbox", out=1_000_000),
        _mk("claude-opus-5", "s2", "other", out=1_000_000),
    ]
    cctrack.print_explore(events, "2026-08-03", project_filter="team-inbox")
    out = capsys.readouterr().out
    assert "project 'team-inbox'" in out
    assert "team-inbox" in out
    assert "other" not in out
    # Only the team-inbox event's $25 counts.
    assert "$25.00" in out


def test_explore_project_filter_shows_cwd_and_file(capsys):
    events = [_mk("claude-opus-5", "s1", "team-inbox", out=1_000_000,
                  cwd="/workspace/team-inbox",
                  source_file="/home/u/.sandy/sandboxes/sb7/claude/projects/x/s1.jsonl")]
    cctrack.print_explore(events, "2026-08-03", project_filter="team-inbox")
    out = capsys.readouterr().out
    assert "Session sources" in out
    assert "/workspace/team-inbox" in out          # the real cwd
    assert "sandboxes/sb7" in out                    # which sandbox it lives in


def test_explore_project_filter_no_match(capsys):
    events = [_mk("claude-opus-5", "s1", "realproj", out=1_000_000)]
    cctrack.print_explore(events, "2026-08-03", project_filter="ghost")
    out = capsys.readouterr().out
    assert "No usage found for 2026-08-03 for project 'ghost'" in out


def test_explore_flags_container_path_for_tracing(capsys):
    """An unfiltered view surfaces the trace hint + sources when a cwd is a
    container/automation path that won't match a host project directory."""
    events = [_mk("claude-opus-5", "s1", "team-inbox", out=1_000_000,
                  cwd="/workspace/team-inbox")]
    cctrack.print_explore(events, "2026-08-03")
    out = capsys.readouterr().out
    assert "Session sources" in out
    assert "--project" in out       # suggests the drill-down


def test_explore_normal_paths_no_trace_noise(capsys):
    """Ordinary host projects don't trigger the Session-sources block."""
    events = [_mk("claude-opus-5", "s1", "webapp", out=1_000_000,
                  cwd="/home/user/webapp")]
    cctrack.print_explore(events, "2026-08-03")
    out = capsys.readouterr().out
    assert "Session sources" not in out
