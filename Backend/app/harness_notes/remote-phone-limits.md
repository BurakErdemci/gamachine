---
title: What can I and the user do when a chat is driven from the phone (remote control)?
keywords: telefon, uzaktan, uzak kontrol, qr, iphone, mobil, onay, remote, phone, relay, pairing, web push, paired device, web remote
covers:
---
Remote control is off by default. Pair a phone or browser from the desktop with a QR code and approve the pairing on the PC. The agent still runs on the PC.

- A paired user can watch chats, answer approval and question cards, stop a turn, and send messages and slash commands. If a turn is running, the message is queued.
- The paired user can change approval mode, choose a ready provider and model for a chat, or request an effort level the desktop's active model supports. Choosing an effort turns off Ultracode.
- The first card answer wins. An answer from the phone closes the card on the desktop.
- The web remote can view the agent tab's status and preview, halt it, and answer cards. Agent browser tab navigation stays on the desktop.
- The web remote can halt computer use and access allowlisted workspace file and settings operations. API keys, workspace authorization, and remote pairing stay on the desktop.
- The relay carries encrypted chat traffic, including shared chat files. Text the agent prints can reach the paired device.

Sources: Backend/app/remote/rpc.py, Backend/app/remote/ui_dispatch.py, Backend/app/remote/bridge.py, docs/remote-control.md.
