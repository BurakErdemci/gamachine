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
- A lane merge does not see changes inside a separate Git repository nested under `Assets`.
- Adding a file to an empty folder that Unity has not imported yet can refuse a lane merge. Let Unity import the folder, then merge again.
- Safe Auto judges the command that starts a script file, not the script's contents.
- A video in a format the built-in player cannot decode shows a message instead of playing; save it to watch it.
- 3D previews load only what is inside the sent file. Models that point to separate texture files open without them.
- If only an old Antigravity folder is on your PATH, Gamachine uses that old copy, as your terminal does. Update it or remove it from PATH.
- OpenCode always shows as signed in, and Kimi's sign-in status shows as unknown.
- The side chat has no **Sign in again** button; use the main chat or Settings → Models.
- The phone remote shows sign-in buttons, but signing in works only on the computer.
- The light around the agent's work also shows in your own screenshots on Windows.
- Files written by helpers on Codex and Antigravity can be missing from the list of this chat's files.
- Agents cannot hear. Sound they make is measured, not judged.
- With an API key instead of a CLI, all Unity tool descriptions are sent with every request.
