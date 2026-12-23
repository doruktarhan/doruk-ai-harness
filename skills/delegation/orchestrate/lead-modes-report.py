#!/usr/bin/env python3
"""Measure how the lead answers agent messages, before and after a rule change.

    lead-modes-report.py [--project DIR] [--since YYYY-MM-DD] [--split ISO-TIME]
                         [--examples N] [FILES...]

Reads the session transcripts of one project (only sessions in which the lead spawned an
agent, no SDK runs) and prints two columns: before the split time | after it. An "event" is
a typed message or an agent message; the lead's reply is all visible text up to the next one.
"""
import argparse, glob, json, math, os, re, statistics, sys
from datetime import datetime, timedelta, timezone

PROJECT = "-Users-doruktarhan-Dev-External-polymarket-strategies"
SPLIT = "2026-12-23T03:00:00Z"
IDLE_MESSAGES, IDLE_SECONDS, WINDOW, SIMILAR = 7, 15 * 60, 30, 0.6
ASK = re.compile(r"decision needed|needs? your (yes|answer|call|decision|ok)|waiting (on|for) (you|your)"
                 r"|still (open|waiting|need)|open for you|your call|do you want|should (i|we) ", re.I)
LEAVING = re.compile(r"\b(going to (sleep|bed)|good ?night|i'?m (leaving|going out|off)|on (my )?(mobile|phone))\b", re.I)
BACK = re.compile(r"\b(i'?m back|good morning|back now)\b", re.I)


def parse_time(s):
    t = datetime.fromisoformat(s.replace("Z", "+00:00"))
    return (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).timestamp()


def text_of(c):
    if isinstance(c, list):
        if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in c):
            return None
        return " ".join(b.get("text") or "" for b in c if isinstance(b, dict))
    return c if isinstance(c, str) else None


def event_of(row, att):
    """(kind, text) if the row is a typed or agent message, else None."""
    if row.get("type") == "user":
        origin, text = row.get("origin") or {}, text_of(row["message"].get("content"))
    elif att.get("type") == "queued_command":
        origin, text = att.get("origin") or {}, text_of(att.get("prompt"))
    else:
        return None
    if text is None:
        return None
    k = origin.get("kind")
    body = text.lstrip()
    teammate = body.startswith("Another Claude session sent a message") or "<teammate-message" in body[:400]
    if k == "human":
        return "human", text
    if not (k in ("task-notification", "peer") or teammate
            or body.startswith(("<task-notification", "<agent-message"))):
        return None
    if re.search(r'"type"\s*:\s*"idle_notification"', body[:400]):
        return "idle", text
    if k == "task-notification" or body.startswith("<task-notification"):
        return "task", text
    return "teammate", text


def read_session(path):
    """(events, clock-line times), or None for a session that does not qualify."""
    events, clocks, seen, spawned = [], [], set(), False
    with open(path, "rb") as fh:
        for n, raw in enumerate(fh):
            if n < 50 and b"sdk-cli" in raw:
                try:
                    if json.loads(raw).get("entrypoint") == "sdk-cli":
                        return None
                except (ValueError, AttributeError):
                    pass
            if b'"assistant"' not in raw and b'"user"' not in raw and b'"attachment"' not in raw:
                continue
            try:
                row = json.loads(raw)
                if row.get("isSidechain"):
                    continue
                uid = row.get("uuid")
                if uid is not None:
                    if uid in seen:
                        continue
                    seen.add(uid)
                att = row.get("attachment") or {}
                if row.get("type") == "assistant":
                    for b in row["message"].get("content") or []:
                        if not isinstance(b, dict):
                            continue
                        if b.get("type") == "tool_use" and b.get("name") == "Agent":
                            spawned = True
                        elif b.get("type") == "text" and events:
                            text = b.get("text") or ""
                            if text.strip() and not text.startswith("API Error"):
                                events[-1]["parts"].append(text)
                elif att.get("type") == "hook_additional_context":
                    c = att.get("content")
                    for s in [c] if isinstance(c, str) else c or []:
                        if s.startswith("Lead clock:"):
                            clocks.append((uid, parse_time(row["timestamp"])))
                else:
                    ev = event_of(row, att)
                    if ev:
                        events.append({"uid": uid, "kind": ev[0], "text": ev[1], "parts": [],
                                       "time": parse_time(row["timestamp"])})
            except Exception:
                continue
    return (events, clocks) if spawned else None


def lines_of(reply):
    """(cleaned line, token set) for every line long enough to count."""
    out = []
    for line in reply.split("\n"):
        line = re.sub(r"\*\*|`|\|", " ", line)
        line = re.sub(r"^[\s\-*#>]+", "", line).strip()
        if len(line) >= 50:
            tokens = frozenset(re.findall(r"[^\W_]{3,}", line.lower()))
            if tokens:
                out.append((line, tokens))
    return out


def match(tokens, window):
    size = len(tokens)
    for reply_lines in window:
        for line, other in reply_lines:
            if SIMILAR * size <= len(other) <= size / SIMILAR:
                both = len(tokens & other)
                if both >= SIMILAR * (size + len(other) - both):
                    return line
    return None


def new_stats():
    d = dict.fromkeys(("human", "task", "teammate", "idle", "gaps", "episodes", "lines", "repeated",
                       "agent_lines", "agent_repeated", "agent_replies", "asks", "reasks",
                       "idle_replies_in_gaps", "leaving", "back", "clock"), 0)
    d.update(present=[], idle_mode=[], returns=[], examples=[])
    return d


def analyse(events, since, split, stats, counted):
    """Walk one session. Events before `since` (or already seen in another file) only set state."""
    window = []
    typed = None          # the last typed message
    arrived = 0           # task/teammate messages since then
    asked = False         # a reply since then asked for a decision
    gap = None            # agent messages seen since `typed`
    for ev in events:
        count = ev["time"] >= since and ev["uid"] not in counted
        s = stats[0 if ev["time"] < split else 1]
        reply = "\n".join(ev["parts"]).strip()
        noted = reply.rstrip(".").strip().lower() == "noted"
        kind, mode = ev["kind"], None
        if kind == "human":
            if gap and gap["any"] and typed and typed["count"]:
                g = typed["stats"]
                g["gaps"] += 1
                if gap["idle"]:
                    g["episodes"] += 1
                    g["idle_replies_in_gaps"] += gap["replies"]
                    if gap["spoke"]:
                        g["returns"].append(len(reply))
            typed = {"time": ev["time"], "count": count, "stats": s}
            arrived, asked = 0, False
            gap = {"any": False, "idle": False, "replies": 0, "spoke": False}
            if count:
                text = ev["text"].replace("\u2019", "'")
                s["leaving"] += bool(LEAVING.search(text))
                s["back"] += bool(BACK.search(text))
        else:
            # Declared idle ("going to sleep") is not used here: the phrases are too rough, and
            # one missed "I'm back" would mark the rest of the session idle.
            idle = typed is not None and (arrived >= IDLE_MESSAGES or ev["time"] - typed["time"] >= IDLE_SECONDS)
            mode = "idle_mode" if idle else "present"
            arrived += kind != "idle"
            if gap:
                gap["any"] = True
                gap["idle"] |= idle
                if idle and reply:
                    gap["replies"] += 1
                    gap["spoke"] |= not noted
        if count:
            s[kind] += 1
        found = lines_of(reply)
        for line, tokens in found:
            old = match(tokens, window)
            if count:
                s["lines"] += 1
                s["agent_lines"] += mode is not None
                if old:
                    s["repeated"] += 1
                    s["agent_repeated"] += mode is not None
                    s["examples"].append((line, old))
        if reply:
            window = (window + [found])[-WINDOW:]
            asks = bool(ASK.search(reply))
            if mode and count:
                s[mode].append((noted, len(reply)))
                s["agent_replies"] += 1
                s["asks"] += asks
                s["reasks"] += asks and asked
            asked |= asks


def pct(a, b):
    return "%.1f%%" % (100.0 * a / b) if b else "-"


def median(v):
    return "%d" % statistics.median(v) if v else "-"


def p90(v):
    return "%d" % sorted(v)[math.ceil(0.9 * len(v)) - 1] if v else "-"


def report(stats, since, split):
    def head(title, note):
        print("\n%s\n  %s" % (title, note))

    def line(label, f):
        print("  %-46s %10s | %10s" % (label, f(stats[0]), f(stats[1])))

    def when(t):
        return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d %H:%MZ")

    print("Events since %s; before | after %s" % (when(since), when(split)))
    print("  %-46s %10s | %10s" % ("", "before", "after"))
    head("1. VOLUME", "Gap: two consecutive typed messages with an agent message between; "
         "idle episode: a gap with 7+ earlier task/teammate messages or 15+ min (what he says is not used).")
    line("typed messages", lambda s: s["human"])
    for k in ("task", "teammate", "idle"):
        line("agent messages: " + k, lambda s: s[k])
    line("gaps with agent messages", lambda s: s["gaps"])
    line("idle episodes", lambda s: s["episodes"])

    head("2. REPLIES TO AGENT MESSAGES", "Noted: the whole reply is \"Noted\"; lengths in characters "
         "of the other replies; wall: more than 1,200.")
    for mode, key in (("present", "present"), ("idle", "idle_mode")):
        other = lambda s: [n for noted, n in s[key] if not noted]
        line(mode + ": replies", lambda s: len(s[key]))
        line(mode + ": share \"Noted.\"", lambda s: pct(len(s[key]) - len(other(s)), len(s[key])))
        line(mode + ": median length, not Noted", lambda s: median(other(s)))
        line(mode + ": p90 length, not Noted", lambda s: p90(other(s)))
        line(mode + ": walls, share of not Noted", lambda s: pct(sum(n > 1200 for n in other(s)), len(other(s))))

    head("3. REPETITION", "Repeated line: 50+ chars, word overlap (Jaccard) >= 0.6 with a line of the "
         "previous 30 replies; ask again: a reply with ask wording after an earlier one since his last message (same decision or not).")
    line("lines, all replies", lambda s: s["lines"])
    line("repeated lines", lambda s: s["repeated"])
    line("repeated share", lambda s: pct(s["repeated"], s["lines"]))
    line("lines, replies to agents", lambda s: s["agent_lines"])
    line("repeated lines, replies to agents", lambda s: s["agent_repeated"])
    line("repeated share, replies to agents", lambda s: pct(s["agent_repeated"], s["agent_lines"]))
    line("agent replies that ask", lambda s: s["asks"])
    line("of those, ask again", lambda s: s["reasks"])
    line("ask-again per 100 agent replies",
         lambda s: "%.1f" % (100.0 * s["reasks"] / s["agent_replies"]) if s["agent_replies"] else "-")

    head("4. MODE SWITCHES AND CLOCK", "Return report: reply to the typed message ending an idle episode "
         "that had a non-Noted idle reply; the two "says" lines are phrase counts only.")
    line("idle episodes", lambda s: s["episodes"])
    line("idle agent replies inside them", lambda s: s["idle_replies_in_gaps"])
    line("episodes due a return report", lambda s: len(s["returns"]))
    line("of those, with no reply text", lambda s: sum(n == 0 for n in s["returns"]))
    line("median return reply length", lambda s: median([n for n in s["returns"] if n]))
    line("share of return replies >= 600 chars",
         lambda s: pct(sum(n >= 600 for n in s["returns"]), sum(n > 0 for n in s["returns"])))
    line("typed: says leaving", lambda s: s["leaving"])
    line("typed: says back", lambda s: s["back"])
    line("lead-clock lines", lambda s: s["clock"])
    line("typed messages", lambda s: s["human"])


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--project", default=PROJECT)
    ap.add_argument("--since")
    ap.add_argument("--split", default=SPLIT)
    ap.add_argument("--examples", type=int, default=0)
    ap.add_argument("files", nargs="*")
    args = ap.parse_args()
    since = parse_time(args.since or (datetime.now(timezone.utc) - timedelta(days=14)).strftime("%Y-%m-%d"))
    split = parse_time(args.split)
    root = os.path.join(os.path.expanduser("~/.claude/projects"), args.project)
    files = args.files or sorted(glob.glob(os.path.join(root, "*.jsonl")))
    if not files:
        sys.exit("no transcripts in " + root)

    stats = [new_stats(), new_stats()]
    counted = set()       # resumed sessions copy rows: count each uuid once across files
    for path in files:
        session = read_session(path)
        if not session:
            continue
        events, clocks = session
        analyse(events, since, split, stats, counted)
        for uid, t in clocks:
            if t >= since and uid not in counted:
                stats[0 if t < split else 1]["clock"] += 1
        counted.update(u for u in [e["uid"] for e in events] + [c[0] for c in clocks] if u)

    report(stats, since, split)
    if args.examples > 0:
        for name, s in zip(("before", "after"), stats):
            found = s["examples"]
            print("\nRepeated lines, %s:" % name)
            for line, old in found[::max(1, len(found) // args.examples)][:args.examples]:
                print("  now:     %s\n  earlier: %s\n" % (line[:160], old[:160]))


if __name__ == "__main__":
    main()
