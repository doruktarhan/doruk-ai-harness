#!/usr/bin/env python3
# lead-clock.py — run by lead-clock.sh, the UserPromptSubmit hook for the main session. Adds one line of context:
#
#   Lead clock: 01:10 UTC. The user's last message before this one: 00:31 UTC, 39 min ago;
#   agent messages since then: 6.
#
# roles/main.md uses it to tell present from idle and to know when a return report is due.
#
# Registered per project next to main-hook.sh (the project's .claude/settings.json).
#
# Measured on Claude Code 2.1.356 (23 Dec 2026):
#   - UserPromptSubmit fires for the user's messages, task notifications and cross-session
#     messages. It does NOT fire for a named teammate's SendMessage or idle notice, and no
#     other hook can add context on those turns (Stop with additionalContext makes the turn
#     continue; TeammateIdle and SubagentStop context does not reach the main session). On
#     those turns the main session counts on from the last line it saw.
#   - When the hook runs, the row of the prompt that fired it is not in the transcript yet,
#     so the transcript holds exactly the state "before this message". Rows that carry the
#     firing prompt's id are skipped anyway, in case a later version writes the row first.
#
# The transcript format is internal and undocumented. What the hook relies on:
#   - a message the user typed: a `user` row, or an `attachment` row of type
#     `queued_command` (typed while a turn was running), with origin.kind == "human";
#   - an agent message: such a row with origin.kind "task-notification" or "peer", or whose
#     text starts with `<task-notification`, `<agent-message` or the teammate wrapper
#     ("Another Claude session sent a message" / `<teammate-message`). Teammate rows carry no
#     origin. Idle notices are not counted. Background-command notices are counted.
#
# Silent (no output) for subagents, for a session that has spawned no agent, when no typed
# message is found in the last 256 MB or within 3 seconds, and on any error: a format change
# turns the hook off, nothing else.
#
# Test knobs: LEAD_CLOCK_NOW (epoch seconds) and LEAD_CLOCK_BYTES (read only the first N
# bytes of the transcript). Used by lead-clock-replay.py.
import json, os, re, signal, sys, time
from datetime import datetime, timezone

FIRST_WINDOW = 4 << 20      # bytes read from the end of the transcript, grown 4x per pass
MAX_WINDOW = 256 << 20      # never read more than this in one pass
BUDGET_S = 3.0              # give up (silently) after this long; the hook timeout is 10 s
KILL_S = 5                  # the process is ended here whatever it is doing (one huge row)
MARKERS = (b'"origin"', b"<teammate-message", b"<task-notification", b"<agent-message")
AGENT_STARTS = ("<task-notification", "<agent-message", "Another Claude session sent a message")


def text_of(content):
    """Text of a message; None for a tool result."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_result":
                return None
            if isinstance(block.get("text"), str):
                parts.append(block["text"])
        return " ".join(parts)
    return None


def classify(row):
    """'human', 'agent' or None for one transcript row."""
    if row.get("isSidechain"):
        return None
    kind = row.get("type")
    if kind == "user":
        origin = row.get("origin")
        text = text_of((row.get("message") or {}).get("content"))
    elif kind == "attachment":
        att = row.get("attachment") or {}
        if att.get("type") != "queued_command":
            return None
        origin = att.get("origin")
        text = text_of(att.get("prompt"))
    else:
        return None
    if text is None:
        return None
    okind = origin.get("kind") if isinstance(origin, dict) else None
    if okind == "human":
        return "human"
    head = text.lstrip()[:400]
    if (okind in ("task-notification", "peer") or head.startswith(AGENT_STARTS)
            or "<teammate-message" in head):
        if '"type":"idle_notification"' in head.replace(" ", ""):
            return None
        return "agent"
    return None


def stamp(row):
    ts = row.get("timestamp")
    if not isinstance(ts, str):
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def scan(path, limit, prompt_id, deadline):
    """(time of the last typed message, agent messages after it), or None."""
    size = os.path.getsize(path)
    if limit is not None:
        size = min(size, limit)
    window = FIRST_WINDOW
    with open(path, "rb") as fh:
        while True:
            if time.monotonic() > deadline:
                return None
            start = max(0, size - window)
            fh.seek(max(0, start - 1))
            data = fh.read(size - max(0, start - 1))
            lines = data.split(b"\n")
            if start > 0:
                lines = lines[1:]           # the byte before the window, and the line it cuts
            last, agents, seen = None, 0, set()
            for n, line in enumerate(lines):
                if n % 2000 == 0 and time.monotonic() > deadline:
                    return None
                if not any(m in line for m in MARKERS):
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(row, dict):
                    continue
                if prompt_id and row.get("promptId") == prompt_id and row.get("type") == "user" \
                        and isinstance(row.get("origin"), dict):
                    continue                # the prompt that fired this hook
                what = classify(row)
                if what is None:
                    continue
                uid = row.get("uuid")
                if uid in seen:
                    continue
                seen.add(uid)
                if what == "human":
                    t = stamp(row)
                    if t is not None:
                        last, agents = t, 0
                elif last is not None:
                    agents += 1
            if last is not None:
                return last, agents
            if start == 0 or window >= MAX_WINDOW:
                return None
            window = min(window * 4, MAX_WINDOW)


def clock(t, now):
    d = datetime.fromtimestamp(t, timezone.utc)
    same_day = d.date() == datetime.fromtimestamp(now, timezone.utc).date()
    return d.strftime("%H:%M UTC") if same_day else "%d %s" % (d.day, d.strftime("%b %H:%M UTC"))


def span(seconds):
    minutes = int(seconds // 60)
    if minutes < 90:
        return "%d min" % minutes
    return "%d h %d min" % (minutes // 60, minutes % 60)


def main():
    deadline = time.monotonic() + BUDGET_S
    d = json.load(sys.stdin)
    if d.get("agent_id") or d.get("hook_event_name") != "UserPromptSubmit":
        return
    path = d.get("transcript_path") or ""
    if not os.path.isdir(os.path.join(re.sub(r"\.jsonl$", "", path), "subagents")):
        return                              # this session has spawned no agent
    now = float(os.environ.get("LEAD_CLOCK_NOW") or time.time())
    limit = os.environ.get("LEAD_CLOCK_BYTES")
    found = scan(path, int(limit) if limit else None, d.get("prompt_id"), deadline)
    if not found:
        return
    last, agents = found
    if last > now + 60:
        return
    line = ("Lead clock: %s. The user's last message before this one: %s, %s ago; "
            "agent messages since then: %d."
            % (clock(now, now), clock(last, now), span(max(0, now - last)), agents))
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                             "additionalContext": line}}))


try:
    signal.alarm(KILL_S)                    # default action: the process ends, no output
    main()
except Exception:
    pass
