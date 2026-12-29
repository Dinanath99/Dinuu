<p align="center"><img src="dinuu.svg" width="82" alt="Dinuu logo"></p>

# Dinuu

**A native Linux file manager with a built-in notebook, Google Drive access and wireless Android browsing.**

Built by [Dinanath](https://github.com/Dinanath99) with Python, GTK 4 and SQLite. Developed on Ubuntu 24.04 · Application version 1.18.0

![Dinuu in dark mode showing a project folder, breadcrumb navigation, pinned folders and the preview panel](docs/screenshots/browser.png)

## A project workflow

Open a project, press **F3** for a second pane and drag files between folders. Type to filter the current folder, use **F4** to inspect a file, then press **Ctrl + Shift + J** to record the next step in Notebook. Local browsing and notes work offline.

| Area | What you can do |
| --- | --- |
| Files | Browse in tabs, switch between grid and list, pin folders, zoom with Ctrl + scroll and extract ZIP files. |
| Storage | Find large files, review duplicate candidates and restore items from Trash. |
| Google Drive | Switch accounts, search across Drives, copy between accounts and preview images, PDFs and videos. |
| Android | Pair a phone over the local network, browse shared folders and transfer files through KDE Connect. |
| Notebook | Write daily and weekly notes, track goals and schedule task reminders. |

## Notebook

![Dinuu Notebook with a sample daily note, weekly goals and searchable daily archive](docs/screenshots/notebook.png)

The screenshots show the running GTK application in an isolated desktop session with sample files and notes.

## Run on Ubuntu 24.04

From the repository root in a graphical desktop session, install the Python bindings and desktop libraries with the Ubuntu package manager.

```bash
sudo apt update
sudo apt install python3-gi python3-gi-cairo python3-cairo gir1.2-gtk-4.0 \
  gir1.2-gnomedesktop-4.0 python3-pil python3-requests poppler-utils
/usr/bin/python3 -I dinuu.py "$HOME/Documents"
```

Omit the folder argument to start in Workspace. Use **Ctrl + L** to enter a path. The Projects shortcut points to `~/Projects`. Create that directory if you want to use the shortcut. Running from source leaves the system default file manager unchanged.

### Optional integrations

| Feature | Setup |
| --- | --- |
| Google Drive | Add a Google account in GNOME Settings → Online Accounts and enable Files. Open Google Drive in Dinuu. Authentication uses the desktop account service. |
| Android | Install `kdeconnect` and `sshfs`. Pair the devices on a trusted LAN, grant filesystem access in the phone app and choose a device under Phone 1 or Phone 2. |
| Video | Install `libgtk-4-media-gstreamer` and the GStreamer plugins needed for your codecs. |
| Archives | Install `file-roller` for compression and additional formats. |
| Reminders | Use a systemd user session with `libnotify-bin` and `pulseaudio-utils`. Keep the checkout at a stable path after scheduling alarms. |

**Data safety** — Test transfers with disposable files first. Deleting an item on a phone can permanently remove it. Drive operations affect the connected account. Preferences live in `~/.config/dinuu/` and the local notebook database lives in `~/.local/share/dinuu/notebook/`. A source checkout and an installed copy under the same user share this state.

## Keyboard shortcuts

| Keys | Action |
| --- | --- |
| Ctrl + T / Ctrl + W | Open / close a tab |
| Ctrl + L / Ctrl + F | Enter a location / search a folder |
| Alt + Left / Right / Up | Go back / forward / up |
| F2 / F3 / F4 | Rename / split view / toggle preview |
| Ctrl + H | Toggle hidden files |
| Ctrl + Shift + J | Open Notebook |

## Engineering notes

- **File browser** · [dinuu.py](dinuu.py) coordinates GTK views, selection, file operations and background scans. Workers hand results back to the GLib event loop.
- **Cloud access** · [drive.py](drive.py) talks to Google Drive over HTTP. A loopback server handles video range requests so the player can seek within remote files.
- **Media** · [reader.py](reader.py) handles image and PDF previews using Pillow and Poppler.
- **Local storage** · [notebook.py](notebook.py) stores notes and tasks in SQLite. [reminders.py](reminders.py) schedules alarms through systemd user timers.

## Performance

In a controlled Ubuntu 24.04 test with 2,000 local text files, the median time to the first listed filename was **380 ms** for Dinuu and **1,629 ms** for Nautilus 46.4. This measures the first visible result, excluding full thumbnail generation and network folders. See [benchmark methodology and limitations](Performance.md) for the recorded environment and memory measurements.
