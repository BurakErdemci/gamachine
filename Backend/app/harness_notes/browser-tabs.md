---
title: How do browser_tabs and browser_use_tab work, and which tab can the agent reach?
keywords: sekme, sekmeler, tarayıcı sekmesi, açık sayfa, tab, tabs, use tab, switch tab, agent tab, user control, kullanıcı kullanıyor, busy
covers: browser_tabs, browser_use_tab
---
Browser page tools act on one agent tab per chat.

- browser_tabs lists the chat's tabs with id, title, url, active, agent, and userTouched. Other tabs show an origin and title. The agent tab can show the full URL.
- browser_use_tab(tab_id) changes the agent tab without switching the user's visible tab. Call browser_tabs to find the target, then take a fresh browser_snapshot after switching.
- An unknown or other-chat id returns no_tab. If the current agent tab is executing a command, changing tabs returns busy. A tab the user has interacted with can return user_control.
- On user_control, tell the user and leave the browser alone until their next message.
- Switching tabs drops old page grants and cards. A paused download keeps its own card.
- There are at most eight live tabs across chats. Opening another can evict an unused tab or return too_many_tabs.

Sources: Backend/app/browser_use/server.py, Frontend/frontend/main/helpers/browser-host.ts, Backend/app/routes/conversation_routes.py.
