# Gamachine 4.2 helper input and tool replies

Measured on 15 December 2026 against lane base `8d253378`. These are fixture comparisons, not a replay of the 530k-token Unity task.

## Claude helper

| Request | System | Tools | Sum | Change |
| --- | ---: | ---: | ---: | ---: |
| English first, base | 2,845 | 9,145 | 11,990 | |
| English first, changed | 2,323 | 9,483 | 11,806 | −184 |
| Turkish first, base | 3,443 | 9,145 | 12,588 | |
| Turkish first, changed | 2,892 | 9,483 | 12,375 | −213 |
| English all schemas, base | 2,845 | 35,506 | 38,351 | |
| English all schemas, changed | 2,323 | 34,636 | 36,959 | −1,392 |
| Turkish all schemas, base | 3,443 | 35,506 | 38,949 | |
| Turkish all schemas, changed | 2,892 | 34,636 | 37,528 | −1,421 |

- Reconstructed the Gamachine child configuration through `ClaudeSDKSession.start`, Claude Agent SDK 0.2.163 and Claude Code 2.1.347 with `claude-sonnet-5-5`. Open project, connected Unity, mixed scene mode, script tool on, no addendum, no optional computer, browser or connector servers. No agent-management server in the child. Used the normal Unity writer exclusions.
- Used an isolated temporary home, no user credentials and a loopback HTTP stub on an OS-assigned port. It supplied the server instructions and tool lists from the registered Gamachine Unity profile (37 tools before exclusions), Harness and Mail. The SDK mounted its in-process Script server. No Unity process, project-specific tools or backend required.
- Captured the CLI's first outbound Messages request for “Inspect the active scene.” The first request had 15 schemas before, 17 after. The two added schemas were `run_script` and `batch_execute`. A local HTTP 400 also elicited a retry with all 65 schemas. The retry is a separate comparison. No inference was requested from an external service.
- Counted UTF-8 compact JSON for the actual `system` and `tools` arrays separately with cl100k_base byte-pair encoding, then added them. Excludes the messages array, including the task and CLI reminders. These are comparable proxy counts, not Anthropic billing tokens or a measurement of cache hits. Native Claude Agent children receive a separate short SubagentStart note, tested at the SDK hook boundary.

## Tool replies

| Fixture | Previous default | New default | Reduction |
| --- | ---: | ---: | ---: |
| Browser catalog with 135 cards and 270 controls | 30,698 B | 4,716 B | 84.6% |
| Eight seeded 120-second runs with 25 samples each | 30,031 B | 2,475 B | 91.8% |

The browser test runs the page script in jsdom and compares UTF-8 JSON for a host reply with the old limits (20,000 characters and 100 elements) and the preview. Full mode returned 51,700 B and all 270 controls. See `browser-snapshot-limit.test.ts`.

The play test compares MCP text content for the same simulated editor response with the previous full shaping and default shaping. The contact sheet and last frame were separate image blocks before, only the last preview remains by default. Image bytes are excluded. See `test_play_run.py`. The headless mode skips capture work in an active Unity session. No editor timing or standalone player performance was measured.
