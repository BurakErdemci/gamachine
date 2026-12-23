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

## Gamachine v4.3.0

> 🍎 **macOS (Apple Silicon):** `Gamachine-4.3.0-arm64.dmg`
> · 🪟 **Windows:** `Gamachine-Setup-4.3.0.exe`

**Windows:** the installer is not code-signed, so SmartScreen warns on first run.
Click **More info**, then **Run anyway**.
**macOS:** the app is signed with a Developer ID and notarized by Apple, so it opens
without a warning.

**On a Mac with 4.0.0-4.0.3?** Install 4.3.0 by hand from the dmg, once: those versions
cannot verify the new Mac update signature. From 4.0.4 on, the app updates itself.

**Coming from v3?** v3.2.0's update notice only opens the release page, so install
4.3.0 by hand.

---

Agents can now build a good-looking place in Unity by writing the program that makes it, look at it from many sides in the same call, and keep what you changed by hand. The chat shows what the agent is doing right now, long chats stay fast, and the window opens while the rest is still starting.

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

### Speed
- **The window opens while the backend is still starting**, and starting no longer waits for services you do not use.
- **Long chats stay smooth.** Only messages near the visible part are drawn, and unchanged rows are left alone while an answer comes in.

### For the agents
- **Shorter, corrected instructions.** The text every agent reads from the Unity server is a third of its old length, and statements that no longer matched the tools are fixed.
- **A way back after a crash.** Agents know how to reopen a Unity editor that crashed, without starting a second one on the same project.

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
- Agents cannot hear. Sound they make is measured, not judged.
- With an API key instead of a CLI, all Unity tool descriptions are sent with every request.
