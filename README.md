# Water Reminder for Windows 11

![Python](https://img.shields.io/badge/Python-3.10+-3776AB?style=for-the-badge&logo=python&logoColor=white)
![Windows](https://img.shields.io/badge/Windows-10%20%7C%2011-0078D6?style=for-the-badge&logo=windows&logoColor=white)
![License: MIT](https://img.shields.io/badge/License-MIT-green?style=for-the-badge)

An hourly hydration reminder that lives in the system tray and shows a **real, always-on-top
overlay window** - not a toast notification - so Windows Focus Assist / "Do Not Disturb" and
maximized apps cannot hide it. The overlay stays on screen until you click **I HAVE DRUNK** (or
snooze, if enabled).

No third-party packages required. Runs on plain Python 3.10+ with Tk.

## Why I built this

I have ADHD, and maintaining a water-drinking habit is genuinely hard for me. There have been days where I simply forgot to drink water - not because I didn't want to, but because the cue never broke through. I'd look up and realize it was 8 PM and I'd had nothing all day.

I built this because a toast notification or a phone ping is too easy to dismiss without noticing. What I needed was something that *waits for me* - an always-on-top overlay that doesn't let me click away, snooze into oblivion, or hide behind Focus Assist. It stays on screen until I actually confirm I've had a glass. The sound chime, the un-dismissable card, and the per-day glass counter are all designed around the same idea: make hydration impossible to ignore, but low-friction to acknowledge.

It's the tool I wish I had for the days when my brain just doesn't send the "thirsty" signal.

<img src="assets/card.png" alt="Reminder overlay" width="560">

## What's in this repo

Only the files needed to run the app are tracked:

| File | Purpose |
|------|---------|
| `water_reminder.py` | The application (single-file, stdlib only) |
| `assets/water.ico` | Tray icon and window icon |
| `Start Water Reminder.vbs` | Double-clickable launcher with no console window |
| `.gitignore` | Keeps runtime data and build output out of git |

## Quick start

1. Double-click **`Start Water Reminder.vbs`** - no console window appears.
   Alternatively run `pythonw water_reminder.py` from this folder.
2. A water-drop icon appears in the notification area (Windows 11 may tuck it into the `^`
   overflow flyout - drag it onto the taskbar to pin it).
3. Right-click the icon for the menu:

   | Item | What it does |
   |------|--------------|
   | Remind me now | Shows the overlay immediately |
   | Pause / Resume reminders | Suspends the hourly schedule |
   | Settings… | Interval, snooze, sound, focus stealing, autostart |
   | Start with Windows | Toggles the Startup-folder shortcut |
   | Quit | Stops the app |

4. When the reminder appears, click **I HAVE DRUNK** (or press `Enter`). Press `S` to snooze.

## How it works

- **Default cadence:** one reminder 60 minutes after you confirm the previous one. Adjustable
  from 1 to 720 minutes in Settings.
- **Always on top:** the card is drawn as a layered `HWND_TOPMOST` window on the monitor under
  your mouse, with a dimmed backdrop across all monitors. It re-asserts topmost twice per
  second, so Focus Assist, full-screen video, and maximized windows cannot suppress it.
- **Cannot be dismissed accidentally:** there is no X button, and Alt+F4 / Escape / clicking
  elsewhere do nothing. Only confirming (or snoozing) closes it.
- **Sound:** a chime plays when the reminder shows, then again every 3 minutes (3 total) while
  ignored. Can be disabled in Settings.
- **Glasses counter:** each confirmation increments a per-day counter shown in the card and
  tray tooltip. Resets at midnight.
- **Single instance:** launching a second copy just brings up the reminder instead of starting
  a duplicate.
- **Sleep:** if the PC sleeps through a reminder, it appears as soon as you're back.

## Command line

```powershell
python water_reminder.py                 # normal start
python water_reminder.py --demo          # show the overlay immediately
python water_reminder.py --every 0.1     # reminder every 6 seconds (dev only)
python water_reminder.py --no-tray       # run without a tray icon
```

## Data & files (created at runtime)

| Path | Purpose |
|------|---------|
| `%APPDATA%\WaterReminder\config.json` | Interval, snooze, sound, opacity, glasses count |
| `%APPDATA%\WaterReminder\water-reminder.log` | Diagnostic log (rotated at ~400 KB) |
| `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\Water Reminder.lnk` | Created only if "Start with Windows" is enabled |

You can hand-edit `config.json` (close the app first) for `dim_opacity` (0–0.9), `steal_focus`,
`sound`, and `allow_snooze`.

To uninstall: quit from the tray menu, turn off "Start with Windows", then delete this folder
and `%APPDATA%\WaterReminder`.

## Optional: build a standalone .exe

You don't need to build anything - just run `water_reminder.py`. If you want a single
executable that doesn't require Python installed:

```powershell
powershell -ExecutionPolicy Bypass -File build_exe.ps1
```

This installs PyInstaller and produces `dist\WaterReminder.exe`. The tray icon, config, and
autostart all keep working in the packaged build.

The icon itself is generated by `tools/make_icon.py` (no third-party deps) if you ever need to
regenerate `assets/water.ico`.

## Requirements

- Windows 10 or 11
- Python 3.10+ with Tk (the standard python.org installer includes it)
- No `pip` packages needed

## License

MIT
