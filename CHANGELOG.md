# Changelog

## 0.3.3

- A handoff comment opens with `<p class="plane-handoff">Handoff</p>`. Plane
  drops the HTML comment that marked it before, so no handoff could be told
  from another comment, and a later comment took its place on resuming. The
  class survives. The old marker still counts where it is there.

## 0.3.2

- The compaction advisor sees a `vault-commit` whose message has a body, and
  names it by its subject. Before, only a message of one line counted.
- It no longer takes a mention of a command for a run of it. It follows
  quotes, substitutions, comments and heredocs as the shell does, so a line in
  a heredoc or in a commit message does not count.
- What another shell runs does not count either: `bash -c '...'`,
  `xargs sh -c '...'`, `git rebase --exec '...'`, or a script that is written
  to a file first.
- It reads a long command in no time. One with 20 KB of blank lines took 46
  seconds, and each further option of `git` could double the time.

## 0.3.1

- The compaction advisor takes `log_note.py add` as a journal entry, like
  `session_note.py write`. It is the `journal` skill's writer where that skill
  keeps a log instead of session notes. The skill puts a memory candidate
  there as a log line that starts with `Memory candidate:`.
- The advisor sees the skills' scripts when their path is quoted, as the
  `SKILL.md` files of the plugins write it, and behind `env`, an assignment or
  `timeout`. Before, a session that used the documented command got no advice.

## 0.3.0

- Antigravity support: a native manifest (`.antigravity-plugin/plugin.json`)
  and a root `hooks.json` run the SessionStart adapter under `agy`, which
  shows the board and stands down in a subagent. `handoff_state.py` takes the
  root conversation id when `--session` is empty and no Claude session
  variable is set. There is no Stop advice under agy, because its Stop has no
  channel to the user, and no PreCompact.

## 0.2.2

- The plugin's manifest names the version again. 0.2.1 still said 0.2.0, so
  Claude Code could take it for the old one.

## 0.2.1

- The hooks also see Plane through a claude.ai connector. Its tools are named
  `mcp__claude_ai_Plane...`, so "handoff posted" and "item closed" were missed.

## 0.2.0

- `config.example.json` at the repository root: the example the README's
  Configure section shows, every value a neutral stand-in.
- `skills/handoff/tests/test_config_example.py` checks that every key of the
  example has a README table row and that the example renders with no stop.

## 0.1.1

- `skill_values.py` takes the body shared with ai-memory and journal:
  the same code below `# ---- body ----`, with the `SHOWN` hook for keys that
  show a value of their own. Handoff shows no such key yet, so its output is
  unchanged.

## 0.1.0

- The handoff skill as a plugin of its own: the skill, its scripts and tests,
  and the three hooks (`SessionStart`, `Stop`, `PreCompact`) in
  `hooks/hooks.json`.
- Values come from `HANDOFF_CONFIG`, else
  `${XDG_CONFIG_HOME:-~/.config}/handoff/config.json`, and the SKILL.md opens
  with them through `skill_values.py render`.
- New key `handoff.assignee`: the Plane member every new item is assigned to.
  Without it the assign step is off and items are created unassigned.
- A missing, empty or malformed config file never fails a session: the
  `SessionStart` hook injects nothing and names the key and the file in one
  line on stderr; `Stop` and `PreCompact` need no key.
