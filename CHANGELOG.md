# Değişiklik günlüğü

Bu dosya kullanıcıya görünen değişiklikleri taşır. Tam geçmiş için `git log`.

> ℹ️ **8 Ağu 2026'dan itibaren yeni girdiler İngilizce yazılıyor.** Sebep: bu
> dosyanın en üst bölümü `RELEASE_NOTES.md`'ye taşınıyor ve orası yabancı bir
> kullanıcının indirme anında gördüğü sayfa. Eski girdiler olduğu gibi bırakıldı —
> geçmişi yarım çevirmek, tek dilde bırakmaktan da iki dilde bırakmaktan da kötü.

## v4.3.0 — 30 December 2026

Agents can now build a good-looking place in Unity by writing the program that makes it, look at it from many sides in the same call, and keep what you changed by hand. The chat shows the agent and its helpers at work, live. Write while an agent works and it reads you at its next step. You can open the whole crew full screen, write to any helper, and see at a glance what a chat changed in your project. Long chats stay fast, and the window opens while the rest is still starting.

### Making scenes in Unity
- **Compile, run and look in one step.** An agent can hand Unity a piece of code and get back the compile result, the outcome and pictures of the scene. Long builds of up to about four minutes return their result instead of losing the connection.
- **A scene program that respects your hands.** Gamachine ships a small project template with which an agent builds a prefab from code and updates it in place. What you moved, added or referenced in the scene stays, and the report names it. If the program cannot be sure, it removes nothing.
- **Unsaved work is safe.** Prefab tools refuse to write a prefab you have open with unsaved changes. A material change saves that material and leaves your other unsaved assets alone.
- **Notes on making a place worth looking at.** Agents read how to start with one frame, name the weakest thing and fix it, together with the traps where Unity ignores a setting without a word.

### Seeing and playing the game
- **Up to twelve views in one call.** An agent can look through the game camera, from any point it chooses, or from random places a player can really reach. Random places show the dark corners that chosen angles hide.
- **Pictures in the size the agent asks for**, independent of the Game window, and proven to be a fresh drawing instead of an old frame. UI Toolkit panels are in the picture too.
- **Settings that do nothing are named.** When shadows, post-processing, a sky, baked light or a material value has no effect in the picture, the reply says which one and why.
- **Motion is measured while the game plays.** Sliding feet, sudden jumps, shaking, falling and stuck characters are reported, with a picture of the moment where possible.
- **Invisible walls are found.** Things that stop the player where nothing is drawn are listed.
- **Shorter replies.** A long test run no longer fills the chat; the complete data is in a file the agent can open.

### A chat that shows what is going on
- **One line says what the agent does now, in plain words**, and finished steps stay where they happened in the answer.
- **Play tests appear as one card** with the result, the time and the pictures.
- **Cards you decided fold into one line** and keep your choice, also after a restart.
- **Answers are written at an even pace**, a message you send flies to its place, and pictures open without pushing the text around.
- **The agent's browser and computer appear live in the chat.** A card shows the page or the window while the agent works in it. Open it and it moves into the side panel, whole and at a readable size.
- **More CLIs show their steps.** Copilot, Cursor, OpenCode and Kimi Code report what they do step by step, like Claude Code and Codex.
- **A Codex turn that ends without an answer says why.**

### Writing while the agent works
- **Your message reaches the agent during its work.** Press Enter while it is busy and it reads your words at its next step, in the same turn. A command that is running is not cut.
- **Take it back, stop or go first.** The up arrow puts waiting messages back in the box, Esc stops the agent and runs what is waiting, and Ctrl+Enter sends now. On Claude Code, sending now lets a running command continue in the background; on the other agents it ends the current turn.
- **Messages survive a restart.** What was waiting when Gamachine closed runs once it is back, and the agent is told that interrupted work was already tried, so that it does not start it again by itself.
- **It shows where it was read.** A message that waited appears at the point where the agent got it, on the computer and on the phone.
- **Work the agent starts by itself is visible.** When a chat continues on its own, its text and memory gauge move live, without reopening the chat.

### The crew
- **Every agent has a small robot** that acts out what it is really doing: reading, writing, playing your game, waiting for you. Helpers stand beside the agent that called them and hand over their result when they are done.
- **Helpers are branches of their chat.** The chat list shows them under the chat that started them. Press one to read its whole conversation in the middle of the window.
- **The whole crew, full screen.** Press a robot to see everybody at once: what each was asked, what it is doing, the last picture it saw, the card that waits for you, and Stop for one or for all.
- **Write to a helper yourself.** A helper's conversation and the crew screen have a message box. The helper reads your words at its next step, and the main agent is told what you wrote.
- **See how full each helper's memory is**, and what it is waiting for. Antigravity, Kimi, Cursor and Copilot do not report this, so their helpers show no gauge.
- **Long helper work is not cut off.** A helper that waits for a build or a test in the background says so and reports when it is really done. If that work is lost, the main agent is told instead of waiting forever.
- **Old helpers clear themselves away.** Finished helpers leave the list after a while. Their steps are deleted after 30 days, their results stay. Settings → General changes the time or turns it off.

### The side panels
- **Files starts with this chat.** The last picture of your game, then the files this chat and its helpers changed, with the lines added and removed. Other changes in the project are folded by folder.
- **Go through the changes one press at a time.** A changed file opens where it changed, and the next file is one press away.
- **Your unsaved words are safe.** When an agent writes the file you are editing, the editor says so and lets you choose instead of replacing your text.
- **Errors come to you.** A new Unity error shows on the strip below the panel, and a press leads to its line.
- **The chat list tells how a chat ended**, groups chats by day and can be searched.
- **A new first tab for the browser:** an address field, the local pages running on your computer, the sites you open most and the documentation of your project's Unity version.

### When an agent uses your computer
- **A light shows where it works.** It runs around the one window the agent uses in the background, and around the whole screen while the agent has your mouse or keyboard. You can turn it off in Settings → Computer.
- **A small plate at the top of the screen** says which agent it is, what it is doing and who has the mouse, with a Stop button that is always there.
- **Agents can work in any Unity window**, including dialogs and tool windows, under the same confirmation rules for risky steps.

### Connecting to Unity
- **One press connects.** If Unity is closed, the switch opens your project and links up by itself. A card under the switch says where it is, and folds into one line while you keep working.
- **A project you left connected connects again by itself** when you open it. Gamachine never opens a closed Unity for this.
- **Unity stays in the background while an agent plays (Windows).** You can keep typing in another window; Unity no longer takes the keyboard when a play test starts or runs.
- **Agents take turns in the shared editor in order**, and get their scenes back afterwards. A place held by an agent that is gone is freed.
- **It says what it does to your project.** The first time, Gamachine names the package it adds and where it lives.
- **Every hold-up comes with its one button**: a Unity window waiting for an answer, another project open, a missing Unity version, a script error in the project. Giving up is always possible and never closes your Unity.

### Speed
- **The window opens while the backend is still starting**, and starting no longer waits for services you do not use.
- **Long chats stay smooth.** Only messages near the visible part are drawn, and unchanged rows are left alone while an answer comes in.

### Safer by default
- **Opening a project runs nothing it brings along.** Gamachine reads a project's Git state without starting hooks, filters or other programs the project's own settings name.

### For the agents
- **Shorter, corrected instructions.** The text every agent reads from the Unity server is a third of its old length, and statements that no longer matched the tools are fixed.
- **A way back after a crash.** Agents know how to reopen a Unity editor that crashed, without starting a second one on the same project.

### Also in this release
- **New installs start on Claude Opus 5.6.** If you already picked a model, nothing changes.
- **Codex can read the files you attach on Windows.**
- **A stopped turn says it was stopped** on every agent, and a Codex start that gets no answer names the step that failed.
- **The top bar keeps the model, the Unity state and the approval mode readable** in a narrow window.

### Known, not fixed
- Agents other than Claude Code and Codex read a message during their work only when they use one of Gamachine's own tools. Otherwise they read it when the turn ends.
- A message handed to the agent at the very moment Gamachine closes can reach it twice after the restart.
- Stop pressed while an agent is still starting on a waiting message can have no effect. Press it again once the agent is running.
- Keeping Unity in the background works on Windows only.

## v4.2.1 — 21 December 2026

Sign in to every CLI from inside Gamachine, install Codex and the other npm-based CLIs without installing Node.js yourself, see the videos, pictures, PDFs and 3D models your agents send right in the chat, let several agents build scenes in the one Unity editor you have open, and get steadier agent browsing, lane merges and message queues.

### Claude Opus 5.6 and Sonnet 5.6
- **Pick Opus 5.6 or Sonnet 5.6** with Claude Code or an Anthropic API key. Gamachine uses the new models' prices for API chats.
- **Turn a connector on or off while Claude is working.** With an Anthropic API key, the new models can refuse a reply whose tools changed halfway; Gamachine now prepares the conversation so the reply can go on.

### Sign in from the app
- **Gamachine shows whether each CLI is signed in.** Claude Code, Codex and Antigravity report signed in, signed out or unknown in the model menu and in Settings → Models. Every installed CLI that is not confirmed signed in offers **Sign in**.
- **Sign in without opening a terminal.** Sign in opens a panel with a built-in terminal that runs the CLI's own sign-in command. Finish in the browser window it opens, or paste a code when asked. The panel checks the result, closes itself after a confirmed sign-in, and offers Retry or Open in external terminal otherwise.
- **Recover from an expired sign-in in the chat.** When Claude Code or Kimi reports that its sign-in expired, the failed message shows **Sign in again**. The chat unlocks as soon as the CLI is signed in.
- **Antigravity no longer opens sign-in tabs in the background.** While Antigravity is signed out, Gamachine skips its usage check and chat titles instead of starting it, and Settings shows it as signed out.
- **An old Antigravity copy no longer hides the current one on Windows.** Gamachine follows the order of your own PATH, so sign-in status and usage come from the same `agy` your terminal runs.

### Install CLIs without Node.js
- **Gamachine now ships its own Node.js (v24 LTS).** Installing Codex, and on Windows Copilot and OpenCode, works on a computer without Node.js, WinGet or administrator rights. CLIs installed this way live in Gamachine's own folder and are found by the app and its terminal. A Node.js you installed yourself keeps priority.
- **Install results are honest.** The install window reports success only when the install succeeded, on Windows and macOS.

### Files in the chat
- **Videos and pictures an agent sends show up in the chat itself.** Play a video on its card, or click a picture to enlarge it.
- **PDFs and 3D models have previews too.** A PDF shows its first page and opens in a page-by-page reader; a 3D model opens in Gamachine's model viewer.
- **Pictures you attach open at full size.** Click the thumbnail in the message box, in a sent message or in the queue.
- **The browser remote loads sent files one at a time.** Files over 8 MB wait for your click.

### Agent browser
- **Pages and popups behave at any window zoom.** The browser view keeps its bounds when the app is zoomed, popup-started downloads finish without native dialogs, and paused popup downloads are cancelled when their opener closes.
- **Refused local pages say why.** The agent and the panel see which origins a local page was refused, once per document.

### Several agents, one Unity editor
- **Agents edit their own scenes in the editor you already have open.** An agent sends its whole edit in one go. Unity opens that scene alone, applies the steps, saves only that scene, gives the agent a picture of the result and puts your scenes back. If a step fails, nothing is saved.
- **Two agents can work on the same scene.** Each edits its own copy and publishes it back; Unity's own merge tool combines the changes, and a conflict leaves both files untouched.
- **Agents do not get in each other's way.** A scene belongs to the agent working on it, and while one agent plays the game the others wait. Your unsaved scene changes are never touched: a visit is refused until you save them.
- **Closing one Unity no longer cuts off the others.** An editor that quits leaves the shared Unity server running.

### Approvals
- **Safe Auto asks only before critical commands.** Terminal commands are judged by what they do, so reading, searching, building, testing and committing run without a card. Deleting, publishing, installing, stopping programs and hidden code still ask, however the command is written.
- **Helpers' questions and approval cards appear in the main chat.** Each card names the helper that asks; before, they were not shown on the desktop and timed out.

### Unity lanes
- **Lane merges accept new assets that Unity gives meta files**, survive interruptions without losing your concurrent saves, and keep customized script importer settings.
- **Lane merges work on Unity 6000.0 projects.** Unity reordering `packages-lock.json`, or listing Gamachine's own package in it, no longer blocks a merge, and a refused merge names the files behind it.
- **Your own uncommitted work no longer blocks a lane merge.** Files you had changed or added before the merge stay exactly as they are, stay uncommitted, and are named in the result. A file that changes during the merge still stops it.
- **Lanes check their C# on Unity 6000.0 without opening an editor.** Without a usable player build, Gamachine checks editor code only and says so in the result.
- **Gamachine's own provider files stay out of your repository.** They no longer add lines to a lane's `.gitignore` or enter its commits.
- **A separate lane editor needs a stated reason.** Helpers share your editor by default; opening their own editor now requires saying why.

### Sessions and queues
- **Idle CLI sessions are released for every provider**, without touching background work, and a released Codex helper resumes its saved thread.
- **Queued messages are marked sent only when the provider takes them.** Queue identities survive a restart, and an abandoned queued opening comes back with its attachments.

### Known, not fixed
- A lane merge does not see changes inside a separate Git repository nested under `Assets`.
- Adding a file to an empty folder that Unity has not imported yet can refuse a lane merge. Let Unity import the folder, then merge again.
- Safe Auto judges the command that starts a script file, not the script's contents.
- A video in a format the built-in player cannot decode shows a message instead of playing; save it to watch it.
- 3D previews load only what is inside the sent file. Models that point to separate texture files open without them.
- If only an old Antigravity folder is on your PATH, Gamachine uses that old copy, as your terminal does. Update it or remove it from PATH.
- OpenCode always shows as signed in, and Kimi's sign-in status shows as unknown.
- The side chat has no **Sign in again** button; use the main chat or Settings → Models.
- The phone remote shows sign-in buttons, but signing in works only on the computer.

## v4.2.0 — 19 December 2026

Link two Gamachine apps to coordinate work in a shared project, and run Unity helper lanes with one editor by default. This release adds GPT-6.3 Astra for Codex, Gemini Helium for Antigravity, file attachments in chat, and the fixes from 4.1.1.

Version 4.1.1 was never published as a release. Its changes ship in 4.2.0.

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

## v4.1.1 — 2 December 2026

Fixes from the first days of real use of helpers and Unity lanes, helpers that give their memory back, a working `/compact` and the agent's browser on the web remote, plus fixes to the agent browser tools and the computer live view.

### Unity lanes: nothing of yours or a helper's is lost
- **A lane merge no longer deletes a helper's new files outside `Assets/` and `Packages/`.** 4.1.0 treated them as Unity noise and removed them, even when the merge was refused. Now only Unity and IDE output (`Logs/`, `Temp/`, `UserSettings/`, `obj/`, `Library/`, project files at the root and similar) counts as noise, and it is cleaned only after a merge that really happened.
- **A refused or conflicted merge changes nothing,** in the lane or in your project. Your local edits, untracked or ignored files, renames and file/folder clashes at paths the lane would write stop the merge before anything happens, and the reply lists the files.
- **Uncommitted helper work is reported.** A lane helper's result says when its lane still holds uncommitted files, and `lane_merge` can commit them for you (`commit_pending`); it refuses an unfinished git merge and never commits Unity noise.
- **Screenshots and play-test captures are kept.** When a merged lane is removed, its pictures, videos and Gamachine captures are copied to `Library/GamachineCaptures/lanes/<lane>/<time>/` in your project.
- **No more locked lane folders.** The helper's CLI session is closed before its lane folder is removed. If the folder still cannot be removed, the merge is done, the branch stays and the reply names the folder.

### Helpers
- **The live status tells the truth.** A call that finished long ago no longer shows as "now"; MCP calls show as `server.tool`; a lane that is still opening shows "Lane starting (Unity)" with the time so far, and a failed start says why.
- **The helper tab has its own close button** and returns you to the tab you were on; the helper strip stays above the chat, also in an empty chat and while you scroll.
- **The helper strip folds to one line** with the button at its right end, and remembers it. Folded, it keeps a short count and still shows every helper that is asking or failed.
- **A finished Claude helper gives its memory back.** Each Claude helper keeps a CLI process of about 0.7 GB. Stopping a helper that has finished now closes that process, and a finished or stopped helper left alone for 5 minutes is closed by itself. `agent_message` continues it on its stored session, and `agent_list` marks it "released; agent_message continues it". A helper with a turn running, queued messages or one still waiting for the lock is never closed.
- **Step summaries count browser and script steps under their own labels** instead of calling every MCP call a Unity step and a browser step a computer step.

### Web remote
- **The agent's browser shows on the web remote.** The Browser tab used to stay grey there; it now shows a downscaled live picture of the agent's tab, read-only, with the address bar and Stop. Pictures are taken only while the tab is visible, and a capture that hangs no longer freezes them.
- **`/compact` from the web remote finishes.** The page gave up after 20 s and the desktop after 30 s, so a longer summary showed an error and could leave the chat summarized but the Claude session full. A request now carries its own time limit to the desktop (up to 180 s, never shorter than before), and a compact runs to the end even when the remote connection drops.
- **The web remote page is up to date again,** so chat images no longer reload and make the thread jump on every update (fixed on the desktop on 4 November; the remote page had not been republished since).

### App
- **Tables no longer break words letter by letter** in narrow panels; a wide table scrolls sideways.
- **The computer live view opens only for actions that touch the screen** (clicks, typing, keys, scrolling, dragging, launching an app, menus), not for clipboard or window reads, and never pulls you away from the browser view.

### Agent browser
- **`browser_fill` types into rich text editors** (ProseMirror, Lexical and other contenteditable editors) through real input, reads the field back and reports `editor_rejected_input` instead of a false success. It refuses with `page_changed` while the page is navigating and `focus_moved` when focus left the field; a plain input that reformats the value (masks, thousands separators) reports `reformatted`.
- **`browser_snapshot` lists 100 elements by default** (was 300) so long pages no longer fill the agent's context; `max_elements` asks for up to 2000, and `omitted_elements` says how many were cut.

## v4.1.0 — 27 November 2026

Your main agent can now run a team: it starts helper agents on other connected CLI models, runs scripts that do many tool calls in one step, and in Unity it can give each helper a project copy and editor of its own.

### Sub-agents
- **A CLI main agent can start helper chats on other connected CLI models.** Claude, Codex, agy, OpenCode, Cursor, Copilot and Kimi can all be the main agent, and any connected one of them can be a helper. The agent picks a model and effort level, writes a self-contained brief and the helper works in the background in the same project folder. There is no fixed limit on how many helpers run at once.
- **Steer and stop.** The agent can send a running helper a message (it arrives at the helper's next turn boundary, never mid-step) or continue a finished one. You can also stop a helper yourself from the app or the phone; stopping refuses its open approval cards. Stopping the main chat stops its helpers, and deleting it deletes them.
- **Results arrive by themselves.** When a helper finishes, its report reaches the main chat and wakes it if it is idle; results that arrive together can share one turn, and `agent_result` gives the full report of a long one.
- **Watch what helpers are doing.** The chat shows each helper's model, status, the step it is on, steps done and failed, and its last line. A running helper that goes quiet for 90 seconds is flagged.
- **Approval cards say who is asking.** A helper's cards carry the main chat and the helper's name. The approval mode works as in any chat: Auto opens no card, Safe Auto decides by risk.
- **A fuse against runaway loops.** After 10 turns in a row started by helper results without a message from you, the rest wait. They go to the AI with your next message, or when you press Continue on the notice once the chat and its helpers are idle.
- **Helpers stay out of the way.** They do not appear in the phone's chat list. A helper cannot start helpers of its own, and a read-only turn cannot start or steer one. If the app restarts, a running helper shows as interrupted until the agent messages it.

### Unity lanes
- **Parallel Unity work without edit collisions.** Ask the agent to run helpers in lanes and each helper gets its own git worktree of your project, branch and a batch-mode Unity editor, so several helpers can change scenes and prefabs and run play tests at the same time. A new lane needs a few minutes for its first Unity import; the helper starts when its editor answers.
- **Merge with Unity's own YAML merge.** When a helper has finished and committed, `lane_merge` merges its branch into your current branch (scenes and prefabs go through Unity's YAML merge tool that ships with the editor) and removes the lane and branch. Unity's own settings and cache changes in the lane are discarded. A conflict, other uncommitted helper work or your local changes in files the merge touches stop it before anything is merged; a conflict lists the files so the helper or you can resolve it.
- **Your Unity setup is left alone.** Lane editors never stop your own Unity MCP server, and on Windows Gamachine puts back the last-project values Unity Hub had before a lane editor rewrote them.
- **What a lane needs.** The Unity project folder must be the root of a git repository with at least one commit, the project's Unity version must be installed with an active license (sign in through Unity Hub), and there must be 6 GB of free memory per starting lane plus 2 GB to spare (8 GB for the first one). When something is missing, the helper reports why its lane could not start. Lanes and `lane_merge` are for CLI main agents.

### Scripts that do the legwork
- **`run_script`: one program instead of a long string of tool calls.** The agent can write a short JavaScript program that calls Gamachine's tools, runs them in parallel with `Promise.all`, filters and counts big results, and returns the answer with a short summary of its calls. Big results no longer fill the chat's context.
- **Sandboxed, and every call is gated.** The program runs in a sandbox with no files, network or processes of its own. Every tool call inside it passes the same approval mode, risk check, Unity file rule and gates as a direct call. The chat shows the code and a summary of the calls it made.
- **On by default; you can turn it off** in the agent settings. Time limits depend on the agent's CLI (up to 600 s in Claude and Codex, 150 s in agy, 50 s in the others), and the tool description states the limit.

### Chat turns and Unity batches
- **One turn at a time per chat.** A message you send while a turn is running waits in line and runs in order (a Claude chat can also take it into the running turn). The chat shows your waiting messages and you can withdraw one before it starts. Helper results go through the same line, so they never collide with your messages.
- **`batch_execute` now works in Claude chats.** Several scene, component, prefab and asset steps go in one call. A batch that carries a C# script write or delete is refused with a note to use Write/Edit for `.cs` files.

### Scene writing mode
- **Choose how the agent builds your scenes, per Unity project:** Code (the agent may build layout from code at runtime), Mixed (systems in scripts, level layout in scenes and prefabs, tuning as Inspector fields) or Team (like a Unity developer in a team: everything the player sees lives in a scene or prefab, with code spawning only truly dynamic objects, data in ScriptableObjects, one prefab or additive scene per feature so teammates and parallel helpers do not edit the same file).
- **Mixed is the default.** The mode shows as a chip in the chat title and on the empty chat, and it shapes the agent's project guide. It is saved with the project, not the chat, and lanes follow their main project's mode.

### For agents
- New tools: `agent_models`, `agent_start`, `agent_message`, `agent_stop`, `agent_list`, `agent_result`, `lane_merge` (CLI main agents), `run_script`; `batch_execute` is allowed on the Claude chat path. `harness_search` answers questions about them.

## v4.0.4 — 25 November 2026

A macOS update fix on top of v4.0.3.

### Updates on macOS
- **Mac users on 4.0.0-4.0.3: install 4.0.4 by hand, once.** Download
  `Gamachine-4.0.4-arm64.dmg` and drag Gamachine to Applications. In those versions
  "Restart now" crashes the app instead of installing the update (Squirrel.Mac reads the
  whole 1.37 GB update into memory). Mac updates are signed with a separate key, so
  those versions cannot verify 4.0.4: they show "The new version’s signature could not
  be verified, so the update was not downloaded or installed." with a button to the release page instead of crashing. That dialog is
  expected; install from the dmg as described. 4.0.4 is the first version with the new
  Mac updater, so the first update that goes through it is 4.0.4 to 4.0.5.
- **The Mac app installs updates itself, without Squirrel.Mac.** After the signed
  manifest and the downloaded file's hash check out, the update is unpacked next to the
  installed app and must pass Apple's code signature check, carry Gamachine's developer
  ID and the expected version, and be accepted by Gatekeeper before "Restart now" or
  "Later" is offered. When the app quits, a small helper swaps in the new app and opens
  it ("Restart now"); if any step fails it puts the old app back and opens that instead.
  Choosing "Later" swaps the app when you quit and does not open it. The helper's log is
  `~/Library/Logs/Gamachine/update-swap.log`.
- **When the app cannot replace itself** (opened from the dmg, opened before being moved
  to Applications, or a folder your account cannot write to) nothing is downloaded and
  the release page is offered instead.

### Windows
- No change: updates install through the NSIS installer as before.

## v4.0.3 — 25 November 2026

A safety release on top of v4.0.2. Updating is recommended, above all if you use
Antigravity (agy).

### Approval modes
- **Two modes: Auto and Safe Auto.** Step by Step is gone. A saved Step by Step
  choice opens as Safe Auto, and so does an old phone page or desktop that still
  sends it. Without a UI secret (Docker, a reload worker) the mode is Safe Auto and
  cannot be changed, from the desktop or from the phone.

### Antigravity (agy)
- **Every agy tool call goes through Gamachine's gate.** v4.0.2 knew only agy 1.2.x's
  write tools, so on agy 1.5.x `write_file` and `edit_file` wrote files with no card
  in Safe Auto mode. The hook now sees every built-in call: reads pass, file writes
  get a card, commands go through the `unityai` bridge, and a tool it does not know
  is refused. If the gate's state cannot be read, the call is refused, not let
  through.
- **agy chats run at the same time.** A turn in one chat no longer waits for an agy
  turn in another chat to finish.

### Other CLI agents
- **Cursor runs in a home of its own** (`~/.unity_architect_ai/cursor-home`, with
  your existing chats linked in). Cursor CLI approves every MCP server it loads, so it
  now loads only Gamachine's servers and your project's `.cursor/mcp.json`, not the
  ones in your global `~/.cursor`. A project MCP server that reads files from your
  home folder sees this home instead. Measured on Windows; not yet measured on macOS.
- **OpenCode** denies every tool except reads and Gamachine's own servers. Your own
  deny rules in `opencode.json` are kept, per agent and per mode as well.
- **Kimi Code** denies its writing, command and agent-spawning built-ins, and a turn
  does not start until `config.toml` is read back with those rules in it (validated
  with `kimi doctor config`; the model's behaviour under them was not measured).
- **Claude Code one-shot runs** also deny the `PowerShell` tool, which could write
  files when only `Bash` was denied.

## v4.0.2 — 21 November 2026

A model update on top of v4.0.1.

### Providers
- **Codex: GPT-6.2 Astra and GPT-6.2 Sol** are in the model list. They need
  Codex CLI 0.171.0 or newer (`npm install -g @openai/codex`).
- **Antigravity (agy): Gemini 4 Neon and Orchestrator (Neon).** Neon's Low, Medium,
  High and XHigh levels are picked with the effort selector next to the model;
  Orchestrator (Neon) plans with Neon and implements with Hydrogen. They need agy
  1.5.14 or newer (`agy update`) and a paid Google AI plan.

## v4.0.1 — 15 November 2026

A maintenance release on top of v4.0.0.

### Providers
- **Antigravity (agy): Gemini 4 models.** The Gemini 4 tiers are picked with the
  effort selector next to the model, and Orchestrator (Carbon) is in the list. A
  model your subscription does not include now says so ("your subscription does not
  support this model") instead of showing agy's raw unknown-model error, in normal
  and side turns. Saved Gemini tier choices move to the new selector by themselves.
- **Kimi Code.** Gamachine now runs the current Kimi Code CLI (2.5.x): the command
  line, the output it reads and the model names (`kimi-code/k3`,
  `kimi-code/kimi-for-coding` and their variants) follow it, and an older saved
  Kimi model moves to its new name. K3 models get Low/High/Max effort. Gamachine's
  tools reach Kimi through Kimi's own `mcp.json`, next to your own servers, which
  are kept; if Gamachine has to replace an entry under one of its names, your file
  is first copied to `mcp.json.gamachine-backup`. Outside Gamachine these entries
  stay silent. A turn that fails after Kimi has started answering now ends with an
  error instead of looking finished, and "not logged in" and "model not
  configured" get clear messages. Not yet tried with a logged-in Kimi account.
- **Cursor.** While Cursor's agent was updating itself, Gamachine could pick the
  half-unpacked update and fall back to a slower start path; it now uses only a
  complete installed version.

### Agent context
- The agent guide is sent once per chat session (and again after the provider
  compacts or loses its context), and the mode and Unity notes only when they
  change, instead of on every message. This shortens every turn for Claude, Codex,
  agy and the CLIs that resume a session.
- When a turn ends with an error, is cancelled or is stopped, the next message
  carries the guide, the notes and, on a first turn, the chat history again, so a
  failed turn can no longer leave the agent without the step-mode rule or the
  earlier conversation.

### Video
- A video dropped on the message box is attached like a picked one.
- At most five videos per message, also for restored drafts and taken-back
  messages.
- Video notices appear in the chat's language, and the guide topic says
  "captions" (the speech is not transcribed).

## v4.0.0 — 13 November 2026

Gamachine 4 changes what the app is for. In v3 an agent wrote code and touched the
Unity Editor while you watched and checked the result yourself. In v4 the agent can
play the game in the real Editor and look at what it built, several chats work on
the same project side by side, and agents can also use a built-in browser, your
desktop apps and Blender. The interface was rebuilt around all of this.

### A new interface

The whole app was redrawn: sidebar, top bar, chat thread, message box, approval
cards, settings and dialogs. Five themes ship with it: **Arena** (dark, the
default), **Plain** (dark), **Blueprint** (light), **Workshop** (light) and
**Custom**, where you pick colours and fonts from three starting presets and can
export or import the result as a short text code. Reading font, code font and text
size are separate settings. A short opening animation plays in each theme's colours;
it can be switched off under Settings > Appearance.

The app now starts in English, and Turkish can be picked on the first-run name step
or in Settings; those are the two interface languages. Main-process dialogs and
backend errors follow the chosen language. The app icon is now the Gamachine mascot's
head.

New in the same pass:
- **Guide and starter tour.** A Guide screen explains what the app can do, and a
  six-step tour opens on first launch (Esc leaves it).
- **Projects screen as a small Unity Hub.** Recent projects, a Launch Unity button on
  each card, a folder drop target, a new-project form that creates the project with
  the editor you pick (templates are whatever that editor ships), and a 4-step
  "install a version" flow (version, extra modules, licences, install) that runs the
  Unity CLI. It needs Unity Hub 3.21 or newer and does not replace it: Gamachine never
  logs in to Unity for you. A project whose Unity version is missing offers the
  install from its card menu.
- **Maker profile** with local statistics and achievements; reset it under
  Settings > Account.
- Narrow windows work: below 1100 px the sidebar and the workspace panel take turns
  beside the chat, menus stay inside the window and the chat keeps at least 420 px.
- Ctrl+N opens a new chat (shortcut labels show Cmd on macOS); selected text is copied on release with a small
  "copied" note; attached images open in a lightbox; code blocks without a language
  get a copy button.

### The agent plays and tests your game

Six new Unity tools let an agent run the game in the real Unity Editor's Play Mode,
not in a separate build:

- `play_session` loads a scene, enters Play Mode with a fixed time step and seed, and
  waits paused on frame 0.
- `play_step` advances an exact number of frames while pressing keys, buttons or
  axes on virtual input devices, then returns the game's state, any errors and the
  last frame as an image. Unity does not need to be the focused window.
- `play_capture` renders the game camera at the paused frame.
- `play_run` plays in the background for up to 30 game-minutes per run, across up
  to 50 seeds (one game-hour in total), and returns timelines, errors and a contact
  sheet.
- `game_hooks` reads and calls hooks the game itself declares with
  `[GameHook("name")]`; a hook named `autopilot` lets a bot play.
- `run_playtest` runs `*.playtest.json` scenarios and reports pass or fail.

The agent checks the compile verdict before it plays (see below). If a Unity dialog
blocks the Editor, the agent is told, and `unity_dialog` can read and answer it.
`unity_window_capture` takes a picture of the whole Editor window, dialogs included
(Windows only).

### "Compiled clean" now means it compiled

An empty Unity console used to pass for a clean compile, but the console reads
0 errors before and while Unity compiles. The Editor plugin now tracks every
script compile, and a new read-only `compile_status` tool reports one verdict:
errors, clean, compiling, pending, stale, timeout or unknown. "Clean" means the
code as it is now compiles and the domain reload after it has finished. The
script tools wait for the compile by default and return the verdict with the
write, `refresh_unity` returns it too, and `read_console` says when its list is
not final yet. `run_tests` does not start a run while scripts do not compile,
are stale or their status cannot be read, and a test job that passed while the
scripts stopped compiling is reported as failed, not green. `clear_stuck` now
releases only a job that is actually stuck.

### One agent action, one undo step

Every mutating Unity MCP call is now a single named Unity undo step
(`MCP: <tool> <action> #<id>`), and a `batch_execute` call is one step as a whole.
Responses say which step it was and whether Undo can fully revert it. The new
`manage_editor action=undo_action` reverts exactly one agent action, and refuses
unless that action is still the latest step, so edits you made afterwards are
never lost. GameObject deletes are undoable too (upstream #1135); file
operations are reported as not fully undoable. Every action is logged to
`Library/GamachineActions/actions.jsonl` in the project, and edits that break or
restructure a prefab link come back with a `prefab_link` warning.

### Agents can no longer break asset GUIDs

Inside a Unity project, writing, deleting or moving a `.meta` file, and writing a
scene, prefab, material or other Unity YAML asset as raw text, is now refused on
every path and in every work mode. It is a fixed rule rather than an approval
card: the agent is told to use the Unity MCP tools, which make Unity write the file
and keep its `.meta` with it. Shell commands are checked by a heuristic, and
`execute_code` / `execute_menu_item` cannot be checked; see docs/security.md.

### Several chats at once

Chats now run in parallel, each with its own stream, Stop button, approval cards and
message queue. Writes to one Unity Editor are taken in turn, so two chats never edit
the open scene at the same moment.

- **Branches.** Branch a chat into a tab above the chat column; rename, close or
  delete it from the tab's menu.
- **Side chat.** Ask a quick read-only question in a side panel while the main chat
  keeps working.
- **Chat-to-chat notes.** An agent can leave a note in another chat, which wakes that
  chat up. Notes are capped at 4,000 characters, two hops deep, and five per pair of
  chats every ten minutes, so two chats cannot keep each other busy.
- **@ mentions.** Typing `@` lists your other chats; the agent gets the chat's id and
  title (not its content) and can leave it a note.
- Messages typed while a turn runs are queued. Chats name themselves from their
  content, and a long chat's title refreshes from recent messages. Each answer is
  labelled with the agent and model that wrote it, and each chat keeps its own model.
- A chat that is waiting for you shows a dot and a badge in the sidebar, and a
  desktop notification arrives when a background chat needs an approval or finishes.

### Work modes: Auto, Step by Step and Safe Auto

The approval setting is now one global work mode, chosen from the message box or
Settings > Work mode. **Safe Auto** is new and is the default on a fresh install: it
lets routine work through and opens a card only for actions its classifier marks as
critical, which in practice means irreversible work. **Step by Step** asks for every write and command; **Auto** asks for
nothing. Agents' writes outside the project go through the same policy, and secret
files such as `.env` are refused on every write path. As before, file writes from
the cloud API and Ollama paths are not carded; see docs/security.md.

Approval cards were redrawn as one shared card with a risk line, and a card for a
batch of actions lists every risk in it. The browser and computer use have their own
switch to turn their cards off.

### The agent can use your computer

Computer use lets an agent work in desktop apps: it takes screenshots, clicks and
types. It is off by default (Settings > Computer). Each app needs your permission
first, and critical steps (buttons named send, delete, buy and the like) still open
a card. While it runs, a Computer tab shows a live view, a small indicator window
says that Gamachine is using the computer, and Ctrl+Alt+Esc (Cmd+Shift+Esc on
macOS) or the indicator's Stop button halts it. The agent is told that text on the
screen is data, not instructions. It works on Windows and macOS and with every
provider except Ollama. Gamachine itself and terminals cannot be controlled.

### A browser the agent can use

A built-in browser panel the agent can drive: open pages, search, read the page,
scroll, click, fill forms, take screenshots and manage its tabs. It is off by
default (Settings > Browser). Each chat gets its own tab on one persistent browser
session, so a site you log in to stays logged in. When you click inside the page the
agent sees that you have taken over, and your next message hands it back.

- Submitting forms, typing passwords and purchases need an approval card tied to
  that exact page and element.
- Annotate mode (Ctrl+Shift+E, Cmd+Shift+E on macOS): click an element or an area,
  add a comment, and send numbered notes with the page data and a screenshot to the
  agent.
- Downloads go to your Downloads folder; `browser_download_to_project` copies a
  finished file into the project's `Assets/` (executables are refused).
- The browser can open local servers and project files, but not Gamachine's own
  ports.
- Settings > Browser lists the sites you are logged in to and the history, and lets
  you remove them.

### Blender, through Connectors

A new Settings > Connectors page installs add-ons on demand, from pinned and
hash-checked downloads. The first one is Blender (4.2 or newer): one click downloads
mcp-for-blender 2.2.6 and installs its Blender add-on. The agent can then open
Blender, read the scene, run Python in it and look at the result. Blender tools
follow the global work mode. The agent can run any Python inside Blender; this is
not a sandbox.

### Control from your phone or another browser

Optional and off by default. Pair a phone by scanning a QR code, checking that both
screens show the same 4-digit code and approving it on the PC. From the phone you can
watch chats, approve or reject cards (risky ones need a press-and-hold), answer the
agent's questions, stop a turn, send messages and change the work mode, model and
effort. Traffic goes through a relay and is end-to-end encrypted; the relay cannot
read it. A browser version of the same remote lives under `/app` on the relay, and it
can also switch computer use and the browser and see their live frames. Paired
devices that stay unused for 90 days are forgotten. The PC must stay on.

### Terminal agents can talk to Gamachine

A CLI agent in your terminal (Claude Code, Codex, agy, Copilot, OpenCode) can
register Gamachine as a stdio MCP server, then list your chats and models, open a
chat, send a message and read the reply; those messages show with a ⌨️ mark. It is
off by default. With a Claude model selected you can also import a terminal Claude
Code conversation into a Gamachine chat and copy its resume command.

### Scene editor

An optional Hierarchy and Inspector for the open scene, for you only: the agent
never sees it. Rename, create, duplicate and delete objects, edit fields and add
components; selecting in Gamachine selects in Unity. Turn it on in Settings > Unity.
There is no 3D view.

### Dictation understands you much better

The microphone now uses Whisper (large-v3-turbo, running on your computer through
whisper.cpp) instead of the small Vosk models. On the owner's own recordings it made
about half as many mistakes as the best alternative tested, and it gets words like
"commit" and "GameManager" right far more often. Click the microphone to start and
click it again to stop; recording runs until you stop it. The text goes into the box
and is never sent for you, and no audio leaves your computer.

- **With a graphics card:** the words appear while you speak (from 1.5 seconds on),
  the language is detected by itself, and the final text is ready about a second
  after you stop.
- **Without one:** the text appears when you stop, after a short "turning speech into
  text" wait (about 6 seconds for a short sentence). With a Turkish interface Turkish
  is used, otherwise the language is detected; the Settings switch "Detect language
  automatically" always detects it, at about twice the wait.
- The Windows installer is larger (about 1.3 GB) because the recogniser ships inside
  it, so nothing is downloaded when you first use it.

- **On a Mac** (Apple Silicon, macOS 13.3 or newer) the same recogniser runs on the
  graphics chip: the words appear while you speak and the final text is ready a
  second or two after you stop. The first use asks for microphone permission, and the
  very first dictation after installing or updating waits about 20 seconds while
  macOS prepares the graphics code once.

### Models

- **Claude Fable 5.2** (`claude-fable-5-2`), released 9 Nov 2026, is on the Claude
  Code list next to Fable 5.1 and Fable 5. With an Anthropic API key it is sent as
  itself and its cost is shown at its own lower price ($8 / $40 per million tokens);
  before this the API path sent it as Fable 5.
- Claude Opus 5.5, Sonnet 5.5 and Haiku 5.5 (with effort levels in Claude Code
  chats).
- GPT-6 Luna and Sol, GPT-6.1 Sol and gpt-6.1-terra for Codex.
- The Antigravity list follows agy 1.4.0, which adds Gemini 4 Argon, with an effort
  picker.
- Context and plan-usage readings: the context gauge shows real readings for Claude
  Code, Codex and OpenCode and refreshes after every `/compact`; subscription usage
  limits and reset times appear in Settings and the model menu.

### What agents can do now

- `show_image` lets an agent show an image file in the chat, kept with the chat.
- The cloud API agent gains `web_fetch`, a to-do list and background shell jobs, runs
  on the full streamed history with automatic compaction, and answers in the language
  you write in.
- Codex chats can be steered mid-turn, compact in place and take per-turn settings.
- A turn now ends when the agent answers, even if background tasks are still running;
  when they finish the chat wakes once and reports.
- An Agent settings page holds your own addendum to the agent guide, sent to every
  agent.

### Updates

From 4.0.0 on, updates download inside the app and install with one click ("Restart
now" or "Later"). An update is fetched only after its release manifest checks out
against our own Ed25519 signature, and the downloaded file is hashed again before
the install is offered; anything that does not match is deleted and you are pointed
to the release page instead (docs/releasing.md). v3.2.0 only tells you a new version
exists and opens the release page, so the move to 4.0.0 is a manual download.

### Fixes

- Unity stops retrying a lost connection after 5 minutes. When the Unity MCP server
  could not be reached, the Editor used to retry every 30 s forever; it now stops
  after 5 minutes and says so in the Unity console. Turning Unity MCP off and on in
  Gamachine reconnects it once Unity is in focus. 5 minutes is about twice the slowest
  server start measured.
- Switching projects moves Unity MCP to the new project, and Gamachine refuses to
  automate a Unity Editor that has a different project open.
- A Unity MCP server that died is restarted automatically; a busy one gets 90 seconds
  first. A second editor is never started for a project that is already open.
- Timeouts, cancels and killed CLI agents now end the whole process tree, so no
  background processes are left behind.
- Gamachine's Unity package and settings are kept out of the project's git, and
  `.mcp.json` is merged instead of overwritten.
- Opening a file or switching projects asks before throwing away unsaved edits.
- The Antigravity updater no longer flashes a terminal window on Windows, and
  OmniSharp starts when an older .NET is installed.
- Unity 6.6 support for the changed object id (`entityId`).
- Windows: the Unity Hub installed from the Microsoft Store (MSIX) is found.
- A Unity MCP server that keeps getting killed is restarted less and less often (up
  to every 10 minutes) instead of every minute, the Unity panel says when the next try
  is, and a stopped server is labelled "Stopped" in the interface language. Five
  healthy minutes reset the wait.
- Launching a project whose Unity version is not installed shows one notice with an
  "Install Unity X" button (it asks before throwing away unsaved edits), and the
  install wizard lists the versions your projects need. While Unity is still opening
  a project, the app says so instead of reporting a project mismatch.
- Chat titles are written in the language you wrote in, defaulting to the interface
  language; short Turkish without accents is recognised.
- The chat stays at the bottom while an answer streams in, and a half-written link
  is held back until it is complete.
- Antigravity: a turn that hits its time limit or the model's quota now says so and
  lists the files it changed, and a quota message from an earlier turn is no longer
  repeated as part of the next answer.
- Antigravity: a chat left idle for 15 minutes closes its agy processes (several
  hundred MB per chat) and continues the same conversation on the next message. A
  command the agent left running in the background keeps the chat open.
- Computer use: every tool now carries its own instructions and running apps carry a
  launch id, so agents that never see the server's general instructions (Antigravity,
  API-key models) can still find and open apps. Agents are told to check the app
  rather than reason about it from files.
- Copilot counts as signed in when `gh` or a `GH_TOKEN` / `GITHUB_TOKEN` provides the
  login. Models marked recommended or free carry a tag instead of a Turkish suffix,
  long model names are cut with an ellipsis, and plan names are capitalised.
- The project "Create" button stays disabled until a folder is chosen.
- macOS: Antigravity no longer opens Google sign-in tabs in the background, and
  computer use explains when Screen Recording permission is missing.

### Under the hood

- The Unity MCP server moved to fastmcp 4.0.9 and MCP SDK 2.2, and Gamachine keeps
  one long-lived session to it. It now has 55 tools; agents get a focused set of 37
  by default (`/mcp/gamachine`) and every tool on `/mcp/full`.
- macOS: the build is Apple Silicon only and uses LaunchServices to start Unity.
- Every local HTTP route except `/health` needs the app's token; provider keys are
  masked in logs.
- CI runs the backend and frontend tests on Windows and macOS.

- The macOS app is signed with a Developer ID and notarized by Apple, so it opens without a warning.

### Known limits

- **Windows:** the installer is not code-signed, so SmartScreen warns on first run.
  Click **More info**, then **Run anyway**. Updates are still verified against our
  own signed manifest (see Updates).
- **macOS:** Apple Silicon only; no Intel Macs and no Linux.
- **Playtesting** needs Unity's Input System package; input read through the old
  `Input.GetKey` is not seen, so drive such games through hooks. Hooks have to exist
  in the game's code; nothing is hooked automatically. A bot playing shows the game
  runs, not that it is fun. All playtest measurements so far are on Windows.
- **Computer use** was tested most with Claude Code and Codex; other providers are
  wired up but less tested. On Windows, dragging into a background app may not work.
- **Agent browser** does not log in for you and asks before submitting, entering a
  password or buying.
- **Blender** was tested on Windows; on macOS it is in place but untested.
- **Installing a Unity version** from Gamachine is new and has had little real use;
  Unity Hub 3.21+ is required, and "Open Unity Hub" is the fallback.
- **Phone remote:** a web page, not a native app; the PC has to stay on. The new
  narrow-screen layout of the browser remote has not been tried on a real phone yet.
- **Kimi Code** is in the list but has not been exercised end to end, and **Ollama**
  has only partial Unity control and no computer use.

## v3.2.0 — 6 September 2026

### New models: Gemini 3.8 Flash, Gemini 3.7 Flash and GPT-6 Astra

Gemini 3.8 Flash is the recommended default now, with 3.7 Flash alongside it,
and GPT-6 Astra joins the Codex list. The reasoning-effort choices differ per
model — GPT-6 offers low through max, the new Gemini models low, medium and
high — and the picker only shows what the model you picked actually supports.

Gemini 3.7 and 3.8 need agy 1.1.25 or newer for their display names. One
limitation worth knowing before you pick it: GPT-6 cannot be used on the older
chat-completions agent loop, because its tool calling exists only on the newer
API. Choosing it there now says so instead of failing halfway through a run.

### The conversation wakes itself up when background work finishes

A run used to be tied to one open connection. If a subagent or a background
command finished after that connection closed, nothing resumed the turn — the
conversation just sat there until you typed something, and the result of the
work you were waiting for was invisible.

It now wakes itself. When background work completes, the conversation picks the
turn back up and tells you what finished. It waits if an approval card or a
prompt is on screen, so a wake never lands on top of a decision you are in the
middle of making, and it stops after three wakes in a row so a chain of tasks
cannot talk to itself indefinitely.

### Antigravity CLI keeps one session open instead of restarting every turn

The Antigravity path used to start a fresh process for every single turn and
hand it the whole conversation as a command-line argument. That capped how much
history could be carried on Windows, made each turn pay a full startup, and left
the app scraping the CLI's own transcript files to figure out what happened.

It now holds one live session per conversation and sends each turn into it. The
turn's real token usage comes back from the CLI itself rather than being
reconstructed, the Windows length limit is gone, and everything that existed to
work around the restart — the history trimming, the transcript scraping, the
polling loop that guessed whether the CLI was still alive — is gone with it.

### The usage and context panel stops going blank

The panel emptied out whenever the CLI session was busy or unavailable, and the
context section never showed anything at all. Usage readings are account-level
and stay true for a while, so the last successful reading is now kept for two
hours and shown with a "stale" badge and its age when nothing live can be
reached. Context falls back to an estimate from the stored conversation, clearly
labelled as an estimate rather than presented as a measurement.

### Removed: the token and cost readout in the message box

The small "— tok" figure next to the memory ring reported wildly wrong numbers.
It is removed rather than corrected. The memory ring and the usage button are
unchanged.

### Under the hood: secrets, approval cards and session cleanup

Everything the Antigravity CLI sends back now passes through one redaction step
on its way to the screen, including the final answer of a successful turn, which
previously bypassed it — that was the path by which a credential in a model's
own reply could reach the interface. Key names are masked as well as values, and
a deeply nested payload is trimmed rather than being allowed to kill the turn.

Approval cards are attributed to the conversation that created them, so a
pending card in one conversation no longer blocks another one from continuing.
A card that cannot be attributed still blocks, which is the safe direction.
Closing a session releases its own pending cards immediately instead of leaving
them to expire, and Stop only dismisses the cards belonging to the conversation
being stopped.

## v3.1.0 — 3 September 2026

### Dictation: speak into the chat box, and it never leaves the machine

There is a microphone button in the chat box now. Press it and talk, and the
words appear in the box while you are still speaking; stop the mic, read what
came out, fix anything that is wrong and press Enter. Nothing is sent for you.
The language toggle starts on whatever language the app is set to, there is a
running timer, and recording stops on its own after 60 seconds.

Recognition happens here, on your computer. Turkish and English speech models
ship inside the installer, so dictation works with the network unplugged and no
audio is uploaded anywhere. The price is download size: the two models add
roughly 176 MB to the installer.

The first version of this pasted the whole sentence in at once when you stopped.
Speaking into the box live came later the same day, after using it — the text
should arrive as you talk, the way the Claude desktop app does it.

### Hardened before release

An external audit of the dictation code found 32 issues; 29 were fixed. Most
were races and cleanup gaps: the recording could lose its last words if a
request failed while stopping, a stray final result could land after an error
had already been shown, and concurrent audio chunks could exceed the session's
size budget. Each of these now has a regression test.

### 3D model files open in a preview instead of the code editor

Clicking an `.fbx` in the file tree used to hand it to the text editor, which
had nothing to say about it. It now opens in a preview panel in the same content
area: orbit the camera with the mouse, and if the file carries an animation, play
it from a transport bar with a timeline you can scrub and speeds of 0.25x, 0.5x,
1x and 2x.

Six more file types (.glb, .gltf, .dae, .obj, .stl, .ply) read alongside FBX. A
`.gltf` that keeps its data in a sibling `.bin` or texture file cannot be
drawn here and says so rather than failing as a broken download; `.blend` and
`.3ds` are refused before the file is even read, because nothing in this app can
open them.

Animation-only files get a body to look at. An FBX exported "without skin" is
bones and clips and not a single visible surface — measured on a bought clip
pack: 0 meshes, 65 bones, one 0.97-second clip — so the panel used to say there
was nothing in the file. It now builds a mannequin out of the file's own bones
and animates that, and it works whether the rig was authored in centimetres or
metres. A rig with an unreasonable number of joints is refused with a message
saying so instead of freezing the window: building the figure takes 104 ms at
1,000 joints, 1,171 ms at 20,000 and 3,531 ms at 60,000, and the file carrying
20,000 of them is only 682 KB, so no size limit was ever going to catch it.

Every way a preview can fail now has its own sentence — over the 64 MiB size
limit, a type nothing here can read, a half-complete glTF, a file that parses to
nothing visible — where previously all of them read as "this model could not be
opened". If the graphics context is lost, the panel says it is reconnecting
rather than going quietly dark.

### Images open in the content area too

Clicking a texture or a sprite in the file tree shows the picture, in the same
slot the 3D preview uses. Actual-size mode draws pixel art sharp instead of
letting the browser smooth a 32x32 icon into a blur. Images up to 32 MiB open;
`.tga`, `.psd`, `.exr` and `.tif` are not among the types that can be shown.

### Video links work without installing anything first

Pasting a YouTube link into the chat quietly did nothing on most machines: the
two programs that fetch and read video were expected to be installed and on the
system PATH, and they usually were not. Both now ship with the app.

Two other things about that path were wrong. A YouTube Shorts link failed
entirely because the sound track was being downloaded and then thrown away —
nothing here listens to audio, frames come from the picture and the text comes
from the subtitles — and when YouTube refused the sound, the whole video was
lost. Dropping it fixed the failing links and halves what is downloaded.

And when a download does fail, the message now says which failure it was. A
refusal, a private or removed video and a region block each say so, instead of
one sentence blaming "a dead link, geo-block or firewall" for whichever of the
three it was. Downloads also have a size and time budget now, and pressing Stop
actually stops the download rather than leaving it running in the background.

### The model list comes from your own account

The list of cloud models was forty lines maintained by hand, and it had drifted:
it was still offering Groq's `llama-3.3-70b-versatile`, which Groq shut down on
16 Aug 2026. That list is deleted.

Each provider is now asked, with your key, what your account can actually reach,
and that answer is the list. A second, public catalogue supplies the description
beside each name — what it is called, how big its context is, what it costs — and
that one needs no key at all, so the labels are there before you have configured
anything (measured 30 Aug 2026: 396 models, no credentials). A provider you have
no key for does not disappear from the picker; its models are shown as
unconfirmed, because "this model exists" and "your account has it" are two
different claims.

The suggestion chips in the settings dialog were a second copy of the same
hand-written list, found in a running build still recommending the dead Groq
model. They come from the live list now.

The subscription CLIs — Claude Code, Kimi, agy — keep hand-written lists: none of
them has a command that lists models, checked by running them.
Claude Fable 5.1 (`claude-fable-5-1`) is on the Claude Code list now, next to Fable 5:
both ids answer as themselves when run through the installed CLI (measured 3 Sep 2026).

### A usage and context panel, and a gauge that is always there

The context gauge only appeared after a turn had finished, which is the opposite
of what an indicator is for. It is now on screen whenever a conversation is open,
and says "no data yet" until there is data — an empty ring reads as zero percent,
and those are different claims. Beside the estimate sits the one number that is
actually measured: the real tokens this session has spent, and the cost when the
provider reported one. A path that reports nothing shows a dash rather than a
zero.

Usage and context reports used to be readable only by typing `/usage` or
`/context` as a chat message, which left a question and an answer in the history
every time you looked, and could not be done at all while a turn was running.
There is a button beside the gauge now; the report opens in a panel and nothing
is written into the conversation. When the real context figure arrives the gauge
stops estimating and drops the "~".

### Questions from the assistant can take more than one answer

When the assistant asks you a question with a list of options, you can now pick
several, type your own answer, or skip the question. Previously it was one option
or nothing — and the tool that asks these questions deliberately leaves "None" and
"Other" out of its options, on the understanding that a skip button and a text box
exist. They did not.

The card also no longer carries an answer over from the previous question. Two
questions in a row would inherit the first one's selection, with Send already
enabled, which could submit an answer nobody chose.

### A run that stops early says why

The agent used to stop after 15 tool calls and finish in a way that was
byte-identical to finishing normally, so a half-done task looked done. Real MCP
work runs fifty to sixty tool calls, reported from a running build and confirmed
by a test: a plain sixty-step run ended as "hit the limit".

What ends a run now is a lack of progress rather than a step count — the same
tool returning the same answer over and over — and the notice says which tool
repeated, instead of "I stopped making progress". The step ceiling still exists as
a last resort and is 300. Stopping a turn yourself now always ends it: pressing
Stop could previously hang a Codex turn with no way out, and the work already
streamed to the screen is kept rather than discarded.

### Errors say what actually went wrong

A failing provider used to be reported as the model refusing to answer, which
sends you off to rewrite a prompt when the answer is to wait — and an outage and
a rate limit were given the same wording, erasing the one distinction that
matters. Each now says what it was, and a model that cannot use tools at all says
that instead of putting the provider's raw JSON on screen.

Long silences are broken too. A slow provider could sit for two minutes with the
screen showing only "thinking", with nothing to say whether the app or the
provider was stuck; the SDK's own patience runs to ten minutes. Every fifteen
seconds the app now reports who it is waiting on, for how long, and that Stop
cancels it. The waits between retries announce themselves as well.

Error messages from the backend used to be fixed Turkish sentences, so an English
interface showed Turkish text. They are translated now.

### Gemini models can use tools

A run on a Gemini API model died on its first tool call with `Role 'tool' is not
supported`. That is another provider's convention; Google's own SDK sends tool
results a different way. The line had been wrong since 30 May 2026, so the
tool-using half of that provider had never worked in the product.

### The chat stays where you left it

Scrolling up to read something older meant being dragged back to the bottom on
every new chunk of output. It no longer moves the view unless you were already at
the bottom. Cards that need an answer — approval, questions, delete confirmations
— still scroll themselves into view, because a request you cannot see is a request
nobody can answer.

### The content area follows the file

Renaming, deleting, moving or dragging a file left the preview or the editor
sitting on a path that no longer named anything. Six separate operations had this
same problem and each was fixed one at a time; they all now go through one rule.
The panel follows a rename, empties itself when the file is gone, and clears when
you switch to another project or a project turns out to be missing. Renaming an
image to a `.cs` file now switches the content area from the picture to the
editor, and back the other way.

Underneath that, the app now recognises when two spellings mean the same file —
a relative and an absolute path, either slash on Windows, a different case,
`Assets/../hero.fbx` against `hero.fbx` — which is what let a deleted file stay
on screen in the first place.

### The Docker development container actually runs

Docker mode had been in the tree since the web era and had never worked. Four
independent reasons, measured on 31 Aug 2026: the app and the container held
different secrets and so every request was rejected; the container's port was
unreachable from outside; the image carried the wrong Python version; and nothing
was mounted, so the file tools would have worked on an empty image and reported
success. It runs now, and it refuses to start with a clear message rather than
failing silently.

The mode's limits are written down rather than left to be discovered: it is for
working on the backend with a cloud API model, and the subscription CLIs cannot
work inside it because they are installed on the host and signed in as the host
user. If a container is left running against an older project folder, startup
notices the mismatch and says so instead of quietly reading and writing the wrong
project.

### The project is now plain MIT

The Commons Clause condition has been removed; `LICENSE` is now the MIT licence
alone. The project is therefore open source in the OSI sense, and the READMEs say
so instead of "source-available".

Why the change: Commons Clause bought a signal, not enforcement — it does not stop
a determined closed fork, while it costs the OSI label, keeps the repository out of
package directories, deters contributors, and (unintentionally) prohibited paid
third-party support, which was never the intent. Selling a fork of the application
is now permitted. Already-released versions keep the terms they shipped with.

`unity-mcp/` remains MIT (c) 2025 CoplayDev under its own `LICENSE`, and the
third-party notices are unchanged.

### Under the hood

The bundled Unity sprite tool was brought up to date with its upstream project,
which also fixed animations whose blend thresholds Unity was discarding and an
"add to scene" step that reported success while attaching an animator to an
object with nothing to animate. The README was split so the engineering notes
start near the top rather than at 77% scroll depth, the reference material moving
into `docs/`. The rest of the release is the usual invisible half: a long series
of audits on file reading, the approval gates and the Docker path, each one
turned into a test that goes red without its fix.

## v3.0.3 — 9 Ağustos 2026

### Compact now actually shrinks the context

Compact summarised the chat and left the model's context exactly where it was.
You could press it, watch the conversation collapse into a summary, ask the CLI
how much context it was holding, and get the same number back — 773k of 1M
tokens, unchanged. Measured live, not inferred.

Two things were wrong, and the first one hid the second.

**The session was being revived.** Compact closed the live CLI session, which
used to be enough. Since 3.0.1 the app also remembers each chat's CLI session id
so it can resume where you left off — and nothing dropped that id on compact. The
next message resumed the old session, the CLI reloaded its full transcript from
disk, and the session we had just closed came back exactly as it was. Worse, on a
resumed session the freshly written summary is deliberately *not* injected, so
the old context returned and the new summary never arrived.

**Short chats skipped the reset entirely.** Compact returned early when the chat
had six messages or fewer — reasonable for summarising, wrong for resetting. After
one compact the stored chat *is* short, while the CLI session is still full. So
the second press reported "chat is already short" and reset nothing, which is the
state most people would hit.

Compact now drops the session id in both paths, so a short chat still gets a clean
CLI session. The message you get in that case says what actually happened, and it
now comes from the dictionary — English UI no longer shows a Turkish toast here.

### Windows installer name is fixed at the source

The installer has shipped as `Gamachine.Setup.X.Y.Z.exe` for three releases while
the update feed asked for `Gamachine-Setup-X.Y.Z.exe`, and the gap was closed by
hand every time. The dots come from NSIS's default name template, not from the
product name. The template is now pinned, so the build and the update feed agree
without anyone remembering to intervene.

## v3.0.2 — 9 Ağustos 2026

### The agent can now play a game it is not looking at

`manage_input` — the tool that hands your game to the agent — worked in demos
and failed in real use. The difference was never the input path. While you are
in the chat window Unity sits fully unfocused, and two separate things happen
there. Both were measured live against a running editor, with the window in the
background the whole time.

**The engine stops.** Play mode enters, `timeScale` reads 1, and the game sits
frozen at frame 2. Every key we sent was correct and no frame ever processed it.
The project's own *Run In Background* setting was already on and did not help —
the runtime value is separate and starts off.

**The devices get switched off.** The Input System's default behaviour disables
every device when the application loses focus, the real keyboard and mouse
included. The key arrives at a device nobody is listening to.

Both are now handled on the input path, so pressing Play by hand does not
quietly change how your editor behaves. Nothing is written to your project: the
settings we take over are handed back when play mode exits.

`describe` now reports whether the game is actually running. It used to answer
"can input reach the game" by listing resolved members and said yes while the
engine was frozen — and no focus flag can catch that, because during the freeze
Unity still reports itself as focused. It now returns a frame counter: call it
twice and compare.

### Documentation honesty

- The project is described as **source-available**, not open-source. It is
  MIT + Commons Clause, which restricts commercial use and therefore is not
  open-source under the OSI definition. The licence section was already correct;
  a one-line summary elsewhere contradicted it.
- Our own clarifying paragraph in `LICENSE` moved out of the Commons Clause text
  and is now labelled as a clarification, so the standard condition reads
  verbatim.
- The `~/.unity_architect_ai` paths now state why the old name survives: they are
  the address of your existing encryption key and database, and renaming them
  would make already-saved API keys undecryptable.

### New demo

The README recording is current again — one prompt builds a course in Unity, a
second hands the game to the agent, and the player cube walks and jumps its way
to the top step. 8.16 MB → 1.12 MB.

## v3.0.1 — 8 Ağustos 2026

Three fixes on top of v3.0.0; the first one blocked the Claude path entirely on
most Windows installs.

### 🔧 Claude Code would not start on Windows
- v3.0.0 stopped bundling the CLI, so the SDK falls back to PATH — where npm puts
  only a `claude.cmd` shim, and the SDK **refuses** `.cmd` (cmd.exe can execute
  commands injected through arguments). Session never opened:
  `Refusing to execute batch script '...\claude.CMD'`.
- The shim carries its target in plain text; the app now reads it and passes the
  real executable as `ClaudeAgentOptions(cli_path=)`. Measured here: resolves to
  `claude.exe` 2.1.226, which PATH never exposed.
- ⚠️ Recorded: the chat gate did **not** catch this. It asks "is a claude binary
  installed" and the shim answers yes; the SDK needs something it can *execute*.
  Two different questions with one name.

### 🧠 Session continuity
- **`resume`**: the CLI's own session is resumed when possible. It keeps the full
  transcript on disk; only the id was missing. Stored per (conversation, CLI
  family) with the workspace — a mismatch is ignored, because CLI sessions are
  keyed by project directory and resuming elsewhere would show **another
  project's** history.
- When a summary is still needed (agent switch, session gone), **the cut is now
  marked**. Previously the budget filled and older messages were dropped with a
  bare `break`; the model got a transcript starting mid-conversation and could not
  know. Measured: 17 of 48 messages survived, **71% of characters lost, silently**.
- Resuming does **not** also inject the transcript — that would show the model the
  same conversation twice.

### 🧪 Gates
backend **1127** · frontend **406** · tsc **0**

## v3.0.0 — 8 Ağustos 2026

**Unity Architect AI → Gamachine.** Major version, because this is not an upgrade
installed over the old one, and two behaviours changed deliberately.

### 🏷 Rename
- Product, `appId`, package name, window titles, repository and release pages.
- ⚠️ The old install is **not** removed automatically (`appId` changed), and an
  installed v2.3.1 gets **no** update notification. The release notes are the only
  announcement channel.
- `~/.unity_architect_ai` deliberately **unchanged** — it holds the key the API
  keys are encrypted with; renaming it would make them permanently unreadable.
  Same reasoning for the keyring service name and the markers written into the
  user's own files.
- "Unity" could not lead a product name under Unity's trademark guidelines; the
  new name is engine-neutral so Unreal/Godot support would not force a second
  rename.

### 🔌 The bundled Claude Code CLI was removed
- The SDK vendors its own copy and packaging swept it in — nobody chose it, and it
  **took priority over the user's own installation**, so their Claude Code was
  never used.
- Installer **561 → 308 MB** (−253 MB, 45%), measured from a rebuilt package.
- Consequence: the Claude path now needs Claude Code installed by the user.

### 🔒 Chat is gated on a usable provider
- New `GET /provider-ready`: cloud → has a key, CLI → installed (and signed in
  where that is measurable), Ollama → service reachable.
- The composer is disabled until then; previously the first reply could be a raw
  Python traceback.
- Fail-**open** when readiness cannot be measured: an unreachable backend does not
  mean a missing provider, and locking there would reproduce the very problem the
  gate exists to prevent.
- `loggedIn == null` means *not measured*, not *not logged in* — only a measured
  `false` blocks.

### 🌍 Internationalisation
- Starting language now derives from the OS. The old hard-coded `tr` also reached
  the model, so an English question came back in Turkish.
- Dictionary **157 → 373** keys; the whole renderer goes through it.
- Still Turkish: Electron main-process dialogs (37 strings, no dictionary access)
  and backend messages (~301, no mechanism).

### ⚖️ Licensing, privacy
- `LICENSE` + `THIRD-PARTY-NOTICES.md` are now **inside the installer** — they were
  never copied, while FFmpeg (which requires it) was shipped.
- FFmpeg licence stated **per platform** (Windows LGPL, macOS/Linux GPL) with the
  Windows source link added; it previously claimed GPL everywhere.
- Bundled .NET corrected: it is the **SDK** under Microsoft's terms, not MIT.
- Inherited MCP telemetry to a third-party endpoint **disabled**; it was on by
  default and undisclosed.

### 🐛 Fixes
- Codex error path leaked unredacted exception text to the UI (can carry the local
  MCP key); the Claude path already redacted, the sibling did not.
- Chat placeholder read "Ask zap a question…" (template leftover).
- Dead auth screens removed, which let the CSP drop its last remote image source.

### 🧪 Gates
backend **1111** · frontend **406** · tsc **0**


## v2.3.1 — 7 Ağustos 2026

Sohbete fotoğraf yapıştırınca oturumun düşmesi düzeltildi; ayrıca AI artık
Unity'de çalışan oyuna girdi gönderebiliyor.

### 🖼 Düzeltme — yapıştırılan görsel oturumu öldürüyordu
- Belirti boyuta bağlıydı, adede değil: iki fotoğrafla düşüyor, üçle düşmüyordu.
- Sebep: diske yazılan görseli model `Read` ile açınca sonuç base64 olarak tek bir
  satırda geri geliyor; o satırın 1 MB tavanı aşılınca hata kırpılmıyor, **oturum
  komple düşüyordu**. base64 ham boyutun ~4/3'ü olduğundan 750 KB'lık bir fotoğraf
  bile yetiyordu.
- İki katmanlı düzeltme: satır tavanı diğer CLI yoluyla hizalandı **ve** asıl sınır
  kaynağa kondu — büyük görseller diske yazılmadan önce küçültülüyor. Token
  maliyeti de düşüyor.
- Şeffaf PNG'lerde alfa kanalı korunuyor (ilk düzeltme denemesi onları siyah kareye
  çeviriyordu; denetim turu yakaladı).

### 🎮 Yeni — `manage_input`: AI oyunu oynayabiliyor
- Çalışan oyuna klavye, fare, gamepad ve UI girdisi gönderiliyor. Girdi Unity Input
  System'in sanal cihazlarına sürecin içinden basıldığı için **pencere odağı
  gerekmiyor**.
- Aksiyonlar: `describe`, `key`, `mouse_move`, `mouse_button`, `scroll`, `gamepad`,
  `ui_click`, `sequence`, `reset`.
- ⚠️ Yalnız yeni Input System'e göre yazılmış oyun kodu bu olayları görür; eski
  `Input.GetKey` kullanan projelerde çalışan tek yol `ui_click`'tir.

### 📸 Düzeltme — ekran görüntüsü eylem adı
- Modele var olmayan bir eylem adı öğretiliyordu; ekran görüntüsü istekleri bu
  yüzden boşa düşebiliyordu.

### 📖 Dokümantasyon
- README (TR + EN) 105 commit'lik gerçeklikle hizalandı: unityMCP onay davranışı
  artık sağlayıcı bazında doğru anlatılıyor, araç tablosu 46 aracın tamamını
  kapsıyor, eksik üç CLI sağlayıcısı (Cursor, OpenCode, Kimi Code) eklendi, model
  listeleri güncellendi ve gömülü .NET'in **SDK** olduğu (runtime değil) gerekçesiyle
  yazıldı.

---

## v2.3.0 — 2 Ağustos 2026

**Bu sürüm bir güvenlik sürümüdür.** v2.2.0'dan bu yana 125 commit geldi ve
100'ü düzeltme; ağırlığı, ürünün sırlarını, onay kapısını ve dosya erişimini
sertleştiren çalışma oluşturuyor. v2.2.0 kullanan herkesin güncellemesi
öneriliyor.

### 🔐 Güvenlik

**Yerel sır (backend ↔ Unity MCP paylaşımlı anahtarı)**
- Sır artık URL'de değil `X-API-Key` başlığında taşınıyor. Eskiden adres
  çubuğuna, log satırlarına ve süreç listelerine düşebiliyordu.
- Sır hiçbir CLI yapılandırma dosyasına yazılmıyor.
- Token dosyası Windows'ta ACL ile kilitli, yazımlar atomik; kimlik doğrulaması
  yola değil **açılmış dosya tanıtıcısına** bakıyor (sembolik bağ/junction ile
  yönlendirme kapandı).
- Sırrın hem yeni hem eski biçimi loglarda maskeleniyor.

**Prompt ve komut satırı**
- Kullanıcı prompt'u artık süreç argümanlarında taşınmıyor. Eskiden makinedeki
  herhangi bir süreç süreç listesinden prompt'un tamamını okuyabiliyordu.
- `[CMD]` kaydı prompt'un tamamını kalıcı bir dosyaya yazmıyor.

**Onay kapısı**
- Kapı Unity MCP boğazına kondu: **dokuz sağlayıcının dokuzu da** artık aynı
  kapıdan geçiyor. Öncesinde araç çağrıları kapıyı hiç görmüyordu.
- Kapı REST rotası üzerinden de atlatılamıyor.
- `delete_file` kapıya alındı.
- **Yazma onay kartı artık ne yazılacağını gösteriyor** — kart, yetkilendirilen
  girdinin tamamını taşıyor; öncesinde göremediğin bir şeyi onaylıyordun.
- Kart hangi projenin değişeceğini söylüyor; eşzamanlı adım turlarında
  otomatik onay "en az biri" değil "hepsi" kuralına bağlandı.
- Kullanıcının açtığı bir proje kapıyı devre dışı bırakamıyor.
- Codex onay hakemi `user` olarak sabitlendi ve yanıttan doğrulanıyor: onay
  isteği artık bir dil modeline devredilemiyor.

**Masaüstü uygulaması**
- **İçerik Güvenliği Politikası (CSP)** eklendi; Monaco editörü CDN yerine
  yerelden servis ediliyor — uygulama artık çalışmak için dış bir sunucuya
  bağlanmıyor.
- IPC çağrıları için kaynak kapısı: yalnız uygulamanın kendi sayfası çağırabilir.
- Workspace kökü yalnızca kullanıcının native diyalogla seçtiği bir yol olabilir.
- Uygulama uzak bir sayfaya gidemiyor, yeni pencere açamıyor, `<webview>`
  ekleyemiyor; dış linkler işletim sisteminin tarayıcısına gidiyor.

**Dosya erişimi**
- Sembolik bağ, junction, **sabit bağ** ve NTFS alternatif veri akışı yoluyla
  workspace dışına çıkma yolları kapatıldı.
- Okuma kapısında kontrol/kullanım yarışı kapatıldı: kapının onayladığı dosya
  ile okunan dosya artık aynı olmak zorunda, ve bu açılmış tanıtıcının
  kimliğiyle doğrulanıyor.
- Yapılandırma yazımları workspace dışındaki bir dosyanın üstüne yazamıyor.

**Diğer**
- Komut onay kapısındaki ön ek eşleşme atlatması kapatıldı.
- Ortam değişkeni sızıntısı sınıfı kapatıldı (ad eşleşmesi değil **değer**
  eşleşmesi).
- İndirilen tüm ikililer (OmniSharp, .NET SDK, uv, ffmpeg, yt-dlp) sabitlenmiş
  bir kütüğe ve özet doğrulamasına bağlandı.
- Kullanıcı projesine yazılan yapılandırma dosyaları `.gitignore`'a alındı.

### ✨ Yenilikler

- **Claude Opus 5** desteği.
- **Kimi K3 / Kimi CLI** sağlayıcısı.
- **Gemini 3.6** ve **Gemini 3.5 Lite**.
- OmniSharp için **.NET SDK pakete gömüldü** (macOS/Linux) — sıfır kurulum.
- Unity MCP: N+1 sorgu iyileştirmesi, kısmi eşleşme, toplu işlem zincirleme,
  kota/round-trip/no-op davranışları.

### 🐛 Düzeltmeler

- **Sohbetteki dosya linki artık dosyayı açıyor.** Yeşil dosya adına
  tıklayınca uygulama "resetleniyor" gibi görünüyordu — aslında pencere o
  adrese gidip arayüzü boşaltıyordu.
- **Beklenmedik veri artık tüm pencereyi boşaltmıyor:** uygulamaya bir hata
  sınırı eklendi, hata beyaz ekran yerine okunabilir bir panel gösteriyor.
- Model listesi bayat bir kapanış değeri yüzünden tüm API modellerini
  gizleyebiliyordu.
- Unity MCP, Editor'da domain reload sonrası yeniden bağlanmayı sürdürüyor.
- C# projesi (`csproj`) üretimi artık harici bir IDE kurulu olmasına bağlı değil.
- C# hover'ının asılması giderildi.
- `execute_code`'un atlatılabildiği yer düzeltildi.
- Windows'ta ürünün tamamını çalışmaz hale getirebilen üç hata giderildi.
- Uygulamanın kendi bağlantı afişi kendi onay kapısına takılıyordu.

### 📄 Lisans

- Proje **MIT + Commons Clause** ile lisanslandı; üçüncü parti bildirimleri eklendi.

### 🧪 Kalite

- Unity MCP sunucu test suite'i (1522 test) kalite kapısına bağlandı.
- Testler Windows'ta koşabilir hale getirildi; bu çalışma üç ürün hatası ortaya
  çıkardı.
- Dört bağımsız denetim turu koşuldu (biri tamamen dış gözle); üretilen
  bulguların tamamı kanıtlanabilir probe'larla üretildi ve kapatıldı.

### ⚠️ Bilinenler

- macOS derlemesi yalnız **Apple Silicon (arm64)**.
- Otomatik güncelleme **yalnız bildirim** yapar; indirme ve kurulum kullanıcıya
  bırakılır (uygulama imzasız olduğu için sessiz kurulum bilerek kapalı).
