# Sub-agents, fuse, Script tool and queue: the desktop UI contract

Every route takes the app token in `X-Session-Token`, the same token the CLI tools use. Sending as the user via /subagents/say
also requires the UI secret. `conversation_id` is always the main (parent) chat. A chat id that is not
the local user's answers 404; a side chat 403 (sub-agent routes) or 400 (queue routes); a sub-agent's own
chat 403 on the sub-agent routes (depth 1). Errors are FastAPI `{"detail": ...}`; `detail` is a string,
or `{"message", "code", ...}` where a code is listed below. Ids in a JSON body may be numbers or strings
of digits.

The phone's web remote can list, clear and restore helpers, read the retention setting, stop a
helper, write to a helper and continue held results through the UI dispatcher (remote/ui_dispatch.py), with the same
ownership checks. It cannot change retention.

## GET /subagents/list?conversation_id=N

```json
{
  "agents": [
    {
      "id": 3, "parent_conv": 12, "child_conv": 40, "name": "tests", "provider_type": "subscription",
      "model_name": "gpt-6-luna", "effort": "high", "status": "running",
      "created_at": 1764090000.0, "updated_at": 1764090000.0, "last_result": null,
      "context": {"percent": 62, "used": 62000, "window": 100000},
      "progress": {
        "phase": "running_tool",
        "step": {"tool": "commandExecution", "target": "npm test", "seconds": 12},
        "steps_done": 4, "steps_failed": 1,
        "elapsed_s": 185, "last_said": "Running the tests now.", "idle_s": 3,
        "card": null,
        "last_steps": [{"tool": "Read", "target": "src/app.ts", "ok": true, "seconds": 1}]
      },
      "pictures": [{"path": "C:\\Game\\Library\\GamachineCaptures\\step_f217.png", "kind": "game"}]
    }
  ],
  "fuse": {"tripped": false, "count": 2, "limit": 10, "paused": false, "held": 0},
  "text": "#3 \"tests\" gpt-6-luna (effort high): running\n  now: running_tool, ..."
}
```

Times are Unix seconds. Polling older or dismissed helpers returns their metadata with a null
`last_result`. `compacted_at` is the time the private chat was removed, or null. The child id
remains stable. Add `&agent_id=A` to retrieve one helper's full result and metadata under `agent`
for its room or result card.

`pictures` holds at most the 6 newest pictures the helper captured in the game (`game`) or opened to look at
(`look`) in its current or last turn, oldest first; empty after a backend restart. A path is the tool's own
text, not checked: open it only through the guarded image channel (`read-image-file`).

`context` gives measured context occupancy as `{percent, used, window}` (tokens for
`used` and `window`), or `null` if the provider has no reading. Both list and
overview rows include it.

`progress` is `null` unless `status` is `running`. Otherwise:

| field | meaning |
|---|---|
| `phase` | `thinking`, `writing` (streaming text), `running_tool`, `waiting_approval` (an approval or question card of this helper is open), `queued` (input waits, no turn runs yet), `lane_starting` (the helper's Unity lane is opening or importing; no turn yet), `lane_failed` (the lane could not start) |
| `step` | the tool running now, or `null`: `tool` (the provider's tool name), `target` (one line, at most 80 characters: path, first line of a command or script, pattern or url; may be `""`), `seconds` it has run |
| `steps_done` | tool steps finished in this turn, failed ones included |
| `steps_failed` | of those, the ones that failed |
| `elapsed_s` | seconds since this turn started |
| `last_said` | last non-empty line of the text it streamed (at most 160 characters), `""` before any |
| `idle_s` | seconds since its last event (any event: text, tool, status) |
| `card` | `{title, waiting_s}` of its oldest open card while `phase` is `waiting_approval`, else `null`; the card itself is in `/mcp-pending` and the card list with `parent_conversation_id` and `agent_label` |
| `last_steps` | the last 5 finished steps, oldest first: `{tool, target, ok, seconds}` |
| `unreported` | tool names of calls that started before a later call finished but never reported a result (shown once as "no result reported", never as the current step) |
| `lane` | `{name, state, elapsed_s}` (plus `reason` when failed) while `phase` is `lane_starting` or `lane_failed`, else `null` |
| step `tool` | an MCP call reads `<server>.<tool>` (e.g. `unityMCP.refresh_unity`), cut to 40 characters |

`queued`: `steps_done`, `steps_failed`, `elapsed_s` and `idle_s` are 0 and `step` and `card` are
`null`; `last_said` and `last_steps` are the previous turn's.

The record lives in the backend's memory only: after an app restart a helper has none until its next
turn (it is `interrupted` then anyway). Poll this route for the live line; every call reads fresh
values (two indexed reads for the chat and its helpers, with no provider call).

`fuse`: `tripped` when `count` (automatic turns of this chat started by results since the user's last
message) reached `limit`; `paused` after the user's Stop in this chat; `held` = results waiting. Show
the Continue button while `held > 0`.

## GET /subagents/overview

Returns `{"agents": [...], "older": {"12": 25}}`. Rows are ordered by parent chat and helper id.
Dismissed helpers are omitted. Finished helpers whose last turn ended over 24 hours ago are
counted in `older`, unless they have a held result, an open lane or a pending user decision.
Recent rows omit `last_result`, `pictures` and `dismissed`. Running progress contains `phase`,
`step`, `steps_done` and `idle_s`.

Use `?conversation_id=N&older=1` for up to 50 older rows from one owned chat, newest first.
The response has `agents` and `cursor`. Pass the returned cursor to request the next page.
A null cursor marks the last page.

## POST /subagents/dismiss and /subagents/restore

Send `{"conversation_id": N}` to act on finished helpers of a chat or add `"agent_id": A` to
target one helper. A successful dismissal returns `dismissed`, the changed `agent_ids`, and
`dismissed_at` if any changed. Pass `dismissed_at` to restore exactly that batch. Restore
returns `{"restored": count}`. Dismissal hides the helper. Restarting a resumable helper
clears its dismissal.

## GET /subagents/retention and POST /subagents/retention

Read or set `{"days": 30}`. Allowed day values are 7, 30, 90 and 0 (no compaction).
Dismissed helpers have seven days from dismissal when retention is enabled. Compaction
removes the private steps and files and keeps the result. The main chat's messages and
cards stay readable. Messaging a compacted helper returns 409 with instructions to start
a new one and recover the old result through `agent_result`.

## GET /subagents/fuse?conversation_id=N

The `fuse` object above on its own.

## POST /subagents/continue

Body `{"conversation_id": N}`. The fuse notice's Continue: resets the fuse count, the notice flag and a
Stop's pause, and the held results ride one turn of the chat (origin `subagent`, no user text), as they
would with the user's next message.

Only from an idle chat: refused while the chat or any of its helpers has a turn in flight, because the
agent's own tools carry the same app token and must not reset their fuse from inside a turn. Offer the
button when `fuse.held > 0` and nothing of the chat runs (typically after a Stop, or once the helpers
are done).

- 200 `{"status": "started", "released": 2, "text": "..."}`.
- 409 `{"detail": {"message": "...", "code": "nothing_held"}}`: nothing is held (also for a second
  click: results are released once).
- 409 `{"detail": {"message": "...", "code": "turn_running"}}`: the chat or a helper is running a turn.

## POST /subagents/start

Body `{"conversation_id": N, "model": "...", "brief": "...", "effort": "auto", "name": "...", "lane": "...", "lane_mode": "editorless", "claimed_files": ["Assets/Foo.cs"]}`.
Only the first three fields are required. A named lane gets a Git worktree at
`<project>/.gamachine/lanes/<lane>`. Its default mode is `editorless`, with file editing
and compile_check. The response includes `lane_mode` and an `operation_id`. Optional file
reservations are relative to the project and include the corresponding .meta. A second
claim returns 409 `file_owned`. Set `lane_mode` to `editor` for the original batch editor
and wait for its first import. Messaging a helper resumes its mode across restarts.

- 200 `{"status": "running", "agent_id": A, "chat_id": C, "name": "...", "model": "...", "effort": "...", "text": "..."}` (includes `"lane": "<name>"` when started in a lane).
- 400 (`bad_lane`): invalid `lane` name (must be 1–32 chars of lowercase letters, digits and hyphens, starting with a letter or digit).
- 400 (`no_project`): no workspace/Unity project is open for the user.
- 409 (`lane_busy`): another sub-agent is currently starting or running in that lane.

## POST /subagents/say

Body `{"conversation_id": N, "agent_id": A, "text": "..."}`. Sends the user's words directly
to the helper. The desktop main process and paired phone dispatcher add `X-Gamachine-UI-Secret`.
The app token on its own cannot send as the user. The request works when the main chat is idle.
Ownership, the 8,000-character limit, lane reopening and compacted-helper refusal match
`/subagents/message`.

Returns `{"status": "queued" | "started", "agent_id": A, "message_id": M, "text": "..."}`.
The child history stores the words as role `user` with `helper_user: true` and indicates whether
the turn has claimed them with `helper_user_pending`. The helper gets the user's message with a
source note in its ordinary background turn. The parent's next ordinary result from this helper
includes bounded excerpts of the direct messages. Sending does not on its own wake the parent
or spend its fuse.

## POST /subagents/stop

Body `{"conversation_id": N, "agent_id": A}` (the row's `id`). Stops the helper's running turn, drops its
queued messages and refuses its open cards. No running turn of the chat is needed (the desktop's and the
phone's Stop button). 200 `{"status": "stopped", "agent_id": A, "text": "..."}`, or its current status
with "not running" when it was not running; 404 for an unknown or foreign `agent_id`.

## POST /subagents/lane-merge

Editorless lanes require the `operation_id` from start or the latest restart by
`agent_message`. The active id is also available in `agent_result`. A completed id
replays the stored result for this chat and project. If the backend stopped between
Git commit and receipt storage, retrying can recover the merge from its operation
trailer on the current branch. A missing or mismatched id returns 409. Application is
FIFO per project, including the main editor refresh and any rollback. A successful
non-empty apply carries `unity.verdict = "clean"`. Owned files or changes on main
since the fork are refused before apply. A failed Unity check returns `apply_failed`,
the original `unity` report and `rollback_unity` after rollback. Check generated files.
If the user edits a lane path during verification, `interrupted` preserves that
edit and rolls back the other provisional paths. Reconcile these edits before
retrying. A forced process exit can leave the provisional checkout visible until
the next apply. With a Git directory the recovery record is in `.git`. With
a `.git` pointer file the record and a local ignore file live under
`.gamachine/lanes/` in that checkout. The helper worktree stays on failure.
Verification checks staged, unstaged and non-ignored untracked files under
`Assets`, `Packages` and `ProjectSettings`, plus lane paths and common script,
metadata and assembly inputs elsewhere. Local differences in these inputs
interrupt the apply even if Unity reported a clean compile. Unrelated staged
notes remain staged, outside the lane commit. An independent commit interrupts
the apply. Retry with the same ID after reconciling local changes.

When the lane replaces a file with a folder and a user saves a child there,
rollback removes untouched helper files while preserving the user's files.
The folder must remain in place. If the user staged a child, Git represents
that change as deletion of the original file and addition of the user child.
The response names the affected directory for review.

Editorless apply uses Git's `merge-tree --write-tree` and a conditional ref update.
It publishes the exact verified tree with `commit-tree`. This skips normal
`git commit` hooks, including `pre-commit` and `commit-msg`, for the main merge.
Projects requiring those checks should use their normal reviewed Git workflow.
Pending helper commits still run their hooks.
Linked folders on the apply, evidence or cleanup paths block the operation.
New reservations wait for the caller to retry after the project's apply finishes.
Deleting a chat keeps its open reservations. Once the helper chat is gone, a
new chat of the same account in the same project can recover the lane. Calling
`lane_merge` without the ID returns 409 with the ID for that owner. Review the
work, then use the ID to run the normal verified apply. Completion releases
the claims. If a legacy chat was deleted before ownership was recorded,
startup releases its file reservations. The worktree stays available for
inspection and no other account can apply it through the lane tools.

Body `{"conversation_id": N, "lane": "...", "commit_pending": false}` (`commit_pending` is optional: when
`true`, the helper's remaining uncommitted files, not the Unity noise, are first committed on the lane
branch with the message "Commit pending helper work in lane <lane>"; the commit is given back when the
merge does not happen). Editor mode merges a finished Unity lane's committed branch into the
user's current branch (using UnityYAMLMerge for Unity YAML extensions when found next to the project's
editor, otherwise plain git), discards the lane's Unity settings noise (`ProjectSettings/*`, `Packages/packages-lock.json`, Temp/, Logs/ ...)
only after git merged the branch, and removes the lane and its branch on `"merged"` or `"empty"` (its
pictures, videos and playtest captures that no commit holds are copied first to
`<project>/Library/GamachineCaptures/lanes/<lane>/<UTC time>/`). A lane folder that cannot be removed stays
with its branch: the result says the merge is done and names the folder (`cleanup_error`); nothing retries it,
it can be deleted after Gamachine restarts. If the helper is no longer running and only the lane editor's stop is in progress, the call
waits up to 60 s for the stop to finish before merging. Requires a running turn of the chat.

- 200 `{"result": "merged" | "empty" | "conflict" | "refused", "files": [...], "text": "..."}`:
  - `"merged"`: lane commits merged with `--no-ff`, lane worktree and branch removed. For editor lanes, `text` directs the agent to run `refresh_unity`.
  - `"empty"`: lane had no commits ahead of `HEAD`; lane worktree and branch removed.
  - `"conflict"`: merge aborted with `MERGE_HEAD` cleared; nothing changed in the user's branch or the lane (nothing cleaned, copied or committed); `files` lists the unmerged paths, lane and branch stay.
  - `"refused"`: nothing changed in the project or the lane (nothing cleaned, copied or committed; lane and branch stay). `kind` says why when it is one of: `"uncommitted"` (non-noise files in the lane, `files` lists them; `commit_pending` commits them), `"unmerged"` (the lane holds an unfinished merge the helper must resolve; `files` lists the paths), `"main_dirty"` (the user's folder has a modified, staged, untracked or ignored file, or a file/folder clash, at a path the merge would write; `files` lists them), `"commit_failed"` (the `commit_pending` commit failed, git's error in `message`). Without a `kind`: editor process still running, lane HEAD detached or off `gamachine/<lane>`, lane already removed by a concurrent merge, or git refused the merge.
- 400 (`bad_lane`): invalid `lane` name.
- 400 (`no_project`): no workspace/Unity project is open for the user.
- 404 (`unknown_lane`): no registered lane or git worktree at `<project>/.gamachine/lanes/<lane>`.
- 409 (`lane_busy`): a sub-agent mapped to the lane is still `running`, the editor stop timed out, or the lane editor state is `starting` or `ready`.

## GET /agent-settings/script-tool, PUT /agent-settings/script-tool

GET answers `{"enabled": true}`; PUT takes `{"enabled": false}` and answers the stored value
(400 when `enabled` is not a boolean). Stored as app setting `script_tool_enabled`; unset means on.

Off: Claude sessions do not mount the in-process `gamachineScript` server and get no run_script guide
line; Codex, agy, Cursor, Copilot, OpenCode and Kimi get no guide line and their unityai server does
not register run_script: every spawned CLI's env and every unityai entry the app writes carry
`GAMACHINE_SCRIPT_TOOL=0`, with or without a chat id. Off also hides the `script-tool` harness note
(harness_search / harness_read). The setting is read when a session or a CLI turn starts: a live Codex
session or a kept agy process keeps its tools until its next start (a new chat, a model switch, an app
restart). A Claude chat's harness server entry changes with the switch, so its session is rebuilt at its
next turn and follows the setting from then on.

## GET /conversations/{id}/queue

The chat's user messages accepted for a later turn and not yet taken by one, in the order they run:

```json
{"conversation_id": 12,
 "queue": [{"id": 881, "text": "and the tests too", "created_at": "2026-11-25 21:40:03", "order": 1}]}
```

`id` is the message id (the same row `/conversations/{id}/messages` returns); `created_at` is its
timestamp. Only user-origin inputs are listed (not sub-agent results or other background inputs).
These are stored inputs: a message whose window closed while it waited, a sub-agent's messages from its
main agent. A `/chat-stream` request that is still open and waiting at the chat's gate (it got the
`turn_queued` status) is not a stored input and is not listed; closing that request queues its message
here.

## DELETE /conversations/{id}/queue/{input_id}

Remove from queue. The pending mark and the message row are deleted in one transaction, so a withdrawn
message never runs and leaves the chat history.

- 200 `{"status": "withdrawn", "id": 881, "queue": [...]}` (the queue after the removal).
- 409 `{"detail": {"code": "claimed", ...}}`: a turn has already taken it (it runs or ran).
- 409 `{"detail": {"code": "not_user", ...}}`: a pending input that is not a user message.
- 404: no such message in this chat.
