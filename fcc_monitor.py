#!/usr/bin/env python
"""fcc-monitor — latency, tokens/s, actual model and fallback chain for Free Claude Code.

Reads Free Claude Code's log (~/.fcc/logs/server.log) and Claude Code transcripts
(~/.claude/projects/**/*.jsonl). Nothing in FCC is modified.

CLI:
    python fcc_monitor.py              # last 20 requests
    python fcc_monitor.py -n 50
    python fcc_monitor.py --watch      # last 20, then follow new requests live
    python fcc_monitor.py --statusline # one line for Claude Code statusLine (latest + avg t/s)
    python fcc_monitor.py --statusline --avg all -n 50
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
import sys
import time

__all__ = [
    "DEFAULT_LOG",
    "ENV_FILE",
    "TRANSCRIPTS",
    "UsageMap",
    "read_log",
    "read_tail",
    "transcript_usage",
    "transcript_usages",
    "average_rate",
    "parse_line",
    "render",
    "show",
    "follow",
    "statusline",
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
    r"Model fallback: request_id=(\S+) from=(.+?) to=(.+?) "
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
        extra = rec.get("extra") or {}
        if extra.get("event") == "request.completed":
            extra["time"] = rec["time"]["repr"][11:19]
            done[extra["request_id"]] = extra
            return extra
        msg = rec.get("message") or ""
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    m = FB_RE.match(msg)
    if m:
        rid, frm, _to, idx, total, kind, code = m.groups()
        chain.setdefault(rid, []).append((frm, idx, total, code, kind))
    return None


def read_log(path=DEFAULT_LOG):
    """Parse the whole log -> (completed_by_id, fallback_hops_by_id)."""
    done, chain = {}, {}
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            parse_line(line, done, chain)
    return done, chain


def read_tail(path=DEFAULT_LOG, size=2 * 1024 * 1024):
    """Parse only the last `size` bytes of the log (fast path for --statusline)."""
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        start = max(0, f.tell() - size)
        f.seek(start)
        data = f.read()
    if start:  # first line may be cut in half
        data = data.partition(b"\n")[2]
    done, chain = {}, {}
    for raw in data.split(b"\n"):
        parse_line(raw.decode("utf-8", "replace").strip(), done, chain)
    return done, chain


def transcript_usages(path, size=4 * 1024 * 1024):
    """requestId -> output_tokens from the tail of one Claude Code transcript."""
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - size))
            data = f.read()
    except (OSError, TypeError):
        return {}
    out = {}
    for raw in data.split(b"\n"):
        if b'"requestId"' not in raw or b'"usage"' not in raw:
            continue
        try:
            d = json.loads(raw)
        except ValueError:
            continue
        rid = d.get("requestId")
        tokens = (d.get("message") or {}).get("usage")
        if rid and isinstance(tokens, dict) and isinstance(tokens.get("output_tokens"), int):
            # streaming repeats the same message; keep the final count
            out[rid] = max(out.get(rid, 0), tokens["output_tokens"])
    return out


def transcript_usage(rid, path, size=4 * 1024 * 1024):
    """output_tokens for `rid` from the tail of one Claude Code transcript."""
    return transcript_usages(path, size).get(rid)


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
            try:
                size = os.path.getsize(path)
                if size < off:  # rewritten/truncated
                    off = 0
                if size == off:
                    continue
                with open(path, "rb") as f:
                    f.seek(off)
                    data = f.read()
            except OSError:  # transcript vanished between glob and open
                continue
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


def render(r, chain, usage, avg=None):
    """Display lines for one completed request (time, ms, tokens/s, model, hops)."""
    hops = chain.get(r["request_id"], [])
    # candidate=N is the model that answered; it can exceed len(hops)+1 when FCC skips cooled-down ones
    attempt = f"{hops[-1][1]}/{hops[-1][2]}" if hops else "1/1"
    mark = {"success": "OK ", "failure": "ERR", "cancelled": "CXL"}.get(r["outcome"], "?  ")
    model = ref(r["provider_id"] + "/" + r["model"])
    out = usage.get(r["request_id"])
    # shortcut: rate divides by total time incl. failed fallback attempts
    stats = f"{'-':>6}  {'-':>9}" if out is None else f"{out:>6}t {out / (r['duration_ms'] / 1000):>7.1f}t/s"
    if avg:
        stats += f"  {avg}"
    lines = [f'{r["time"]}  {r["duration_ms"] / 1000:7.1f}s  {mark} {attempt:>5}  {stats}  {model}']
    for i, (frm, _n, _total, code, kind) in enumerate(hops, 1):
        # shortcut: parses the human-readable fallback line, not a stable schema
        lines.append(f'{"":44}{i}. {ref(frm)} -> {code} {kind}')
    return lines


def show(r, chain, usage):
    print("\n".join(render(r, chain, usage)), flush=True)


def average_rate(recs, chain, tokens, mode="model", model=None, window=20):
    """Weighted tokens/s over the last `window` clean successes -> (rate, count) or None.

    mode: "model" = only requests answered by `model` (provider_id, model_name), "all" = any.
    Fallback requests are skipped: duration_ms includes failed attempts of other models.
    """
    if mode == "off" or window <= 0:
        return None
    picks = []
    for r in reversed(recs):
        if len(picks) >= window:
            break
        rid = r["request_id"]
        if r.get("outcome") != "success" or rid in chain or rid not in tokens:
            continue
        if mode == "model" and (r["provider_id"], r["model"]) != model:
            continue
        dt = r.get("duration_ms") or 0
        if dt > 0:
            picks.append((tokens[rid], dt))
    if len(picks) < 2:
        return None
    return sum(t for t, _ in picks) / (sum(d for _, d in picks) / 1000), len(picks)


def statusline(log_path=DEFAULT_LOG, window=20, avg_mode="model"):
    """One line for Claude Code's statusLine: latest request + model's average t/s."""
    try:
        done, chain = read_tail(log_path)
    except OSError:
        return
    recs = list(done.values())
    if not recs:
        return
    rec = recs[-1]
    tokens = {}
    # statusLine passes {session_id, transcript_path, ...} on stdin; use it for tokens
    try:
        if not sys.stdin.isatty():
            path = json.load(sys.stdin).get("transcript_path")
            if path:
                tokens = transcript_usages(path)
    except (ValueError, OSError, AttributeError, TypeError):
        pass
    usage = {}
    if rec["request_id"] in tokens:
        usage[rec["request_id"]] = tokens[rec["request_id"]]
    avg = None
    res = average_rate(recs, chain, tokens, avg_mode, (rec["provider_id"], rec["model"]), window)
    if res:
        avg = f"avg {res[0]:.1f}t/s ({res[1]})"
    print(render(rec, chain, usage, avg)[0], flush=True)


def follow(path, done, chain, usage):
    """Print every request completed after the file's current end."""
    try:
        st = os.stat(path)
        ident, offset = (st.st_dev, st.st_ino), st.st_size
    except FileNotFoundError:
        ident, offset = None, 0
    buf = b""
    while True:
        # sleep first: the transcript line lands a moment after FCC's log line
        time.sleep(1)
        try:
            # open per poll, not held: on Windows an open handle blocks FCC's rotation
            with open(path, "rb") as f:
                cur = os.fstat(f.fileno())
                key = (cur.st_dev, cur.st_ino)
                if key != ident:  # rotated: old file replaced by a new one at path
                    ident, offset, buf = key, 0, b""
                if cur.st_size < offset:  # truncated in place
                    offset, buf = 0, b""
                f.seek(offset)
                chunk = f.read()
        except FileNotFoundError:
            continue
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
    fb2 = json.dumps({"record": {"extra": {}, "time": ts, "message":
        "Model fallback: request_id=r2 from=p/GPT Image 2.5 Free to=q/b candidate=5/7 "
        "failure_kind=permission status_code=402"}})
    ok = json.dumps({"record": {"extra": {"event": "request.completed", "request_id": "r1",
        "provider_id": "q", "model": "b", "outcome": "success", "duration_ms": 1234.5}, "time": ts}})
    ok2 = json.dumps({"record": {"extra": {"event": "request.completed", "request_id": "r2",
        "provider_id": "q", "model": "b", "outcome": "success", "duration_ms": 1000.0}, "time": ts}})
    done, chain = {}, {}
    assert parse_line(fb, done, chain) is None
    rec = parse_line(ok, done, chain)
    assert rec["model"] == "b" and chain["r1"][0][3] == "451"
    lines = render(rec, chain, {"r1": 500})
    assert lines[0].endswith("q/b") and "405.0t/s" in lines[0] and "451 upstream" in lines[1]
    assert parse_line(fb2, done, chain) is None  # model name with spaces
    lines2 = render(parse_line(ok2, done, chain), chain, {})
    assert " 5/7 " in lines2[0] and "GPT Image 2.5 Free" in lines2[1]  # candidate skip
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "server.log")
        body = (fb + "\n" + ok + "\n").encode()
        with open(p, "wb") as fh:
            fh.write(b"junk\n" + body)
        d2, c2 = read_tail(p, size=len(body) + 2)  # tail starts mid-line
        assert list(d2) == ["r1"] and c2["r1"][0][3] == "451"
    recs = [
        {"request_id": "a1", "outcome": "success", "provider_id": "p", "model": "m", "duration_ms": 1000.0},
        {"request_id": "b1", "outcome": "success", "provider_id": "q", "model": "x", "duration_ms": 1000.0},
        {"request_id": "a2", "outcome": "success", "provider_id": "p", "model": "m", "duration_ms": 3000.0},
        {"request_id": "a3", "outcome": "success", "provider_id": "p", "model": "m", "duration_ms": 1000.0},
    ]
    toks = {"a1": 100, "b1": 900, "a2": 700, "a3": 999}
    # a3 has a fallback hop -> excluded; weighted: (100+700)t / (1+3)s = 200 t/s
    rate = average_rate(recs, {"a3": [("z/y", "2", "3", "500", "upstream")]}, toks, "model", ("p", "m"))
    assert rate == (200.0, 2), rate
    assert average_rate(recs, {}, toks, "all") == ((100 + 900 + 700 + 999) / 6.0, 4)
    assert average_rate(recs, {}, toks, "off") is None
    assert average_rate(recs[:1], {}, toks, "model", ("p", "m")) is None  # needs 2 samples
    print(*lines, sep="\n")
    print(*lines2, sep="\n")
    print("selftest ok")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-n", type=int, default=None,
                    help="show last N requests (default 20); avg window with --statusline")
    ap.add_argument("--log", default=DEFAULT_LOG, help="path to server.log")
    ap.add_argument("--watch", action="store_true", help="keep following new requests")
    ap.add_argument("--statusline", action="store_true",
                    help="one line for Claude Code statusLine (latest request + model avg t/s)")
    ap.add_argument("--avg", choices=("model", "all", "off"), default="model",
                    help="statusline average t/s: model (default), all, off")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.statusline:
        return statusline(a.log, a.n if a.n is not None else 20, a.avg)
    if a.selftest:
        return selftest()
    if not os.path.exists(a.log):
        raise SystemExit(f"log not found: {a.log} (is FCC running?)")

    usage = UsageMap()
    usage.refresh()  # first pass over existing transcripts is slow
    done, chain = read_log(a.log)
    usage.refresh()  # pick up transcripts written while the log was being read
    n = a.n if a.n is not None else 20
    for rec in list(done.values())[-n:] if n > 0 else []:
        show(rec, chain, usage.out)
    if a.watch:
        follow(a.log, done, chain, usage)


if __name__ == "__main__":
    main()
