# Queued message receipts

The renderer assigns a random `queue_id` when it queues a message. A delivery
attempt has a separate `client_id`. A retry keeps the queue ID and replaces
the attempt ID. The renderer sends both fields to `POST /chat-inject/{id}`
or to `POST /chat-stream` when a queued message opens a new turn.

Each attempt has at most one provider decision. Both streams can carry the
same decision. An example frame for a conversation follows.

```json
{"type":"queued_consumed","conversation_id":42,"queue_id":"q1","client_id":"a1"}
```

* `queued_consumed` removes only the matching attempt. In a live turn the
  ordered frame also places the injected user row between assistant messages.
  The wake copy can reach the renderer before earlier tool events.
* `queued_returned` restores that attempt to the editable queue. A refused
  opening turn pauses automatic dispatch to prevent a retry loop.
* `user_injected` still carries display text for transcript storage. A legacy
  `user_injected_dropped` lists unread attempts in `client_ids`.

Claude correlates the UUID on its SDK user envelope with the replayed UUID.
Codex accepts a matching user-message notification or successful steer reply,
and uses the turn ID for an opening request. A timed-out steer remains
undecided unless its matching notification arrives. One-shot providers wait
for provider output confirming prompt processing. Agy waits for a completed
user input step or a successful turn result. API adapters acknowledge a successful SDK stream open
or a successful blocking call. Codex handles its local usage command on
successful lookup. These transport boundaries cannot establish how the
model interpreted the prompt. An opening that ends with no handoff returns
its attempt, unless a running session took responsibility for it.

On reconnect the renderer reads `GET /conversations/{id}/turn-events?queue_only=true`.
The owner-checked response contains `queue_events`, a list of up to 512 recent
decisions for that conversation, oldest first, and `queue_pending`, the
attempt IDs still awaiting a decision. The endpoint supplies the conversation
ID through the path. Both records survive compaction and stream replacement.
Decisions expire on backend restart or conversation deletion. A parked
opening also has its queue ID and attempt ID linked to the stored input
row in SQLite. Restart restores these pending attempts before another turn
can carry them. A returned draft stays out of the transcript and provider
history. A retry replaces that draft by queue ID.

After replay, a submitted attempt missing from both records returns to the
editable queue with automatic sending paused. Requests still in flight when
the snapshot was taken are exempt. If a turn ends without a decision or the
POST never returns, the renderer checks again 120 seconds after dispatch.
A pending attempt gets another check in 120 seconds. A missing or unavailable
decision restores the draft paused. A late matching consumption still removes
the restored draft until a new attempt starts.
An explicit refusal of a mid-turn injection allows the normal queue to drain.
