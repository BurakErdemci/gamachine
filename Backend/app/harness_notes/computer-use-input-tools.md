---
title: How do computer_click, computer_type_text, computer_press_key, computer_hotkey, computer_scroll, computer_drag and the other input tools work?
keywords: tıkla, yaz, tuş, kısayol, kaydır, sürükle, menü, değer, click, type text, press key, hotkey, scroll, drag, menu, set value, delivery mode, background
covers: computer_click, computer_double_click, computer_right_click, computer_scroll, computer_drag, computer_type_text, computer_set_value, computer_press_key, computer_hotkey, computer_invoke_menu
---
Put arguments under args. Each input tool needs pid. Use the tool's schema for window_id and how to aim it.

- computer_click, computer_double_click and computer_right_click accept an element_token or coordinates. computer_scroll also needs direction. computer_drag uses from_x, from_y, to_x, and to_y.
- computer_type_text takes text. computer_press_key takes key, computer_hotkey takes a list of keys, and computer_set_value takes value. Aim set_value at the filename field in an Open or Save panel.
- computer_invoke_menu takes window_id and path. It is unavailable on Windows. Menus can be disabled in the background.
- Use background input by default. For foreground input supply delivery_mode="foreground" and window_id. Use computer_run_steps for several known steps.
- Unknown arguments and booleans in numeric fields are refused. Use only computer-use tools for desktop input.

Sources: Backend/app/computer_use/policy.py, Backend/app/computer_use/server.py, Backend/app/computer_use/platform/macos.py, Backend/app/computer_use/platform/windows.py, Backend/app/agent_guide.py.
