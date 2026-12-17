# handoff

Session handoffs on a [Plane](https://plane.so) board, so work resumes where it stopped. A skill for [Claude Code](https://claude.com/claude-code).

## Why

A summary of a conversation records what was said. The next session needs something else: where the work stands, what was tried and failed, and how to check that this is still true.

So a handoff is grounded in the output of `git status` and the tests, not in the memory of the chat. A session that knows nothing can pick it up in its first minute.

## An example

The goal is a parent work item, each next step is a sub-item, and the rest is one comment on the parent. An invented one:

```text
State
  Branch feat/search at 4c1e9aa, clean. 41 tests pass, 1 is skipped on purpose:
  it waits for the index from step 2.
Files
  internal/search/fold.go   folds umlauts before the comparison
Changes made
  4c1e9aa feat(search): fold umlauts
Tried and failed
  SQLite's own unicode61 tokenizer: "Muller" found "Müller", but not "Mueller".
Resume checks
  git log -1 --oneline
  go test ./internal/search
```

## What it does

- **Writes a handoff** when you say handoff, wrap up, save state or park this:
  the goal, one sub-item per next step matched by exact title, and one marked
  comment with the rest.
- **Resumes one.** The `SessionStart` hook shows the open items of the
  directory's project, the stream this session claimed, and after a compaction
  the newest handoff comment.
- **Advises when to compact.** From 200k tokens the `Stop` hook tells you, at
  the first natural break in the work, whether to `/compact`, hand off and
  compact, hand off and `/clear`, or `/clear`. The advice is addressed to you,
  never to the model.

## Install

```text
/plugin marketplace add nemesis398/handoff
/plugin install handoff@handoff
```

The plugin registers its three hooks itself (`hooks/hooks.json`). Each one ends
in `|| true`, so a missing or broken script never blocks a prompt.

## Antigravity

Install with the Antigravity CLI:

```text
agy plugin install https://github.com/nemesis398/handoff
```

The plugin ships its native manifest (`.antigravity-plugin/plugin.json`) and
its own root `hooks.json`, so Antigravity runs the Antigravity adapter in
`skills/handoff/adapters/antigravity/` and never imports the Claude hooks:
nothing runs twice.

- **`SessionStart`** shows the board the same way as in Claude Code, and
  injects nothing in a subagent.
- **`claim` and `release`** work from Antigravity's shell: when `--session` is
  empty and no Claude session variable is set, `handoff_state.py` uses
  `ANTIGRAVITY_ROOT_CONVERSATION_ID`, else `ANTIGRAVITY_CONVERSATION_ID`.
- **Skill paths**: Antigravity leaves `CLAUDE_SKILL_DIR` empty, so put the
  absolute path of the skill's directory wherever a command names
  `${CLAUDE_SKILL_DIR}`.
- **No `Stop` hook**: Antigravity's Stop has no channel to the user, and its
  only text reply would make the agent act on advice meant for the user.
- **`PreCompact`** has no counterpart, so the hook that resets the high-water
  mark before a compaction does not run there.
- **`SessionStart` has no source**, so every start is treated as a startup
  start. The newest handoff comment fetched after a compaction in Claude Code
  is not fetched in Antigravity.

The hook reads the same `HANDOFF_CONFIG`, `PLANE_MCP_URL`, `PLANE_API_TOKEN`
and `HANDOFF_DISABLED` variables as in Claude Code.

## What it needs

- **`python3`** on the `PATH`.
- **Plane MCP tools in the session** for writing. The skill creates and updates
  the items and posts the comment through the Plane MCP server connected to
  your session; the plugin brings none of its own.
- **A gateway for the hooks**, named by `plane.mcpUrl` (or `PLANE_MCP_URL`), and
  the Plane token in `PLANE_API_TOKEN`. The hooks only read the board, and
  they expect a stateless HTTP MCP endpoint: each read is one JSON-RPC
  `tools/call` POST with the headers `Authorization: Bearer <token>` and
  `x-workspace-slug: <workspace>`, to the tools `state`, `workitem` and
  `workitem_comment`, each taking an `action` argument such as `list`.
- **A large context window** for the compaction advice. Its bands, 200k and
  400k tokens, are tuned for auto-compaction at about 487k, which is what a
  500k window leaves. `HANDOFF_SOFT_TOKENS` and `HANDOFF_HARD_TOKENS` move
  them for a smaller window.

The run state lives in `~/.local/state/agent-handoff/`: the stream each
session claimed and the advisor's marks. It is per machine and never synced.

## Configure

The values live in one JSON file, the one `HANDOFF_CONFIG` names, else
`${XDG_CONFIG_HOME:-~/.config}/handoff/config.json`. It holds no secret.
The repository's `config.example.json` shows the shape, and `/galdr:setup`
reads it.

```json
{
  "user": { "name": "Alice" },
  "plane": { "mcpUrl": "https://plane.example.org/mcp" },
  "handoff": {
    "assignee": "00000000-0000-0000-0000-000000000000",
    "workspaces": {
      "home": {
        "default": true,
        "projects": {
          "NOTES": {
            "id": "00000000-0000-0000-0000-000000000000",
            "name": "Notes",
            "dirs": ["/home/alice/Notes"]
          }
        }
      }
    }
  }
}
```

| Key | Type | What it is |
| --- | --- | --- |
| `user.name` | string | how the skill names the user; optional, shown only when set |
| `handoff.workspaces` | object | the board layout: workspaces, their projects, and the directories each project is the default for; `default: true` marks the workspace `claim` takes without `--workspace` |
| `handoff.assignee` | string, a Plane member id | the member every new item is assigned to; without it the assign step is off and items are created unassigned |
| `plane.mcpUrl` | string, a URL | Plane's MCP gateway; `PLANE_MCP_URL` wins over it |

The skill opens with these values. A key it needs that is not set tells the
model to stop and names the key and the file; a key one step needs turns off
that step alone. A missing, empty or malformed file is the same as every key
missing, and never fails a session: the `SessionStart` hook then injects
nothing and says on stderr which key to set where.

`HANDOFF_DISABLED=1` silences every hook for a session. A repository that keeps
its own handoffs opts out with a `handoff.json` marker in its `.claude`
directory that names `project` as the owner.

## Tests

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s skills/handoff/tests
```

They never reach Plane: the transport is stubbed and the gateway points at an
unreachable address. `evals/` holds trigger cases for `claude plugin eval`,
which run against a model on your own account. `--allow-tools` lets the skill's
values command run inside the eval sandbox, and `--no-publish` keeps the report
on your machine instead of uploading it:

```sh
claude plugin eval . --runs 3 --allow-tools 'Bash(python3:*)' --no-publish
```

CI runs the tests, checks the manifests and the Markdown, and that no em dash
slipped in.

## License

[MIT](LICENSE)
