---
title: How do list_chats and send_chat_message let me leave a note in another chat?
keywords: sohbet, not, mesaj, posta, dal, mention, @, başka sohbet, mailbox, chat, branch, send, file, dosya, download, video, ek
covers: list_chats, send_chat_message, show_image, send_file
---
Use chat mail to send a note to another chat or branch of the same user. For linked computers, see team-link-tools.

- list_chats() lists other chats with their number, title, branch state, and whether they are running. It is available in API read-only runs.
- send_chat_message(to_chat_id, message) sends up to 4,000 characters. An idle chat wakes. A running chat gets the note after its turn. Use the user's @number or ask them to choose if the titles are ambiguous.
- No approval card opens. The recipient gets a system note attributed to the other chat's agent. User instructions take priority. The sender sees no reply unless the recipient sends a note back.
- Reply chains stop at depth two. One pair can exchange five notes per ten minutes.
- show_image(path, caption) shares a copy of an inline PNG, JPEG, GIF, or WebP, up to 20 MiB. send_file(path, caption) shares a downloadable file up to 30 MiB. Both require an absolute local path. Protected files are refused.
- Supported videos sent with send_file can play inside the chat. Read-only runs cannot send notes, files, or pictures.

Sources: Backend/app/agentic/mailbox.py, Backend/app/tools/tool_registry.py, Backend/app/unity_ai_mcp/tools/mailbox_tools.py, Backend/app/unity_ai_mcp/tools/show_tools.py, Backend/app/chat_files.py, Frontend/frontend/renderer/components/home/ChatFileCard.tsx.
