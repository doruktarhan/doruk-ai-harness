#!/usr/bin/env python3
"""Replay lead-clock.sh over real transcripts and compare with a plain full read.

    lead-clock-replay.py [--max N] TRANSCRIPT.jsonl [...]

For every prompt in the transcript that fires UserPromptSubmit (a typed message, a task
notification, a cross-session message) the hook is run as it would have run then: it sees
only the bytes before that row and the row's own time as "now". Its line is compared with
the answer from a second, slower reading of the whole file (every row parsed, no window).

Use it after a Claude Code update: "lines 0" on a session that has typed messages and agents
means the transcript format changed and the hook has gone silent.
Exit code 1 on any mismatch.
"""
import json, os, re, subprocess, sys, time
from datetime import datetime

HOOK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lead-clock.sh")
LINE = re.compile(r"^Lead clock: (.+?)\. The user's last message before this one: (.+?), "
                  r"(.+?) ago; agent messages since then: (\d+)\.$")


def text_of(c):
    if isinstance(c, list):
        if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in c):
            return None
        return " ".join(b.get("text") or "" for b in c if isinstance(b, dict))
    return c if isinstance(c, str) else None


def read(path):
    """Rows that matter, in file order: (offset, kind, time, prompt id, fires)."""
    out, off, seen = [], 0, set()
    with open(path, "rb") as fh:
        for raw in fh:
            here, off = off, off + len(raw)
            try:
                row = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(row, dict) or row.get("isSidechain"):
                continue
            att = row.get("attachment") or {}
            if row.get("type") == "user":
                origin, text, queued = row.get("origin") or {}, text_of(row["message"].get("content")), False
            elif row.get("type") == "attachment" and att.get("type") == "queued_command":
                origin, text, queued = att.get("origin") or {}, text_of(att.get("prompt")), True
            else:
                continue
            if text is None or row.get("uuid") in seen:
                continue
            seen.add(row.get("uuid"))
            k = origin.get("kind")
            body = text.lstrip()
            teammate = body.startswith("Another Claude session sent a message") or "<teammate-message" in body[:400]
            if k == "human":
                kind = "human"
            elif k in ("task-notification", "peer") or teammate or body.startswith(("<task-notification", "<agent-message")):
                kind = "idle" if re.search(r'"type"\s*:\s*"idle_notification"', body[:400]) else "agent"
            else:
                continue
            try:
                t = datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00")).timestamp()
            except Exception:
                continue
            # UserPromptSubmit fires for rows that carry an origin and were not queued mid-turn
            fires = bool(k) and not queued
            out.append((here, kind, t, row.get("promptId"), fires))
    return out


MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


def utc(t, now):
    """A time as the hook should print it: HH:MM UTC, with day and month when not today."""
    a, b = time.gmtime(t), time.gmtime(now)
    clock = "%02d:%02d UTC" % (a.tm_hour, a.tm_min)
    if (a.tm_year, a.tm_yday) == (b.tm_year, b.tm_yday):
        return clock
    return "%d %s %s" % (a.tm_mday, MONTHS[a.tm_mon - 1], clock)


def run_hook(path, offset, now, prompt_id):
    env = dict(os.environ, LEAD_CLOCK_NOW=repr(now), LEAD_CLOCK_BYTES=str(offset))
    stdin = json.dumps({"hook_event_name": "UserPromptSubmit", "transcript_path": path,
                        "prompt_id": prompt_id, "session_id": "replay"})
    p = subprocess.run([HOOK], input=stdin, capture_output=True, text=True, env=env, timeout=30)
    if not p.stdout.strip():
        return None
    return json.loads(p.stdout)["hookSpecificOutput"]["additionalContext"]


def main(argv):
    cap = None
    if argv[:1] == ["--max"]:
        cap, argv = int(argv[1]), argv[2:]
    bad = 0
    for path in argv:
        rows = read(path)
        has_agents = os.path.isdir(os.path.join(re.sub(r"\.jsonl$", "", path), "subagents"))
        fired = [i for i, r in enumerate(rows) if r[4]]
        step = max(1, len(fired) // cap) if cap else 1
        n = lines = silent_ok = wrong = 0
        slowest = 0.0
        for i in fired[::step]:
            offset, kind, now, pid, _ = rows[i]
            last, agents = None, 0
            for o, k, t, p, _f in rows[:i]:
                if k == "human":
                    last, agents = t, 0
                elif k == "agent" and last is not None:
                    agents += 1
            t0 = time.monotonic()
            got = run_hook(path, offset, now, pid)
            slowest = max(slowest, time.monotonic() - t0)
            n += 1
            if last is None or not has_agents:
                if got is None:
                    silent_ok += 1
                else:
                    wrong += 1
                    print("  MISMATCH at byte %d: expected silence, got %r" % (offset, got))
                continue
            m = LINE.match(got or "")
            want_min = int(max(0, now - last) // 60)
            want_now, want_last = utc(now, now), utc(last, now)
            if m:
                span = m.group(3)
                h = re.match(r"(?:(\d+) h )?(\d+) min", span)
                got_min = int(h.group(1) or 0) * 60 + int(h.group(2))
            if (not m or int(m.group(4)) != agents or got_min != want_min
                    or m.group(1) != want_now or m.group(2) != want_last):
                wrong += 1
                print("  MISMATCH at byte %d (%s): expected now %s, last %s, %d min, %d agent "
                      "messages; got %r" % (offset, kind, want_now, want_last, want_min, agents, got))
            else:
                lines += 1
        bad += wrong
        print("%s: prompts replayed %d, lines %d, silent as expected %d, mismatches %d, "
              "slowest run %.2f s" % (os.path.basename(path)[:8], n, lines, silent_ok, wrong, slowest))
    return 1 if bad else 0


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1:]))
