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

## Gamachine v4.1.1

> 🍎 **macOS (Apple Silicon):** `Gamachine-4.1.1-arm64.dmg`
> · 🪟 **Windows:** `Gamachine-Setup-4.1.1.exe`

**Windows:** the installer is not code-signed, so SmartScreen warns on first run.
Click **More info**, then **Run anyway**.
**macOS:** the app is signed with a Developer ID and notarized by Apple, so it opens
without a warning.

**On a Mac with 4.0.0-4.0.3?** Install 4.1.1 by hand from the dmg, once: those versions
cannot verify the new Mac update signature. From 4.0.4 on, the app updates itself.

**Coming from v3?** v3.2.0's update notice only opens the release page, so install
4.1.1 by hand.

---

Fixes from the first days of real use of helpers and Unity lanes, plus the agent browser and the computer live view.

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

### App
- **Tables no longer break words letter by letter** in narrow panels; a wide table scrolls sideways.
- **The computer live view opens only for actions that touch the screen** (clicks, typing, keys, scrolling, dragging, launching an app, menus), not for clipboard or window reads, and never pulls you away from the browser view.

### Agent browser
- **`browser_fill` types into rich text editors** (ProseMirror, Lexical and other contenteditable editors) through real input, reads the field back and reports `editor_rejected_input` instead of a false success. It refuses with `page_changed` while the page is navigating and `focus_moved` when focus left the field; a plain input that reformats the value (masks, thousands separators) reports `reformatted`.
- **`browser_snapshot` lists 100 elements by default** (was 300) so long pages no longer fill the agent's context; `max_elements` asks for up to 2000, and `omitted_elements` says how many were cut.

Everything in [v4.1.0](https://github.com/BurakErdemci/gamachine/releases/tag/v4.1.0) is included.
