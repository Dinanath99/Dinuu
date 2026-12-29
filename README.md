<p align="center"><img src="dinuu.svg" width="76" alt="Dinuu logo"></p>
<h1 align="center">Dinuu</h1>
<p align="center">A Linux file manager for local projects, Google Drive and Android devices.</p>
<p align="center"><strong>Python · GTK 4 · SQLite · Ubuntu 24.04</strong></p>
<p align="center"><a href="#install-on-ubuntu-2404">Install</a> · <a href="#google-drive">Google Drive</a> · <a href="#notebook">Notebook</a> · <a href="#keyboard-shortcuts">Shortcuts</a> · <a href="Performance.md">Benchmarks</a></p>

![Dinuu showing three Google Drive tabs, quota, starred files and upload controls](docs/screenshots/drive-tabs.png)

Dinuu brings local folders and cloud accounts into a native GTK desktop application. Browse project files offline, copy a folder to another Drive account, then save a note about the next task. Built by [Dinanath](https://github.com/Dinanath99) · v1.18.1

*Screenshots show Dinuu running with sample files and notes from version 1.18.0. Drive accounts, quotas and listings are simulated for this gallery.*

## Install on Ubuntu 24.04

Use Terminal in a GNOME desktop session. These instructions target a new computer. Only the system package commands need administrator access.

**1. Install the desktop dependencies**

```bash
sudo apt update
sudo apt install git python3-gi python3-gi-cairo python3-cairo gir1.2-gtk-4.0 \
  gir1.2-gnomedesktop-4.0 python3-pil python3-requests poppler-utils \
  desktop-file-utils libgtk-4-media-gstreamer gstreamer1.0-plugins-good
```

**2. Get the source and install for your user**

```bash
mkdir -p "$HOME/Projects"
cd "$HOME/Projects"
git clone https://github.com/Dinanath99/Dinuu.git
cd Dinuu
sh install.sh
```

**3. Launch and check**

Press **Super**, search for **Dinuu** and open it. Alternatively, run the following command to start in your projects folder.

```bash
"$HOME/.local/bin/dinuu" "$HOME/Projects"
```

Open a folder, type part of a filename and press **Esc** to clear the filter. Press **F3** to switch to split view. The launcher persists across restarts and Ubuntu Files stays the default file manager.

<details>
<summary>Try it before installing, or update an existing installation</summary>

Run from the checkout after installing the dependencies. Close any running Dinuu session first.

```bash
/usr/bin/python3 -I dinuu.py "$HOME/Projects"
```

For an update, finish transfers and close Dinuu and Notebook. Back up any custom application code first. The installer refuses to overwrite existing files unless you explicitly request an update.

```bash
cd "$HOME/Projects/Dinuu"
git pull --ff-only
sh install.sh --update
```

The update replaces application modules, the icon and the launcher. The checkout and installed app share preferences and notebook data. Keep the checkout in place if you scheduled reminders while running from source.

</details>

## Google Drive

**New in 1.18.1** — Account tabs and upload controls share a compact toolbar. Type to filter a folder or press **Ctrl + F**. Press **Esc** to return to the folder path.

Select images or videos and click **Download** to save them directly to `~/Downloads`. The same action is available in the image preview and video player. Existing files keep their names and new copies receive a numbered suffix. To choose a different destination, right-click and select **Download to…**.

1. Install the GNOME account service if missing with `sudo apt install gnome-online-accounts gnome-control-center`.
2. Open **Settings → Online Accounts → Google**, sign in through Google and enable **Files**. Repeat for each account.
3. In Dinuu, select **Google Drive** in the sidebar. Use **Accounts** to revisit system settings. Reopen the Drive window after adding accounts.
4. Select an account tab to browse **My Drive**, **Shared with me**, **Starred**, **Recent** or **Trash**. **Search all** looks across accounts and **Storage** shows combined usage.

### Copy a link or transfer a folder

![Drive context menu showing Copy link, Download, Rename and Properties](docs/screenshots/copy-link.png)

- **Copy a link** — Right-click one item and select **Copy link**. Paste with **Ctrl + V**. The recipient still needs access. Manage sharing permissions in [Google Drive](https://drive.google.com/).
- **Upload** — Choose **Upload files** or **Upload folder** in the destination account. Start with a small test file and check the result in Drive.
- **Copy between accounts** — Drag selected items onto another account tab. Check the destination before confirming. Originals stay in place. Google documents may be converted to Office formats or PDF. Sharing permissions and revision history do not transfer.

Dinuu uses GNOME Online Accounts for authentication. Sign in again on each new computer. Keep credentials outside the repository.

## Local workspace

![Project folder in grid view with breadcrumbs, pinned locations and a selected file](docs/screenshots/browser.png)

Pin active folders, open two panes to move files, or use **Large files** and **Duplicates** to review storage. Toggle previews with **F4** and adjust grid size with **Ctrl + scroll**.

| Optional feature | Setup |
| --- | --- |
| Wireless Android access | Install `kdeconnect sshfs` via apt. Pair the desktop and phone on a trusted network, allow filesystem access in KDE Connect and select **Phone 1** or **Phone 2**. Phone deletions can be permanent. |
| Archives | Install `file-roller` for compression and additional archive formats. ZIP extraction is built in. |
| Reminders | Install `libnotify-bin pulseaudio-utils` and use a systemd user session. A login hook restores scheduled reminders. |

## Notebook

![Daily note, completed weekly goals and searchable archive in Dinuu Notebook](docs/screenshots/notebook.png)

Open **Notebook** to capture daily progress, review weekly goals and schedule tasks. Notes live in SQLite on the current computer. To migrate them, close Notebook on both machines, back up the destination and privately transfer the notebook directory. Check alarms on the new computer.

| Local data | Location |
| --- | --- |
| Installed app | `~/.local/share/dinuu/` |
| Notebook | `~/.local/share/dinuu/notebook/` |
| Preferences | `~/.config/dinuu/preferences.json` |
| Desktop launcher | `~/.local/share/applications/local.dinuu.Files.desktop` |

## Troubleshooting

- **Missing Python module** — Repeat the dependency step and use Ubuntu's `/usr/bin/python3`. A virtual environment may hide the system GTK bindings.
- **No app icon** — Run `~/.local/bin/dinuu` directly. Sign out and back in to refresh the desktop menu.
- **Empty Drive** — Check **Files** in GNOME Online Accounts, renew any expired login and reopen Google Drive in Dinuu.
- **Existing destination** — Review your installed copy and local edits before using the update command.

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
