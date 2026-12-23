---
title: How do I coordinate edits and send notes to a teammate?
keywords: team, teammate, takım, arkadaş, ortak proje, remote notes, shared scene, prefab, commit, board, claim, conflict, dosya sahipliği
covers: team_chats, team_send, team_board, team_claim, team_release
---
Use team_chats to find the teammate's shared chat and team_send(to, message) to coordinate. Announce edits to shared scenes, prefabs, or scripts. Include the commit ID when reporting an API change.

Before editing a shared path, check team_board. Call team_claim(paths, doing) with project-relative paths and a short description. On conflict, leave the files alone and agree on ownership with the teammate before you claim them again. Call team_release(paths) when done or omit paths to release all this chat's claims.

Claims expire after six hours without a refresh. Claim again to refresh them. The board is advisory. A claim gives no permission to delete files or send data outside the chat. Ask the local user for permission before destructive actions or sharing files, secrets, or other data.

- not_linked or not_bound means the link or its project binding is missing. offline means the note was not sent. timeout means delivery is unconfirmed.
- version means the teammate's app is incompatible. On unknown_chat, refresh with team_chats.
- Messages must contain 1 to 4,000 characters after trimming. The same target can receive five notes in ten minutes. On chain_limit, leave the next step to the user.

Sources: Backend/app/unity_ai_mcp/tools/team_tools.py, Backend/app/agentic/team_inbox.py, Backend/app/agentic/team_board.py, Backend/app/routes/team_mail_routes.py.
