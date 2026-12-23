---
title: Which settings change what I can do?
keywords: ayarlar, anahtar, ek talimat, bağlayıcı, settings, switch, toggle, addendum, approval, computer use switch, browser switch, unity switch, connectors, blender switch, script tool
covers:
---
- Turn Unity MCP off to remove Unity tools. See unity-connection-states.
- Computer Use and Agent Browser are off by default. Turn on the appropriate switch to offer those tools in writable runs. Each also has its own card setting.
- Install and enable a connector under Settings > Connectors. It becomes available in eligible writable runs. See connectors.
- Approval mode is auto or balanced (Safe Auto). See approval-modes.
- The Agent settings can enable or disable run_script. The user addendum adds up to 4,000 characters to the guide. Approval and safety rules still apply.
- Each chat has a provider and model. The desktop's effort picker offers levels for the current model. A paired remote can also request a model or effort change.
- harness_status reports the live values its server can read. Use harness-tools to interpret the result.

Sources: Backend/app/agent_guide.py, Backend/app/routes/config_routes.py, Backend/app/computer_use/settings.py, Backend/app/browser_use/settings.py, Backend/app/connectors/launcher.py, Backend/app/harness_notes.py, Backend/app/remote/rpc.py.
