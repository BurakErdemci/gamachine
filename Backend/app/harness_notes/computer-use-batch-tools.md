---
title: How do computer_run_steps, computer_confirm_risky_step and the clipboard tools work?
keywords: toplu adım, pano, riskli adım, onay, kopyala, yapıştır, run steps, clipboard, confirm risky step, batch, expect, wait_for, copy, foreground
covers: computer_run_steps, computer_confirm_risky_step, computer_clipboard_read, computer_clipboard_write
---
Send computer-use tool arguments inside args.

- computer_run_steps takes pid, optional window_id, and 1 to 64 steps. Use {"tool": NAME, "args": {...}} or {NAME: {...}}. Names are click, double_click, right_click, set_value, type_text, press_key, hotkey, scroll, or drag without computer_. Steps inherit pid and window_id and cannot change them.
- Set delay_ms from 0 to 2000 between steps. A step can add wait_for, expect, and timeout_ms. Each check field accepts one check or up to four. Read the per-step results before deciding what to do next.
- Call computer_confirm_risky_step with pid and a summary before deleting, purchasing, sending, publishing, overwriting, or downloading with the user's account. It asks for approval and performs no input. Actions identified as risky are still gated.
- computer_clipboard_read uses the clipboard grant. computer_clipboard_write takes text and needs no card.

Sources: Backend/app/computer_use/policy.py, Backend/app/computer_use/server.py, Backend/app/computer_use/gate.py.
