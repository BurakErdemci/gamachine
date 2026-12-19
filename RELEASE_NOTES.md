<!--
  ⚠️ THIS FILE IS MAINTAINED BY HAND and goes stale easily.
  `.github/workflows/release.yml` publishes it as the BODY of the draft release
  (`body_path: RELEASE_NOTES.md`). On 2 Aug 2026 it still held v2.2.0's text; had
  the release job run, v2.3.0 would have shipped the previous version's notes.
  ▶ BEFORE cutting a release: move the top section of `CHANGELOG.md` here.

  Written in English on purpose: the release page is where a stranger lands at the
  moment they download. (This comment is invisible on GitHub.)
  Images use absolute URLs pinned to the tag: a release body does not resolve
  repository-relative paths.
-->

## Gamachine v4.2.0

> 🍎 **macOS (Apple Silicon):** `Gamachine-4.2.0-arm64.dmg`
> · 🪟 **Windows:** `Gamachine-Setup-4.2.0.exe`

**Windows:** the installer is not code-signed, so SmartScreen warns on first run.
Click **More info**, then **Run anyway**.
**macOS:** the app is signed with a Developer ID and notarized by Apple, so it opens
without a warning.

**On a Mac with 4.0.0-4.0.3?** Install 4.2.0 by hand from the dmg, once: those versions
cannot verify the new Mac update signature. From 4.0.4 on, the app updates itself.

**Coming from v3?** v3.2.0's update notice only opens the release page, so install
4.2.0 by hand.

---

Link two Gamachine apps to coordinate work in a shared project, and run Unity helper lanes with one editor by default. This release adds GPT-6.3 Astra for Codex, Gemini Helium for Antigravity, file attachments in chat, and the fixes from 4.1.1.

### Team link
- **Pair two Gamachine apps from Settings → Team.** One computer hosts the link and the other joins through the existing remote relay. Each teammate chooses the local project to share. The host needs remote control enabled and approves the join after comparing the pairing code.
- **Send a note to a teammate's agent.** `team_chats` lists the shared project's main chats with their titles and busy status, and `team_send` adds a labeled note to the receiving chat. Notes can start an idle chat. Turn off “Let teammate messages wake chats” in Team settings to leave them queued for the next turn. Limits on how often agents can send notes and how far replies can chain keep the exchange bounded.
- **See who is working on which files on the team board.** The host keeps the shared board. Agents can claim project paths with `team_claim`, see conflicts with existing claims, and release their paths with `team_release`. Both teammates can see the board in Settings → Team and release entries from their side. Claims are advisory and expire after six hours without a refresh.

### Unity: one editor for everyone
- **Helpers in Unity lanes use one shared editor by default.** Each named lane still gives its helper a separate Git working copy. The main agent uses your project's Unity editor to verify changes as they are applied. Choose `lane_mode="editor"` when a helper needs scene tools or playtests in its own batch-mode editor.
- **Reserve files for each lane before work starts.** `agent_start` accepts project-relative paths in `claimed_files`. An asset and its `.meta` count as one reservation, and an overlapping reservation reports which lane already owns the path. New reservations can be retried after a lane apply finishes.
- **Check lane C# before opening it in Unity.** `compile_check` uses the main project's cached Unity compiler inputs to check the lane. It reports C# diagnostics or says `unity_needed` when the inputs cannot support a reliable check. A `no_errors_found` result is preliminary. A clean compile and reload in Unity are still required before testing or merging.
- **Apply lanes in order through your project's Unity editor.** `lane_merge` uses the lane's operation ID and commits the verified changes only after Unity reports a clean compile. Changes to Unity inputs in the main project can stop an apply. If verification fails, Gamachine rolls back the provisional changes and keeps the lane for another try. Edits you make during verification are preserved, and unrelated staged files stay staged. The main merge skips normal Git commit hooks. Pending helper commits still run their hooks.
- **Recover a lane apply after an interruption.** Retry with the same operation ID to recover an interrupted apply or replay its completed result. Deleting a chat keeps its open reservations, and another chat in the same account and project can recover the lane once the helper chat is gone. If a legacy lane has no recorded owner, stale reservations are released and the lane is kept for review. If capture copying fails, the lane and its captures are kept.
- **Run several prefab playtests in one Play Mode session.** Pass up to ten prefab fixtures to `run_playtest`. Eligible fixtures run side by side in separate physics scenes, and fixtures that require isolation run alone. Results are returned in input order and can be followed by job ID.
- **Lanes with their own editor leave your editor settings alone.** On Windows, batch editors use separate EditorPrefs from Unity 2021.3 onward. Reopening a lane refreshes its MCP settings and respects a disabled MCP switch.

### Models
- **GPT-6.3 Astra is in the Codex model list.** It is available as a Codex subscription model.
- **Gemini Helium is in the Antigravity model list.** It offers Low, Medium, High and Extra High effort and is the recommended Antigravity model.
- **Gemini 4 Argon and Gemini 3.8 Flash are gone from the Antigravity list.** Antigravity no longer offers them. Chats saved with Argon continue on Gemini 4 Carbon, and chats saved with 3.8 Flash continue on Gemini Helium. Antigravity chat titles are now written with Gemini Helium.
- **Model lists drop models their providers retired.** Codex no longer lists GPT-5.5, GPT-5.4, GPT-5.4 Mini, GPT-5.6 Sol or GPT-5.6 Terra. Copilot no longer lists Claude Fable 5, Claude Opus 4.8, Claude Haiku 4.5, GPT-5.5, GPT-5.4 Mini or Gemini 3.1 Pro, and it adds Claude Sonnet 5.5, GPT-6.3 Astra and Gemini 4 Hydrogen. Chats saved with a retired model continue on the replacement the provider names, and retired Gemini API, Groq and DeepSeek model IDs are sent as their current replacements.

### Chat and attachments
- **Attach documents and other files to a chat.** Pick, drop or paste files on desktop or on the phone remote. A message accepts up to ten files, with up to 30 MB per file on desktop and 20 MB of files per message on the phone. The phone also checks the size of the whole message, including images and video, and keeps your draft if it is too large.
- **File attachments follow the chat through queues and workspaces.** Desktop picks work in Docker chats. Files can also be staged with no project open. Staged files are cleaned up when the turn ends, malformed data is rejected, and a disconnected queued request reports files that were never delivered.
- **Agents can send downloadable files with `send_file`.** The agent shares a copy of up to 30 MB with an optional caption. File cards offer downloads on desktop and the phone remote, previews for small text files and inline playback for verified audio. The older text-only remote shows a file chip.
- **Stored chat files are cleaned up more reliably.** Gamachine sweeps interrupted copies and orphaned files. Chat cleanup removes links to storage folders and preserves their targets, including on macOS and Linux. Displayed file names strip text direction controls.

### Helpers and providers
- **The helper strip starts collapsed.** Its badge counts the visible helpers and flags helpers that need attention. Clear hides finished helpers, and the toggle keeps keyboard focus when the strip opens or closes.
- **Close a Claude helper's idle session while keeping its chat.** `agent_close` can close finished, stopped or interrupted Claude helpers. `agent_list` shows which sessions are live, and the idle sweep can close them sooner when free RAM drops below 2 GB. Gamachine confirms the CLI has exited before reporting release and can finish closing captured helper processes when Windows' normal shutdown command fails.
- **Claude background agents keep their results and approval cards in their chat.** A finished task shows one result, including when it finishes between turns, and a detached reply can still appear after the chat runner exits. A live background agent can own computer-use and Unity tool approval cards while its chat is between turns.
- **Antigravity (agy) chats use a separate profile by default.** Chat launches leave out global MCP servers and plugins by default, and chat resume IDs stay with their profile. Usage checks on macOS and Linux also run without global MCP servers. Set `GAMACHINE_AGY_GLOBAL_MCP=1` to use the original chat profile.
- **Gamachine's tools load together in Claude and Codex chats.** Claude uses the `gamachine` server for its chat tools, and Codex uses `unityai`. If `unityai` is disabled in Codex, enabled browser and computer tools still load through separate servers.
- **Helpers get shorter instructions for routine Unity work.** The built-in guide points them to `batch_execute` for related Unity actions and `run_script` for repeated calls.

### Browser and Unity tool replies
- **Browser snapshots and screenshots start with previews.** `browser_snapshot` returns up to 2,000 characters and 25 controls by default and keeps Unicode characters whole when trimming text. Use `full: true` for more detail or set explicit text and element limits. Browser screenshots default to a 768 px preview.
- **Unity compile replies show up to five warnings by default.** `compile_status` and `refresh_unity` still report the total warning count. Pass `include_warnings=true` to see all warnings.
- **Unity editor screenshots start at 768 px.** Agents can ask for a larger capture using `full=true` with `capture_unity_screenshot` or `max_size` with `unity_window_capture`.
- **Play runs return a short summary and a final preview.** Batch summaries keep the final capture paths as runs finish. Ask for `full=true` on the same job to get timelines and available images, including the contact sheet and last frame on API models. Use `play_bench` to time a run without camera or capture work.

### Setup and CLIs
- **Install Claude Code without Node.js.** The Claude Code install button now runs Anthropic's native installer on Windows and macOS, so Node.js is no longer needed for it.
- **Windows sets up Node.js for npm-based CLIs.** When npm is missing, the install first adds Node.js LTS through winget. Without winget, Gamachine asks you to install Node.js from nodejs.org.
- **The CLI list sees new installs without a restart.** Refresh and every install reread PATH from Windows, and Gamachine also looks for agy in its default install folders.
- **Antigravity usage checks no longer open a Google sign-in tab on Windows.** When agy keeps its sign-in in a file instead of the Windows credential store, usage checks, chat titles and chat profiles now receive that sign-in, so the usage meter works without a new tab every few minutes.

### Also in this release (from 4.1.1)

#### Unity lanes
- **Lane merges preserve helper work outside `Assets/` and `Packages/`.** Only Unity and IDE output is treated as cleanup noise, and it is cleaned after a successful merge.
- **Conflicts are reported before a merge writes anything.** The reply lists blocking edits, untracked or ignored files, renames and file/folder clashes.
- **Uncommitted helper work is reported.** Use `lane_merge` with `commit_pending` to commit it. An unfinished Git merge must be resolved first.
- **Screenshots and play-test captures are kept.** Lane cleanup saves them under `Library/GamachineCaptures/lanes/` in your project.
- **The helper's CLI closes before its lane folder is removed.** If removal still fails, the merge stays done and the reply names the folder left behind.

#### Helpers
- **Live status shows what helpers are doing.** It names MCP calls, drops stale calls from the current step and shows how long Unity has been opening a lane or why startup failed.
- **The helper tab has its own close button.** It returns you to the previous tab. The helper strip stays above the chat, even when the chat is empty or scrolled, and remembers whether it is folded.
- **A finished Claude helper gives its memory back.** Stop it or leave it idle for five minutes to release its session. `agent_message` can resume it. Helpers with active or queued work are left running.
- **Step summaries count browser and script steps under their own labels.**

#### Web remote
- **The agent's browser shows on the web remote.** The Browser tab shows a read-only live preview with the address bar and Stop. Captures run while the tab is visible and resume after a hung capture.
- **`/compact` can finish on the web remote.** A request can allow up to 180 seconds, and the desktop finishes compaction if the remote disconnects.
- **Chat images stay put on the web remote.** The updated page keeps images from reloading and making the thread jump on each update.

#### App
- **Wide tables scroll sideways.** Words stay whole in narrow chat panels.
- **The computer live view opens for actions that touch the screen.** Reading the clipboard or window state leaves the current view in place, and screen actions let you stay in the browser view when it is open.

#### Agent browser
- **`browser_fill` types into rich text editors.** It reads back what landed and reports `editor_rejected_input`, `reformatted`, `page_changed` or `focus_moved` when those cases occur.
- **`browser_snapshot` can report omitted elements.** Use `max_elements` to request up to 2,000. The 4.2.0 preview defaults above apply.

Everything in [v4.1.0](https://github.com/BurakErdemci/gamachine/releases/tag/v4.1.0) is included.
