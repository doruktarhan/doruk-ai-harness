# The orchestrate hooks

Four scripts, five registrations. Each needs `python3`, prints nothing when it has nothing
to say, and exits 0 on any error.

| Where | Event | Script | Effect |
|-------|-------|--------|--------|
| Project `.claude/settings.json` | `SessionStart` | `main-hook.sh` | Puts `roles/main.md` into every top-level session of that project, at start, resume, clear and after compaction. Silent for subagents. No model check (see the script header). |
| Project `.claude/settings.json` | `UserPromptSubmit` | `lead-clock.sh` | On each message from Doruk and each task notification in a main session that has spawned agents: one "Lead clock" line with the time now, the time of his last message before this one and the agent messages since. `roles/main.md` uses it for present / idle and the return report. Silent for subagents and when the transcript cannot be read as expected. |
| User `~/.claude/settings.json` | `PreToolUse`, matcher `Agent\|Task` | `foreman-hook.sh` | Main-session spawn on Opus or Fable: prepends `roles/foreman.md`, unless the prompt opens with `Role: executor` or `Role: leaf`; those get only its Worktrees block, appended. Fable spawn from anyone: effort unset becomes `medium`, `xhigh`/`max` become `high`. Names are left alone. |
| User | `UserPromptSubmit` | `depth-gauge.sh --hook` | On each message from Doruk and each agent-finished notice: one line per agent that crossed 250k or 350k since the last warning. |
| User | `PreToolUse`, matcher `SendMessage` | `depth-gauge.sh --hook` | When the main session messages an agent at 350k or more: a reminder, every time. |

## Install

From a checkout of the harness repo:

```bash
./install.sh --hooks                          # skills + the three user-level registrations
./install.sh --project-hook /path/to/project  # opt one project in: main-session rules + lead clock
```

Both are safe to run twice and back up the settings file they change. By hand, the project
file is (the whole file, if the project has none):

```json
{ "hooks": {
  "SessionStart": [ { "hooks": [
    { "type": "command", "command": "\"$HOME/.claude/skills/orchestrate/main-hook.sh\"", "timeout": 10 } ] } ],
  "UserPromptSubmit": [ { "hooks": [
    { "type": "command", "command": "\"$HOME/.claude/skills/orchestrate/lead-clock.sh\"", "timeout": 10 } ] } ]
} }
```

and the user file gets these merged into `hooks`:

```json
{ "hooks": {
  "UserPromptSubmit": [ { "hooks": [
    { "type": "command", "command": "\"$HOME/.claude/skills/orchestrate/depth-gauge.sh\" --hook", "timeout": 10 } ] } ],
  "PreToolUse": [
    { "matcher": "Agent|Task", "hooks": [
      { "type": "command", "command": "\"$HOME/.claude/skills/orchestrate/foreman-hook.sh\"", "timeout": 10 } ] },
    { "matcher": "SendMessage", "hooks": [
      { "type": "command", "command": "\"$HOME/.claude/skills/orchestrate/depth-gauge.sh\" --hook", "timeout": 10 } ] }
  ]
} }
```

Settings hot-reload, but `SessionStart` fires only at session start, so open a new session to
see it; `/hooks` confirms registration.

## Check that they fire

1. New session in the project, ask: "quote the first sentence of the orchestration rules in
   your context". Expected: "Orchestration rules for the main session."
2. Spawn an Opus agent with the prompt "Role: tester. Quote the first eight words of your
   prompt." Expected: "Role: foreman. If the brief below names a".
3. `~/.claude/skills/orchestrate/depth-gauge.sh` in that session prints the agent and its size.
4. After that spawn, send any message and ask: "quote the Lead clock line in your context".
   Expected: a line that starts "Lead clock:" with the time of your previous message.
5. After a Claude Code update: `~/.claude/skills/orchestrate/lead-clock-replay.py <a recent
   main-session transcript>`. Expected: "mismatches 0" and "lines" above 0. "lines 0" means the
   transcript format changed and the lead clock has gone silent.

## Known limits

- A spawn with no `model` inherits its caller's model, which the hook reads from the caller's
  transcript. In the first turn of a session there is no transcript line yet, so an unset
  first spawn gets no foreman text. The main rules say to set `model` on every spawn.
- The depth warnings are remembered in `$TMPDIR/orchestrate-depth-<session-id>.json`. Delete
  it to see them again.
- The lead clock has no line on a named teammate's message or idle notice: `UserPromptSubmit`
  does not fire for them, and no other hook can add context there (measured on 2.1.356, see
  `references/rationale.md`). The main session counts on from the last line.
- The lead clock reads the session transcript, an internal format. If the format changes it
  prints nothing; the phrases in `roles/main.md` ("going to sleep", "I'm back") still work.
- `permissionDecision: allow` is returned with a rewritten spawn, so a rewritten Agent call is
  not prompted for. The old hook did the same.

## Uninstall

`./install.sh --uninstall-hooks` removes the three user entries and
`./install.sh --remove-project-hook /path/to/project` the two project ones; or delete the five
entries by hand. The role files then load only when someone invokes the skill.
