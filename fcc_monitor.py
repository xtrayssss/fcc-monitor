#!/usr/bin/env python
"""fcc-monitor — latency, tokens/s, actual model and fallback chain for Free Claude Code.

Reads Free Claude Code's log (~/.fcc/logs/server.log) and Claude Code transcripts
(~/.claude/projects/**/*.jsonl). Nothing in FCC is modified.

CLI:
    python fcc_monitor.py              # last 20 requests
    python fcc_monitor.py -n 50
    python fcc_monitor.py --watch      # last 20, then follow new requests live
    python fcc_monitor.py --selftest

API:
    from fcc_monitor import read_log, UsageMap, render, show

    done, chain = read_log()           # request_id -> record / fallback hops
    usage = UsageMap()
    usage.refresh()                    # request_id -> output_tokens
    for rid, rec in list(done.items())[-5:]:
        print(*render(rec, chain, usage.out), sep="\\n")
"""
import argparse
import glob
import json
import os
import re
import time

__all__ = [
    "DEFAULT_LOG",
    "ENV_FILE",
    "TRANSCRIPTS",
    "UsageMap",
    "read_log",
    "parse_line",
    "render",
    "show",
    "follow",
    "provider_names",
    "ref",
    "main",
    "selftest",
]

HOME = os.path.expanduser("~")
DEFAULT_LOG = os.path.join(HOME, ".fcc", "logs", "server.log")
ENV_FILE = os.path.join(HOME, ".fcc", ".env")
TRANSCRIPTS = os.path.join(HOME, ".claude", "projects")

FB_RE = re.compile(
    r"Model fallback: request_id=(\S+) from=(\S+) to=(\S+) "
    r"candidate=(\d+)/(\d+) failure_kind=(\S+) status_code=(\S+)"
)


def provider_names(env_file=ENV_FILE):
    """provider_id -> display name from the Admin-UI custom provider list."""
    names = {}
    try:
        with open(env_file, encoding="utf-8") as f:
            value = next(
                l.split("=", 1)[1].strip()
                for l in f
                if l.startswith("FCC_CUSTOM_PROVIDERS=")
            )
        data = json.loads(value)
        for p in json.loads(data) if isinstance(data, str) else data:
            if p.get("provider_id") and p.get("display_name"):
                names[p["provider_id"]] = p["display_name"]
    except (OSError, StopIteration, ValueError, AttributeError):
        pass  # no .env / malformed: fall back to ids
    return names


NAMES = provider_names()


def short(pid):
    """custom_<hex> ids are 30+ chars; use the Admin-UI name when there is one."""
    return NAMES.get(pid) or (pid[:13] + ".." if pid.startswith("custom_") else pid)


def ref(pid_model):
    """'provider/model' -> 'name/model'."""
    pid, _, model = pid_model.partition("/")
    return f"{short(pid)}/{model}"


def parse_line(line, done, chain):
    """Parse one log line into `done` / `chain`. Return the record on completion."""
    if not line.startswith("{"):
        return None
    try:
        rec = json.loads(line)["record"]
    except (ValueError, KeyError, TypeError):
        return None
    extra = rec.get("extra") or {}
    if extra.get("event") == "request.completed":
        extra["time"] = rec["time"]["repr"][11:19]
        done[extra["request_id"]] = extra
        return extra
    m = FB_RE.match(rec.get("message") or "")
    if m:
        rid, frm, _to, _idx, total, kind, code = m.groups()
        chain.setdefault(rid, []).append((frm, total, code, kind))
    return None


def read_log(path=DEFAULT_LOG):
    """Parse the whole log -> (completed_by_id, fallback_hops_by_id)."""
    done, chain = {}, {}
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            parse_line(line, done, chain)
    return done, chain


class UsageMap:
    """request_id -> output_tokens, read from Claude Code transcripts.

    Claude Code stores the FCC `request-id` response header as `requestId`, and
    the assistant message carries the provider's `usage.output_tokens`.
    """

    def __init__(self, root=TRANSCRIPTS):
        self.root = root
        self.offsets = {}
        self.out = {}

    def refresh(self):
        """Read only new transcript bytes since the previous call."""
        pattern = os.path.join(self.root, "*", "**", "*.jsonl")
        for path in glob.glob(pattern, recursive=True):
            off = self.offsets.get(path, 0)
            size = os.path.getsize(path)
            if size < off:  # rewritten/truncated
                off = 0
            if size == off:
                continue
            with open(path, "rb") as f:
                f.seek(off)
                data = f.read()
            end = data.rfind(b"\n")  # keep a half-written line for the next poll
            if end < 0:
                continue
            data, self.offsets[path] = data[: end + 1], off + end + 1
            for line in data.split(b"\n"):
                if b'"requestId"' not in line or b'"usage"' not in line:
                    continue
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                rid = d.get("requestId")
                tokens = (d.get("message") or {}).get("usage")
                if rid and isinstance(tokens, dict) and isinstance(tokens.get("output_tokens"), int):
                    # streaming repeats the same message; keep the final count
                    self.out[rid] = max(self.out.get(rid, 0), tokens["output_tokens"])


def render(r, chain, usage):
    """Display lines for one completed request (time, ms, tokens/s, model, hops)."""
    hops = chain.get(r["request_id"], [])
    total = hops[-1][1] if hops else "1"
    attempt = f"{len(hops) + 1}/{total}"
    mark = {"success": "OK ", "failure": "ERR", "cancelled": "CXL"}.get(r["outcome"], "?  ")
    model = ref(r["provider_id"] + "/" + r["model"])
    out = usage.get(r["request_id"])
    # shortcut: rate divides by total time incl. failed fallback attempts
    stats = f"{'-':>6}  {'-':>9}" if out is None else f"{out:>6}t {out / (r['duration_ms'] / 1000):>7.1f}t/s"
    lines = [f'{r["time"]}  {r["duration_ms"] / 1000:7.1f}s  {mark} {attempt:>5}  {stats}  {model}']
    for i, (frm, _total, code, kind) in enumerate(hops, 1):
        # shortcut: parses the human-readable fallback line, not a stable schema
        lines.append(f'{"":44}{i}. {ref(frm)} -> {code} {kind}')
    return lines


def show(r, chain, usage):
    print("\n".join(render(r, chain, usage)), flush=True)


def follow(path, done, chain, usage):
    """Print every request completed after the file's current end."""
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        offset, buf = f.tell(), b""
        while True:
            # sleep first: the transcript line lands a moment after FCC's log line
            time.sleep(1)
            if os.path.getsize(path) < offset:  # log rotated/truncated
                offset, buf = 0, b""
                f.seek(0)
            chunk = f.read()
            if not chunk:
                continue
            offset += len(chunk)
            buf += chunk
            *lines, buf = buf.split(b"\n")
            for raw in lines:
                rec = parse_line(raw.decode("utf-8", "replace").strip(), done, chain)
                if rec:
                    usage.refresh()
                    show(rec, chain, usage.out)


def selftest():
    ts = {"repr": "2026-11-27 21:04:39.000000+05:00"}
    fb = json.dumps({"record": {"extra": {}, "time": ts, "message":
        "Model fallback: request_id=r1 from=p/a to=q/b candidate=2/3 "
        "failure_kind=upstream status_code=451"}})
    ok = json.dumps({"record": {"extra": {"event": "request.completed", "request_id": "r1",
        "provider_id": "q", "model": "b", "outcome": "success", "duration_ms": 1234.5}, "time": ts}})
    done, chain = {}, {}
    assert parse_line(fb, done, chain) is None
    rec = parse_line(ok, done, chain)
    assert rec["model"] == "b" and chain["r1"][0][2] == "451"
    lines = render(rec, chain, {"r1": 500})
    assert lines[0].endswith("q/b") and "405.0t/s" in lines[0] and "451 upstream" in lines[1]
    print(*lines, sep="\n")
    print("selftest ok")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-n", type=int, default=20, help="show last N requests (default 20)")
    ap.add_argument("--log", default=DEFAULT_LOG, help="path to server.log")
    ap.add_argument("--watch", action="store_true", help="keep following new requests")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        return selftest()
    if not os.path.exists(a.log):
        raise SystemExit(f"log not found: {a.log} (is FCC running?)")

    done, chain = read_log(a.log)
    usage = UsageMap()
    usage.refresh()
    for rec in list(done.values())[-a.n:] if a.n > 0 else []:
        show(rec, chain, usage.out)
    if a.watch:
        follow(a.log, done, chain, usage)


if __name__ == "__main__":
    main()
