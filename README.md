<div align="center">

# TransferTCP

**Send files and folders between computers on the same network. No account, no cloud.**

[English](README.md) | [Türkçe](README.tr.md)

![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)
![Platform: Windows](https://img.shields.io/badge/platform-Windows-0078D6.svg)
![Python 3.12](https://img.shields.io/badge/python-3.12-3776AB.svg)
![GUI: PyQt6](https://img.shields.io/badge/GUI-PyQt6-41CD52.svg)
![Transport: TLS 1.3](https://img.shields.io/badge/transport-TLS%201.3-informational.svg)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/transfertcp-dark.webp">
  <source media="(prefers-color-scheme: light)" srcset="docs/images/transfertcp-light.webp">
  <img alt="TransferTCP main window: nearby devices on the left, drop zone and active transfers on the right" src="docs/images/transfertcp-light.webp" width="860">
</picture>

<sub>Screenshots show the Turkish interface with sample data.</sub>

</div>

## Highlights

- **Finds other devices by itself.** Computers running TransferTCP on the same network show up in the device list; you can also add one by IP address.
- **Encrypted, and you decide.** Transfers run over TLS 1.3 and both computers prove who they are. Before anything is written to disk you see who is sending which files and folders, and how much; trusted devices can be accepted without asking, per device.
- **Robust.** Interrupted transfers are retried and resume from the partial file. A SHA-256 check confirms the received file, and a half-received file never replaces the real one.
- **In your control.** Pause, resume and cancel; speed limit, concurrent-transfer limit and chunk size are settings; waiting transfers are listed as queued.
- **Folders included.** Drag files or whole folders onto the window; folders arrive with their inner structure.
- **Text and links too.** **Send Text** sends a short note or a link to a trusted device; it opens there in a window with a one-click **Copy**.
- **Stays out of the way.** Closing the window hides the app in the system tray; optional start at login.
- **Looks the way you want.** Light, dark or system theme, ten accent colors, Turkish and English.

## Features

### Transfers

| Feature | Details |
|---|---|
| Device discovery | UDP broadcast on the local network; devices that stop answering are marked offline. Favorites (star) and manual add by IP address and port. |
| Sending | Drag and drop, or **Select File** / **Select Folder**. A target must be selected first; while no online device is selected the send controls are disabled. Select several devices (Ctrl+click, Shift+click, Ctrl+A) to send the same files, folders or text to all of them at once. |
| Receiving | Each send arrives as one question: the sender's name and address, the top-level files and folders with their sizes, and the total; accepting lets exactly those files in, under those names. **Decline** is the default button and writes nothing; an unanswered question is declined after 2 minutes. **Trusted Devices** (Settings > Security > **Manage**) sets **Accept Without Asking** per device (once the device has proved its identity) or removes a device. Files go to the download folder you choose. An existing file with the same name is replaced atomically only if **Overwrite Files with the Same Name** is on (it is by default); otherwise, or if the target is locked, the new file is saved as `name (1).ext`. |
| Text | **Send Text** (drop zone button, **File > Send Text…** with **Ctrl+T**, or a device's right-click menu) sends up to 100,000 characters; dragging text or a web link onto the drop zone opens it prefilled. The receiver sees it in a window with **Copy** (and **Open Link** when the text is a single web address); the notification names only the sender, not the text. Both sides keep it in the history. Needs version 1.0.9 or later on both computers. |
| Reliability | Automatic retries after a dropped connection, resume from the partial `.part` file, SHA-256 verification of the finished file. A verified transfer says **SHA-256 verified** on its card; **Copy SHA-256** in its right-click menu copies the digest. |
| Control | Pause, resume and cancel a transfer; **Cancel Transfers** cancels everything active (the button appears when more than three transfers are active). Speed limit in MB/s (0 = unlimited), 1 to 10 concurrent transfers, 512 KB to 4 MB chunk size. |
| History | Finished transfers and texts are stored in a local SQLite database and can be viewed (**Ctrl+H**), searched (also inside texts) and cleared. |

### Application

| Feature | Details |
|---|---|
| Tray | Closing the window (X) hides it to the tray. Quit with **Ctrl+Q**, **File > Exit** or the tray menu. A tray menu offers Show/Hide, Settings, Theme, Language and Exit. |
| Notifications | Desktop notifications when a file or folder transfer finishes or fails, and for trust requests, shown while the window is not in the foreground. Can be turned off. |
| Start at login | **Start at Login** setting, off by default. Optionally start minimized to the tray. |
| Appearance | Theme, language and accent color can be changed from the title bar or from Settings, where the choice is previewed live and reverts on Cancel. |
| First run | A single welcome window asks for the device name and download folder. Closing it keeps the computer name and the Downloads folder. |
| Single instance | Starting a second copy brings the running window to the front. |
| File Explorer | **Add to Right-Click Menu** (Settings > General, off by default, current user only) adds **Send with TransferTCP** to the right-click menu of files and folders and TransferTCP to the **Send to** menu (for several items). It opens a window to pick one or more online devices. |
| Updates | Daily update check, optional automatic install, server notices. See [Updates and notices](#updates-and-notices). |

## Installation

### Official binary

A single-file Windows build is available from **https://macik.com.tr**. It needs no installation. Run it on both computers. If Windows Defender Firewall asks on first start, allow access on **private networks**.

Each [GitHub release](https://github.com/Aseloth99/transfertcp/releases/latest) also carries an exe built from this repository's source at that version's tag. It takes its updates from the same channel as the official build.

**Unattended install:** the same exe saved as `TransferTCP-Katılımsız.exe` (any file name containing "Katılımsız" or "Katilimsiz" works) installs TransferTCP for the current user when opened, without questions or administrator rights: it goes to `%LOCALAPPDATA%\Programs\TransferTCP`, gets Start menu and desktop shortcuts and an entry in Settings > Apps, where it can be removed (or `TransferTCP.exe --kaldir`, with `--sessiz` for a silent removal). Under any other name the exe runs as a portable app.

### From source

Requires Python 3.12 and a desktop session.

```bash
git clone https://github.com/Aseloth99/transfertcp.git
cd transfertcp
python -m pip install -r requirements.txt
python main.py
```

`python main.py --minimized` starts the app hidden in the tray. For scripts, see [Command line](#command-line-for-scripts-and-ai).

## Usage

1. Start TransferTCP on both computers (same local network).
2. Pick the other computer in the **Devices** list on the left. Use **+** to add one by IP address if it is not listed (for example on a different subnet), and **Refresh** to rescan.
3. Drop files or folders on the drop zone, or use **Select File** / **Select Folder**.
4. On the receiving computer, confirm the trust request the first time (the dialog shows the sender's fingerprint). Later transfers from a trusted device need no confirmation.
5. Watch progress in the transfer list. Use the pause and cancel buttons on an item, **Clear List** to remove finished entries, or **Cancel Transfers** to stop everything that is active.

After the first run the app starts hidden in the tray by default (**Start Minimized to System Tray**). Click the tray icon, or start the program a second time, to bring the window up.

### Keyboard shortcuts

| Shortcut | Action |
|---|---|
| `Ctrl+O` | Send File (File menu) |
| `Ctrl+T` | Send Text (File menu) |
| `Ctrl+H` | Transfer History |
| `Ctrl+,` | Settings |
| `F1` | About |
| `Ctrl+Q` | Quit the application (the window's X only hides it) |

### Settings

| Tab | Options |
|---|---|
| General | Device name; theme and language; **Start at Login**, **Start Minimized to System Tray** (on by default); desktop notifications. |
| Transfer | Download folder; transfer port (1024 to 65535, default 38520); chunk size; speed limit; concurrent transfers; **Automatically Open File After Transfer**; **Overwrite Files with the Same Name**. |
| Network & Advanced | Logging and log level; transfer history; **Check for Updates Automatically**, **Install Updates Automatically**; **End-to-End Encryption (TLS 1.3)**; **Accept Files from Anyone Without Asking** (off by default); **Clear Trusted Devices**. |

The configuration file is `config.json` in the per-user application folder (`%APPDATA%\TransferTCP` on Windows). A `config.json` next to the program is only read once, as a seed, when no user configuration exists yet.

## Network and security

| Item | Value |
|---|---|
| Transfers | TCP, port 38520 by default (changeable in Settings). |
| Discovery | UDP broadcast, port 38521; if it is busy the app falls back to 38522, then 38523. |
| Encryption | After a JSON handshake that negotiates capabilities, the connection is upgraded to TLS 1.3 when both sides allow it. |
| Trust | Each device presents a fingerprint, a SHA-256 hash of local hardware and OS identifiers. It is advertised during discovery and shown in the incoming-transfer window. Over an encrypted connection the sender must also prove its identity with its own TLS certificate (mutual TLS); the receiver pins that certificate when you accept the device, so a copied fingerprint is never enough to send you files. The first contact needs your approval, and so does a device trusted with an earlier version the first time it proves its identity; a device whose identity or certificate changes, or that cannot prove a pinned identity, is always asked about with a warning. When sending, TransferTCP also remembers a trusted device's TLS certificate from the first encrypted transfer to the address it already knows for that device; this never turns on **Accept Without Asking** for files from that device. If a different certificate shows up later, it asks before sending (a reinstall or another Windows account on that PC changes it too), and it never sends to that device without encryption. |

TLS uses a self-signed certificate generated on first run and no certificate authority, so protection rests on you approving the fingerprint the first time. Treat it as a tool for networks you trust. Turning encryption off in Settings sends data in plain TCP.

## Updates and notices

- Once a day (if **Check for Updates Automatically** is on) the app asks `macik.com.tr` whether a newer version exists. An **Update · vX** button appears in the title bar and tray menu when one does.
- Downloads are accepted only over HTTPS from `macik.com.tr` and are checked against the SHA-256 checksum supplied by the server. The running executable is then swapped and the app restarts. If the new version fails to start twice in a row, the previous executable is restored and that version is not offered again.
- With **Install Updates Automatically** the update is installed silently while the app is idle (no active transfers, no open dialog, main window hidden or minimized), and only if the server supplied a checksum. Otherwise the update button opens a dialog with the release notes.
- In-app installation works for the packaged Windows executable. A copy running from source only reports that an update exists.
- The server can also publish a one-line notice. It appears at the top of the window and can be dismissed with its close button.

## Command line (for scripts and AI)

`TransferTCP.exe --cli <command> [options]` sends files, folders and text to devices this PC already trusts, and lists devices, without opening a window: no tray icon, no notifications, no update check. It also works while the window is open. From source: `python main.py --cli <command>`.

Every line on stdout is one JSON object: progress lines `{"event":"progress",...}` and, last, exactly one result, `{"ok":true,...}` or `{"ok":false,"error":{"code":"...","message":"..."}}`. Keys are English. Exit codes: `0` success, `1` the job failed, `2` wrong command, option or value. `--result FILE` also writes the result to a JSON file.

| Command | What it does |
| --- | --- |
| `devices` | Trusted devices and the devices found on the network now, with `online`, `ip` and `can_send`. `--wait SECONDS` sets the search time (default 3; `0` lists the trusted devices without searching) |
| `send <file or folder>... --to DEVICE` | Sends files and folders; a folder keeps its own name as the top folder. `--timeout SECONDS` gives up and cancels what is unfinished |
| `send-text "<text>" --to DEVICE` | Sends a short text or link; `--stdin` reads it from stdin |
| `status` | This PC's device name, fingerprint, addresses, port, download folder, and whether the window app is running (so it can receive) |
| `help [command]` | Every command, option and example, as JSON |
| `version` | The app version |

```powershell
PS> $r = .\TransferTCP.exe --cli send "D:\Reports" --to Laptop | Select-Object -Last 1 | ConvertFrom-Json
PS> $r.ok, $r.totals.ok, $r.device.ip
True
14
192.168.1.20
```

Only devices this PC already trusts can be targets: a device becomes trusted after one transfer in the window, in either direction, once it is accepted. The command line never pairs, accepts or receives; receiving stays in the window. `--to` takes a device name (a name you gave it in the window works too), its `id` from `devices`, or its IP address; `IP:PORT` connects without searching the network, for other subnets or VPNs. The command line sends only over TLS; if the receiver has encryption turned off, nothing is sent and the result reports `encryption_required`. Before anything is sent, the receiver must present the trusted device's identity and the TLS certificate remembered for it; otherwise nothing is sent and the result reports `identity_mismatch`. The command line never asks and never replaces a remembered certificate. A certificate is remembered when you send to that device once from the window. If none is remembered yet, nothing is sent and the result reports `identity_not_pinned`: send to it once from the window, or add `--pin` to trust the certificate it presents now (the result then says `identity_pinned_now: true`). With `IP:PORT` at an address where no trusted device was last seen, only devices with a remembered certificate are accepted, or, with `--pin`, the single trusted device without one. A name you gave a device in the window belongs to its address, as in the window, and is used only if that trusted device answers there. The command line never adds devices to the trusted list. TransferTCP must be running on the receiving computer. Each entry in `files` reports `ok`, `failed` (with `error_code` and `error`) or `cancelled`; while a send runs, `file_progress` lines carry bytes, percentage, speed and remaining time. A dropped connection is retried for about a minute, as in the window. Non-ASCII characters on stdout are written as `\uXXXX` escapes, so Windows PowerShell 5.1 reads them correctly. In `cmd.exe`, use `start /wait` or pipe the output so the shell waits for the result. To stop a send, end the process or press `Ctrl+C` in the terminal: unfinished files are cancelled, the receiver is told, and the result reports `cancelled`. If the receiving computer cancels, the result reports `cancelled_by_receiver` (exit code `1`).

## Architecture

```mermaid
flowchart LR
    subgraph GUI["src/gui"]
        MW["Main window"]
        DL["Device list"]
        TI["Transfer items"]
        TR["Tray, toasts, dialogs"]
    end
    APP["src/app.py<br/>Application controller"]
    subgraph CORE["src/core"]
        DISC["discovery.py<br/>UDP broadcast"]
        SRV["server.py<br/>receive"]
        CLI["client.py<br/>send, retries"]
        TM["transfer.py<br/>queue and workers"]
        CR["crypto.py<br/>TLS identity, trust"]
        PR["protocol.py<br/>messages, capabilities"]
    end
    DB[("SQLite<br/>history, devices")]
    GUI <--> APP
    APP --> DISC
    APP --> SRV
    APP --> CLI
    APP --> TM
    SRV --> CR
    CLI --> CR
    SRV --> PR
    CLI --> PR
    APP --> DB
```

```text
main.py                  entry point: single-instance lock, DPI, crash log, start/stop wiring
src/
  cli.py                 command line (--cli): devices, send, send-text, status
  app.py                 Application controller: connects core components and GUI
  core/
    discovery.py         UDP presence broadcasts, device table, manual devices
    server.py            TCP listener: handshake, trust approval, receive, resume, integrity
    client.py            Sender: handshake, TLS upgrade, chunks, retries
    transfer.py          Transfer queue and worker threads
    protocol.py          Length-prefixed JSON messages, capability negotiation
    crypto.py            Device certificate, TLS 1.3 contexts, fingerprint, trust store
    netio.py             Socket helpers (keepalive, listen sockets, exact reads)
  models/                Device and Transfer models, SQLite database
  gui/                   Main window, device list, transfer items, settings, dialogs, tray, toasts
  utils/
    config.py, paths.py  Settings and per-user folders (Windows, macOS, Linux)
    locales.py           Turkish and English strings
    updater.py           Update check
    update_installer.py  Download, SHA-256 check, install
    self_update.py       In-process executable swap with rollback
    update_policy.py     URL and checksum rules for updates
    remote_notice.py     Server notice parsing
    startup.py           Start at login (Windows Run key; macOS and Linux via autostart_unix.py)
    notify.py            Desktop notifications
    cli_io.py            --cli plumbing: JSON Lines output, argument parsing, console attach
tests/                   unittest suite (isolated user folders, loopback sockets, no real registry writes)
assets/                  Icons and QSS themes (dark, light)
```

## Build

```bash
python -m pip install -r requirements-build.txt
python -m PyInstaller TransferTCP.spec --noconfirm --clean
```

The single-file executable is written to `dist/TransferTCP.exe`. The spec embeds `assets/` and the icon, and `file_version_info.txt` provides the Windows version resource (its version must match `UpdateChecker.CURRENT_VERSION` in `src/utils/updater.py`; a test checks that).

## Tests

```bash
python -X utf8 -m unittest discover -s tests
```

The tests use the Qt offscreen platform, redirect the user's application folders to a temporary directory, bind loopback sockets only and block writes to the real Windows registry. Some tests are skipped on Windows because they cover POSIX-only behavior.

## Platform support

Windows is the primary platform and the only one the project is run on. The macOS and Linux code paths (configuration folders, start at login, notifications) are covered by unit tests with fakes but have never been run on those systems; treat them as experimental. In-app self-update is Windows-only.

## License

The source code is released under the [MIT License](LICENSE).

TransferTCP uses PyQt6, which is available under GPL-3.0 or a commercial license. The source code here is MIT; if you distribute binaries, PyQt6's license terms apply to them. TLS and certificate handling use the [cryptography](https://cryptography.io) package.
