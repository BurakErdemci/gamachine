# Messages during a turn

The wake stream sends `queue_changed` with `conversation_id` when the list changes.
Read `GET /conversations/{id}/queue` on this event, chat open and reconnect.
The list is authoritative across disconnects and restarts.

The turn stream emits `user_injected` with ordered `row_ids`, `client_ids` and
`text`. The transcript stores the preceding assistant text, each user message,
and the rest of the answer in that order. A self-started turn sends the same
event through the wake stream. Claude correlates UUIDs on replay. Codex
correlates user items by client ID and restores unplayed steers on interruption.
