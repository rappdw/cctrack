#!/usr/bin/env python3
"""What Gemini CLI and Antigravity usage data is on this machine?

Read-only survey to settle the file formats before cctrack parses them. It
looks at:

  Gemini CLI    ~/.gemini/tmp/<project hash>/chats/session-*.json[l]
  Antigravity   ~/.gemini/antigravity*/conversations/<id>.db (SQLite, protobuf
                blobs), plus brain/ transcripts and legacy .pb files

and the same under every Sandy sandbox. Databases are copied (with their WAL)
to a private temp dir before opening, so nothing under ~/.gemini is written or
locked. Prints only counts, field names/numbers, model ids, dates and token
totals: no prompts, titles, file names or paths below the data roots.

    python3 scripts/gemini_survey.py
    python3 scripts/gemini_survey.py ~/.sandy/sandboxes/<name>/antigravity

With paths, only those are surveyed. Each is searched up to four levels deep
for Antigravity conversation dirs and Gemini CLI chat dirs, so it can be a
~/.gemini, a sandbox's agent home, or one antigravity* dir.
"""

import json
import os
import shutil
import sqlite3
import sys
import tempfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

HOME = Path.home()


def find_dirs(root: Path, want, max_depth: int = 4) -> list[Path]:
    """Dirs under root (root included, depth-limited, no symlinks) where want(dir)."""
    out, stack = [], [(root, 0)]
    while stack:
        d, depth = stack.pop()
        try:
            if want(d):
                out.append(d)
            if depth < max_depth:
                stack.extend((c, depth + 1) for c in d.iterdir()
                             if c.is_dir() and not c.is_symlink() and c.name not in ("brain", "chats"))
        except OSError:
            continue
    return sorted(out)


def roots() -> list[tuple[str, Path]]:
    """(label, ~/.gemini-equivalent dir) for the host and every sandbox."""
    out = [("host", HOME / ".gemini")]
    sandy = Path(os.environ.get("SANDY_HOME") or HOME / ".sandy") / "sandboxes"
    if sandy.is_dir():
        for sb in sorted(sandy.iterdir()):
            for name in ("gemini", ".gemini", "antigravity"):
                if (sb / name).is_dir():
                    out.append((f"sandbox #{len(out)} ({name}/)", sb / name))
    return out


def sandbox_agent_homes() -> Counter:
    sandy = Path(os.environ.get("SANDY_HOME") or HOME / ".sandy") / "sandboxes"
    c: Counter = Counter()
    if sandy.is_dir():
        for sb in sandy.iterdir():
            if sb.is_dir():
                for child in sb.iterdir():
                    if child.is_dir():
                        c[child.name] += 1
    return c


# ── protobuf wire format (no schema) ─────────────────────────────────────────

def _varint(b: bytes, i: int) -> tuple[int, int]:
    shift = val = 0
    while True:
        if i >= len(b) or shift > 63:
            raise ValueError("bad varint")
        x = b[i]
        i += 1
        val |= (x & 0x7F) << shift
        if not x & 0x80:
            return val, i
        shift += 7


def proto_fields(b: bytes) -> list[tuple[int, int, object]]:
    """Top-level (field number, wire type, value) of a protobuf message."""
    out, i = [], 0
    while i < len(b):
        key, i = _varint(b, i)
        num, wire = key >> 3, key & 7
        if num == 0:
            raise ValueError("field 0")
        if wire == 0:
            v, i = _varint(b, i)
        elif wire == 1:
            v, i = int.from_bytes(b[i:i + 8], "little"), i + 8
        elif wire == 2:
            n, i = _varint(b, i)
            if i + n > len(b):
                raise ValueError("overrun")
            v, i = b[i:i + n], i + n
        elif wire == 5:
            v, i = int.from_bytes(b[i:i + 4], "little"), i + 4
        else:
            raise ValueError(f"wire {wire}")
        out.append((num, wire, v))
    if i != len(b):
        raise ValueError("trailing")
    return out


def first(fields, num, wire):
    for n, w, v in fields:
        if n == num and w == wire:
            return v
    return None


def looks_like_text(b: bytes) -> bool:
    try:
        s = b.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return 0 < len(s) <= 80 and s.isprintable()


def proto_shape(b: bytes, depth: int = 0, max_depth: int = 3) -> dict:
    """field number -> 'varint' / 'text' / {nested shape} / 'bytes'."""
    shape: dict = {}
    try:
        fields = proto_fields(b)
    except ValueError:
        return {"?": "not a message"}
    for num, wire, v in fields:
        if wire == 0:
            kind = "varint"
        elif wire in (1, 5):
            kind = "fixed"
        elif looks_like_text(v):
            kind = "text"
        elif depth < max_depth:
            try:
                proto_fields(v)
                kind = proto_shape(v, depth + 1, max_depth)
            except ValueError:
                kind = "bytes"
        else:
            kind = "message/bytes"
        shape.setdefault(str(num), kind)
    return shape


# ── Antigravity ──────────────────────────────────────────────────────────────

def open_copy(db: Path, tmp: Path) -> sqlite3.Connection:
    dst = tmp / f"c{len(list(tmp.iterdir()))}.db"
    shutil.copyfile(db, dst)
    for suffix in ("-wal",):
        if Path(str(db) + suffix).exists():
            shutil.copyfile(str(db) + suffix, str(dst) + suffix)
    # A private copy, so open it read-write: a WAL database needs its -shm
    # file created, which mode=ro forbids ("unable to open database file").
    return sqlite3.connect(dst)


# Mapping from codetok (read from descriptors in the agy binary). This survey
# checks it rather than trusting it.
CHAT, STEPS = 1, 2
USAGE, RESPONSE_MODEL, DISPLAY_MODEL = 4, 19, 21
U_INPUT, U_OUTPUT, U_CACHE_WRITE, U_CACHE_READ = 2, 3, 4, 5


def ts_from(fields, num):
    raw = first(fields, num, 2)
    if raw is None:
        return None
    try:
        t = proto_fields(raw)
    except ValueError:
        return None
    sec = first(t, 1, 0)
    if not sec or sec > 4102444800:
        return None
    return datetime.fromtimestamp(sec, timezone.utc).strftime("%Y-%m-%d")


def survey_antigravity(label: str, root: Path, tmp: Path) -> None:
    for ag in find_dirs(root, lambda d: (d / "conversations").is_dir()):
        rel = ag.relative_to(root).as_posix()
        print(f"\n[{label}] Antigravity data at {'<root>' if rel == '.' else '<root>/' + rel}/")
        print("  subdirs:", ", ".join(sorted(p.name for p in ag.iterdir() if p.is_dir())) or "-")
        conv = ag / "conversations"
        dbs = sorted(conv.glob("*.db")) if conv.is_dir() else []
        pbs = sorted(conv.glob("*.pb")) if conv.is_dir() else []
        brain = ag / "brain"
        transcripts = list(brain.glob("*/.system_generated/logs/transcript*.jsonl")) if brain.is_dir() else []
        print(f"  conversations: {len(dbs)} .db, {len(pbs)} .pb; brain transcripts: {len(transcripts)}")
        if not dbs:
            continue

        tables: Counter = Counter()
        schemas: dict = {}
        usage_field_stats: dict[int, list] = {}      # field -> [count, max]
        models: Counter = Counter()
        display: Counter = Counter()
        model_pairs: Counter = Counter()
        totals = Counter()
        rows = decoded = no_steps = zero = bad = 0
        days: Counter = Counter()
        prompt_chain = [0, 0]
        rel: Counter = Counter()                         # [checked, cache_read == previous prompt]
        top_shape = chat_shape = None
        step_ts_hits = 0

        for db in dbs:
            try:
                con = open_copy(db, tmp)
            except (OSError, sqlite3.Error) as e:
                bad += 1
                continue
            try:
                try:
                    for (name, sql) in con.execute("SELECT name, sql FROM sqlite_master WHERE type='table'"):
                        tables[name] += 1
                        schemas.setdefault(name, sql)
                except sqlite3.Error as e:
                    print(f"  unreadable db: {type(e).__name__}: {e}")
                    bad += 1
                    continue
                step_day = {}
                try:
                    for idx, md in con.execute("SELECT idx, metadata FROM steps"):
                        if md:
                            try:
                                f = proto_fields(md)
                            except ValueError:
                                continue
                            d = ts_from(f, 1) or ts_from(f, 7)
                            if d:
                                step_day[idx] = d
                except sqlite3.Error:
                    pass
                prev_prompt = None
                try:
                    gen = con.execute("SELECT idx, data FROM gen_metadata ORDER BY idx").fetchall()
                except sqlite3.Error:
                    gen = []
                for idx, data in gen:
                    rows += 1
                    try:
                        top = proto_fields(data)
                    except (ValueError, TypeError):
                        bad += 1
                        continue
                    if top_shape is None:
                        top_shape = proto_shape(data, max_depth=1)
                    chat_raw = first(top, CHAT, 2)
                    if chat_raw is None:
                        continue
                    chat = proto_fields(chat_raw)
                    if chat_shape is None:
                        chat_shape = proto_shape(chat_raw, max_depth=1)
                    u_raw = first(chat, USAGE, 2)
                    if u_raw is None:
                        continue
                    u = proto_fields(u_raw)
                    for n, w, v in u:
                        if w == 0:
                            s = usage_field_stats.setdefault(n, [0, 0])
                            s[0] += 1
                            s[1] = max(s[1], v)
                    vals = {k: first(u, k, 0) or 0 for k in (U_INPUT, U_OUTPUT, U_CACHE_WRITE, U_CACHE_READ)}
                    f9, f10 = first(u, 9, 0) or 0, first(u, 10, 0) or 0
                    if vals[U_OUTPUT] or f9 or f10:
                        rel["rows"] += 1
                        rel["out == f9 + f10"] += vals[U_OUTPUT] == f9 + f10
                        rel["out == f10"] += vals[U_OUTPUT] == f10
                        rel["out == f9"] += vals[U_OUTPUT] == f9
                        rel["out >= f9"] += vals[U_OUTPUT] >= f9
                        rel["out >= f10"] += vals[U_OUTPUT] >= f10
                        rel["f10 == out + f9"] += f10 == vals[U_OUTPUT] + f9
                        rel["f10 == in + out + cache_read"] += f10 == vals[U_INPUT] + vals[U_OUTPUT] + vals[U_CACHE_READ]
                        rel["f9 sum"] += f9
                        rel["f10 sum"] += f10
                    if not any(vals.values()):
                        zero += 1
                        continue
                    decoded += 1
                    totals["input"] += vals[U_INPUT]
                    totals["output"] += vals[U_OUTPUT]
                    totals["cache_write"] += vals[U_CACHE_WRITE]
                    totals["cache_read"] += vals[U_CACHE_READ]
                    rm = first(chat, RESPONSE_MODEL, 2)
                    dm = first(chat, DISPLAY_MODEL, 2)
                    rm = rm.decode("utf-8", "replace") if isinstance(rm, bytes) else "(none)"
                    dm = dm.decode("utf-8", "replace") if isinstance(dm, bytes) else "(none)"
                    models[rm] += 1
                    display[dm] += 1
                    model_pairs[(rm, dm)] += 1
                    steps = []
                    for n, w, v in top:
                        if n == STEPS and w == 0:
                            steps.append(v)
                        elif n == STEPS and w == 2:
                            j = 0
                            while j < len(v):
                                x, j = _varint(v, j)
                                steps.append(x)
                    if not steps:
                        no_steps += 1
                    elif steps[0] in step_day:
                        step_ts_hits += 1
                        days[step_day[steps[0]][:7]] += 1
                    prompt = vals[U_INPUT] + vals[U_CACHE_READ] + vals[U_CACHE_WRITE]
                    if prev_prompt and vals[U_CACHE_READ]:
                        prompt_chain[0] += 1
                        if abs(vals[U_CACHE_READ] - prev_prompt) <= max(64, 0.02 * prev_prompt):
                            prompt_chain[1] += 1
                    prev_prompt = prompt
            finally:
                con.close()

        print("  tables (in how many dbs):", dict(tables.most_common()))
        for name in ("gen_metadata", "steps"):
            if name in schemas:
                print(f"  schema {name}: {schemas[name]}")
        print(f"  gen_metadata rows: {rows:,}; with usage: {decoded:,}; all-zero usage: {zero:,}; "
              f"no step index: {no_steps:,}; unparseable: {bad:,}; dated via steps: {step_ts_hits:,}")
        print(f"  top-level fields: {top_shape}")
        print(f"  chat_model fields: {chat_shape}")
        print("  usage message varint fields (field: rows, max):",
              {k: tuple(v) for k, v in sorted(usage_field_stats.items())})
        print(f"  token totals under the codetok mapping: {dict(totals)}")
        if rel:
            print("  output vs usage fields 9 and 10 (rows where true):", dict(rel))
        if prompt_chain[0]:
            print(f"  cache_read == previous call's prompt (within 2%): "
                  f"{prompt_chain[1]:,} of {prompt_chain[0]:,} calls")
        print("  response_model:", dict(models.most_common(20)))
        print("  model_display_name:", dict(display.most_common(20)))
        print("  (response, display) pairs:", {f"{a} | {b}": n for (a, b), n in model_pairs.most_common(20)})
        print("  calls per month:", dict(sorted(days.items())))


# ── Gemini CLI ───────────────────────────────────────────────────────────────

def survey_gemini_cli(label: str, root: Path) -> None:
    files = []
    for tmp_dir in find_dirs(root, lambda d: d.name == "tmp" and any(d.glob("*/chats"))):
        files += sorted(tmp_dir.glob("*/chats/*.json")) + sorted(tmp_dir.glob("*/chats/*.jsonl"))
    print(f"\n[{label}] Gemini CLI: {len(files)} chat files under tmp/*/chats/")
    print("  top-level entries:", ", ".join(sorted(p.name + ("/" if p.is_dir() else "")
                                                     for p in root.iterdir())) or "-")
    if not files:
        return
    top_keys: Counter = Counter()
    msg_types: Counter = Counter()
    token_keys: Counter = Counter()
    msg_keys: Counter = Counter()
    models: Counter = Counter()
    totals = Counter()
    months: Counter = Counter()
    ids: Counter = Counter()
    cached_gt_input = with_tokens = bad = 0
    for p in files:
        try:
            text = p.read_text(encoding="utf-8")
            if p.suffix == ".jsonl":
                recs = [json.loads(l) for l in text.splitlines() if l.strip()]
                msgs = [r for r in recs if isinstance(r, dict)]
                top_keys["(jsonl)"] += 1
            else:
                doc = json.loads(text)
                top_keys.update(doc.keys() if isinstance(doc, dict) else ["(list)"])
                msgs = doc.get("messages", []) if isinstance(doc, dict) else doc
        except (OSError, ValueError):
            bad += 1
            continue
        for m in msgs:
            if not isinstance(m, dict):
                continue
            msg_keys.update(m.keys())
            msg_types[m.get("type", "?")] += 1
            if m.get("id"):
                ids[m["id"]] += 1
            tok = m.get("tokens")
            if isinstance(tok, dict):
                with_tokens += 1
                token_keys.update(tok.keys())
                for k, v in tok.items():
                    if isinstance(v, (int, float)):
                        totals[k] += v
                if (tok.get("cached") or 0) > (tok.get("input") or 0):
                    cached_gt_input += 1
                models[m.get("model", "(none)")] += 1
                ts = m.get("timestamp")
                if isinstance(ts, str):
                    months[ts[:7]] += 1
    print(f"  unreadable files: {bad}")
    print("  file top-level keys:", dict(top_keys.most_common()))
    print("  message keys:", dict(msg_keys.most_common()))
    print("  message types:", dict(msg_types.most_common()))
    print(f"  messages with tokens: {with_tokens:,}; token keys:", dict(token_keys.most_common()))
    print(f"  messages where cached > input: {cached_gt_input:,}")
    print("  message ids seen in more than one place:", sum(1 for n in ids.values() if n > 1))
    print("  token totals:", dict(totals))
    print("  models:", dict(models.most_common(20)))
    print("  messages with tokens per month:", dict(sorted(months.items())))


def main() -> int:
    if sys.argv[1:]:
        picked = [(f"arg {i + 1}", Path(a).expanduser()) for i, a in enumerate(sys.argv[1:])]
    else:
        picked = roots()
    homes = sandbox_agent_homes() if not sys.argv[1:] else Counter()
    if homes:
        print("Agent homes seen in Sandy sandboxes (dir name: count):", dict(homes.most_common()))
    found = False
    with tempfile.TemporaryDirectory(prefix="cctrack-survey-") as t:
        tmp = Path(t)
        os.chmod(tmp, 0o700)
        for label, root in picked:
            if not root.is_dir():
                print(f"[{label}] no {root.name} directory")
                continue
            found = True
            survey_gemini_cli(label, root)
            survey_antigravity(label, root, tmp)
    if not found:
        print("No Gemini CLI or Antigravity data found.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
