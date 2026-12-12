# VoxelLive 3.3.1 — Windows PC Bridge and Event to Keybind

## Build output

The GitHub Actions workflow produces two artifacts:

- `VoxelLive-Independent-3.3.1-debug` — Android APK.
- `VoxelLive-3.3.1-PC-Bridge-Windows` — Windows `VoxelLive-PC-Bridge.exe`.

## Pairing

1. Start `VoxelLive-PC-Bridge.exe` on Windows.
2. Read the PC's LAN IP and pairing code in its console window. The code is stored under `%APPDATA%\VoxelLivePCBridge\config.json` so it remains the same after restart.
3. Put the Android device and PC on the same trusted Wi-Fi/LAN.
4. In VoxelLive, open `PC Bridge`, enter PC IP, port `8768`, and the pairing code, then choose `Save & Connect`.
5. Finity status in the Android notification indicates whether the paired PC Bridge answers the authenticated health check.

Do not port-forward the Bridge to the public internet. The pairing token is a secret. Windows keyboard input goes to the currently focused app/window.

## Event rules

- Gift: exact gift-name mapping, one row per rule (`Rose = A`). A completed gift streak uses its final repeat count.
- Like: counter is per viewer. With target 20, the key is triggered at 20, 40, 60, and later multiples.
- Follow: one trigger per stable viewer ID per LIVE session. `LiveEndEvent` or a changed LIVE room ID resets the session. A temporary disconnect/reconnect does not reset Anti-Spam.
- Share: Anti-Spam defaults ON and allows one trigger per viewer/session. Turning it OFF allows every share event.
- Comment: exact, case-sensitive text matching.

Supported keys: A–Z, 0–9, Space, Enter, Escape, Tab, Backspace, arrow keys, and F1–F12. Each key is tapped (down/up) through the Windows SendInput API and repeat actions use the configured delay. Input goes to the currently focused foreground application. Click inside the Roblox gameplay window before testing. If Roblox still ignores standard Windows SendInput while focused, that experience/client may filter synthetic input; this Bridge does not inject into game processes or bypass anti-cheat protections.

## Validation status

The Python unit tests cover per-viewer Like thresholds, Follow deduplication, Share Anti-Spam, exact Comment matching, Gift repeat handling, key validation, and existing Real Chat behavior. This is not a substitute for a real Android + TikTok LIVE + Windows + focused game test. The original backend remains a compiled `server.pyc` payload and was not modified.


### 3.3.1 multi-rule editor

Dashboard controls: Add Gift, Saved Gift, Simulate Gift, Delete Gift; Add Like, Add Follow, Add Share, and Add Comment. Each event type can store up to 100 rules. Saved rules can be individually enabled/disabled or deleted. Simulate Gift requires an active paired Windows Bridge and sends one test key press for the selected enabled gift.
