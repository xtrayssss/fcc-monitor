# fcc-monitor

[![CI](https://github.com/xtrayssss/fcc-monitor/actions/workflows/ci.yml/badge.svg)](https://github.com/xtrayssss/fcc-monitor/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.8+](https://img.shields.io/badge/python-3.8%2B-blue.svg)](pyproject.toml)

English | [Русский](README.ru.md)

Lightweight request monitor for **Free Claude Code (FCC)**: how long a response took,
tokens per second, which model actually answered and on which fallback attempt, and why
earlier candidates failed.

Zero dependencies, read-only: it only parses what FCC and Claude Code already write to disk.
Nothing in FCC is patched, so FCC updates cannot break data collection.

```
22:14:03     21.6s  OK    1/1     769t    35.7t/s  samp/deepseek-v4.1-flash-1017
22:15:34     34.8s  OK    1/1      93t     2.7t/s  samp/deepseek-v4.1-flash-1017
22:15:41     44.2s  OK    2/6       -          -  100milionseek/deepseek-v4.1-flash-free
                                            1. polza/deepseek/deepseek-v4.1-flash-1017 -> 402 permission
```

| column | meaning |
|---|---|
| `22:15:41` | request completion time (local) |
| `44.2s` | total duration, including failed fallback attempts |
| `OK / ERR / CXL` | outcome: success / error / cancelled by client |
| `2/6` | the 2nd model out of 6 fallback candidates answered |
| `769t 35.7t/s` | output tokens / tokens per second |
| `100milionseek/…` | the model that actually answered |
| `1. … -> 402 permission` | failed previous candidate: HTTP status and failure kind |

## Where the data comes from

- `~/.fcc/logs/server.log` — FCC logs `request.completed` (`duration_ms`, `model`, `provider_id`,
  `outcome`, `status_code`) and a `Model fallback: … from= to= candidate=N/M failure_kind= status_code=`
  line for every fallback hop.
- `~/.claude/projects/**/*.jsonl` — Claude Code transcripts. FCC returns its `request-id` in the
  response header, Claude Code stores it as `requestId`, and the assistant message carries the
  provider's `usage.output_tokens`.

`-` in the tokens column means usage is unavailable: background/service requests, cancelled
requests, and non-Claude Code clients (Telegram, codex, etc.) do not write an assistant message
to a transcript.

## Installation

```bash
git clone https://github.com/xtrayssss/fcc-monitor.git
cd fcc-monitor
pip install --user -e .    # editable: sources stay in the repository folder
# or: pip install .
```

After installation the package works from any directory:
- `python -m fcc_monitor` (or `py -m fcc_monitor` on Windows);
- console command `fcc-monitor` (if your Python scripts directory is on `PATH`; otherwise pip
  prints a warning explaining how to add it).

FCC updates only its own `~/.fcc` folder and never touches this repository.

## Usage

```bash
python -m fcc_monitor                 # last 20 requests
python -m fcc_monitor -n 50           # last 50
python -m fcc_monitor --watch         # last 20, then follow new requests live
python -m fcc_monitor --selftest      # parser self-check
python -m fcc_monitor --log path/to/server.log
```

## Claude Code status line (latest request + model average speed)

Add once to `~/.claude/settings.json`:

```json
"statusLine": {
  "type": "command",
  "command": "python -m fcc_monitor --statusline"
}
```

The Claude Code footer then shows the latest completed request:

```
22:15:41  44.2s  OK 2/6  93t  2.7t/s  avg 48.0t/s (12)  100milionseek/deepseek-v4.1-flash-free
```

- `2.7t/s` — speed of this request (includes failed fallback attempts);
- `avg 48.0t/s (12)` — weighted average (`Σ tokens / Σ time`) for **the same model**
  (`provider_id/model`) over the last 12 successful responses without fallback hops; the number in
  parentheses is the sample size. Models are never mixed: if fallback switched to another model,
  you immediately see that model's own average. Hidden when fewer than 2 samples are available.
- `--avg model` (default) — average for the latest request's model, `--avg all` — across all
  models, `--avg off` — no average; `-n 10` sets the sample window (default 20).

Tokens come from the current session transcript (`transcript_path` is passed on stdin to the
status line command), so the call is fast (~0.1 s): only the tail of the log (2 MB) and of the
transcript (4 MB) is read. Nothing is typed into the chat and nothing enters the model context.

Full history with fallback chains is available in a separate terminal:
`python -m fcc_monitor --watch` (or a one-off list `python -m fcc_monitor -n 50`).

## As a module

```python
from fcc_monitor import read_log, UsageMap, render, show

done, chain = read_log()          # request_id -> record / fallback hops
usage = UsageMap()
usage.refresh()                   # request_id -> output_tokens

rec = list(done.values())[-1]
print(rec["model"], rec["duration_ms"], rec["outcome"])
print(*render(rec, chain, usage.out), sep="\n")   # ready-to-print report lines
show(rec, chain, usage.out)                       # same, but prints
```

Live mode:

```python
from fcc_monitor import DEFAULT_LOG, UsageMap, follow, read_log

done, chain = read_log()
usage = UsageMap()
usage.refresh()
follow(DEFAULT_LOG, done, chain, usage)   # blocking loop, polls once per second
```

## Limitations

- The fallback line is parsed from human-readable text (`Model fallback: …`), not from a stable
  schema. A major FCC update may change it — only the chain disappears then; time and model keep
  working.
- Speed divides by the total request time, including failed attempts and queueing, so t/s is
  understated for fallback requests.
- Only output tokens (`output_tokens`) are counted.
- Retries inside a single provider (admission, `max_attempts`) are not logged by FCC.
- Status line averages use tokens from the current Claude Code session transcript; requests from
  other sessions or clients are skipped in the average.

## License

[MIT](LICENSE)
