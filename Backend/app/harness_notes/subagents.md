---
title: How do I start sub-agents on other CLI models and get their results?
keywords: alt ajan, ajan başlat, paralel ajan, yardımcı ajan, şerit, sub-agent, subagent, agent, delegate, worker, parallel, background helper, agent_start, lane, worktree, lane_merge, operation id
covers: agent_models, agent_start, agent_message, agent_stop, agent_close, agent_list, agent_result, lane_merge
---
A supported CLI chat can start background helpers on connected CLI models. Depth 1 means a helper cannot start its own helpers.

## Start, guide, and close

- agent_models lists usable CLI models and effort levels. Check readiness before calling agent_start(model, brief, effort="auto", name=""). Give the helper a standalone brief with its task, file scope, and report.
- agent_message(agent_id, text) queues a follow-up at the next tool boundary, falling back to the end of the turn, or resumes a finished helper. agent_stop stops its active turn, clears queued messages, and rejects its open cards.
- agent_list shows live progress such as waiting_approval or "no activity for N min", plus whether the CLI session is open. Check on demand and never poll it in a loop. agent_result returns the latest full report or live progress. Read errors such as "quota exhausted" there.
- agent_list includes memory fullness when the provider supplies a measurement. When a result warns that a helper's memory is nearly full, give a fresh helper a brief with completed work, open work, files and decisions for any follow-up.
- Each turn reports automatically. A helper waiting for its background work (waiting_background) is still running. Wait for its next report before merging its lane.
- The Fuse holds results after 10 automatic parent turns without progress. A helper completing its assignment for the first time, a new commit in the workspace or lane, or a user message resets the limit. The user can choose Continue while helpers run. After Stop, only a user message in the parent or Continue releases results.
- agent_close releases a finished or interrupted helper's session. It refuses a running helper. Idle sessions for CLI providers can also be released after five minutes, sooner under low memory. Live background work can defer release. Close one when you will not follow up and keep it open if a follow-up is likely. agent_message can resume a closed helper.
- Helper cards carry the parent chat and helper label. The usual approval rules apply. Stopping the parent stops its running helpers. After restart, an interrupted helper waits for agent_message.
- Use mcp__gamachine__agent_start in writable Claude chats and unityai for other supported CLIs.

## Share the editor or use a lane

When play or scene_visit reports an editor queue position, retry at the suggested interval. The place expires after 60 seconds of silence. Stop your game before ending your turn. If the editor reports an abandoned game and you are first, call play_session(action="stop") and retry once Unity confirms it stopped.

Ask the user before assigning several writers to one worktree or opening lanes. Give helpers distinct paths. For different scenes in the main Unity editor, use scene_visit. For independent playtests, use separate prefabs and one run_playtest(fixtures=[...]) batch in the main editor.

- agent_start with lane="<name>" makes a Git worktree under .gamachine/lanes/ in a Unity Git root with a commit. Named lanes default to editorless. Use claimed_files to reserve paths per helper. An asset and its .meta share ownership. If another lane owns a file, continue the original helper or agree on ownership before editing.
- In an editorless lane, commit code and use compile_check for preliminary diagnostics. The main editor still needs to confirm the compile. Run scene checks, play tests, and captures there after the merge verdict.
- Use lane_mode="editor" only when the main editor cannot serve. Pass editor_reason. The separate editor uses ~6 GB RAM plus headroom, a Unity license, and time to import. Use it for work needing real isolation before merge. It closes after a helper turn and can reopen on agent_message. After merging an editor lane, refresh Unity yourself.

## Apply a lane

- Call lane_merge with lane and, for editorless lanes, operation_id from agent_start. After continuing a merged helper, use the new operation id from agent_message or agent_result.
- Editorless merges run in order. A conflicting main edit, overlapping local work, another lane's reservation, or an unfinished merge can block application. Keep unrelated local changes intact. Resolve the named conflicts before calling again.
- The helper should commit its work first. commit_pending=true can commit eligible pending work, but cannot resolve an unfinished merge or include protected provider configuration.
- Editorless application checks Unity before publishing. On a failed verdict the lane stays and provisional changes are restored when safe. Read the result before testing or retrying. A completed operation id can return its saved receipt.
- Merge results can also give a path to retained pictures and videos. If cleanup cannot remove the lane, the result names the retained folder and reason.

Sources: Backend/app/agentic/subagents.py, Backend/app/unity_lanes.py, Backend/app/routes/subagent_routes.py, Backend/app/unity_ai_mcp/tools/agent_tools.py, Backend/app/unity_ai_mcp/chat_tools.py.
