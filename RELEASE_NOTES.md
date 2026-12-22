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

## Gamachine v4.2.1

> 🍎 **macOS (Apple Silicon):** `Gamachine-4.2.1-arm64.dmg`
> · 🪟 **Windows:** `Gamachine-Setup-4.2.1.exe`

**Windows:** the installer is not code-signed, so SmartScreen warns on first run.
Click **More info**, then **Run anyway**.
**macOS:** the app is signed with a Developer ID and notarized by Apple, so it opens
without a warning.

**On a Mac with 4.0.0-4.0.3?** Install 4.2.1 by hand from the dmg, once: those versions
cannot verify the new Mac update signature. From 4.0.4 on, the app updates itself.

**Coming from v3?** v3.2.0's update notice only opens the release page, so install
4.2.1 by hand.

---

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
