---
title: What can the agent browser not do or reach?
keywords: tarayıcı sınır, yasak, indirme, indirilenler, projeye kopyala, localhost, yerel dosya, izin, kamera, limits, blocked, private address, permissions, download, file url
covers: browser_downloads, browser_download_to_project
---
The agent browser opens public HTTP(S) pages and loopback development servers. Gamachine ports, private network addresses, and link-local addresses are refused.

- Local file URLs are limited to the chat's workspace and eligible files in the OS temporary folder. A file page cannot load network resources. Public pages cannot reach private addresses or local files.
- Page permissions such as camera, microphone, geolocation, notifications, and clipboard read are denied.
- Agent downloads go to Downloads with a unique name. One download card is required unless the initiating click already covered that file or browser cards are off. On needs_approval, tell the user and check browser_downloads afterward. Leave the original link alone. browser_downloads can wait with wait_ms.
- Executables, installers, scripts, shortcuts, disk images, and macro-enabled documents are blocked even with approval, including deceptive double extensions. If the user takes over the tab, a waiting download can become the user's download.
- browser_download_to_project(id, dest, overwrite=false) copies a completed download to a relative path under Assets/ with the same file type. Links, parent traversal, hidden names, invalid paths, Editor or Plugins folders, and code or plugin files are refused. An existing destination requires overwrite.
- Pop-ups are blocked from opening freely. An allowed download can still finish from a pop-up. Logins are shared across tabs. Login and form actions follow browser-form-tools.
- Stop halts browser tools until the user's next message.

Sources: Backend/app/browser_use/server.py, Backend/app/browser_use/gateway.py, Backend/app/browser_use/policy.py, Frontend/frontend/main/helpers/browser-url-policy.ts, Frontend/frontend/main/helpers/browser-host.ts.
