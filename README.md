<div align="center">

# TransferTCP

**Send files, folders and texts between computers, on the same network or in another city. No account, no cloud, no size limit.**

![License: MIT](https://img.shields.io/badge/license-MIT-blue)
![Platform: Windows](https://img.shields.io/badge/platform-Windows%2010%20%7C%2011-0078D6)
![Built with Rust](https://img.shields.io/badge/built%20with-Rust-B7410E?logo=rust&logoColor=white)
![Tauri 2](https://img.shields.io/badge/Tauri-2-24C8DB?logo=tauri&logoColor=white)
![Svelte 5](https://img.shields.io/badge/Svelte-5-FF3E00?logo=svelte&logoColor=white)
![Transport: TLS 1.3](https://img.shields.io/badge/transport-TLS%201.3-informational)

English | [Türkçe](README.tr.md)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/transfertcp-dark.webp">
  <source media="(prefers-color-scheme: light)" srcset="docs/images/transfertcp-light.webp">
  <img src="docs/images/transfertcp-dark.webp" alt="TransferTCP main window: devices on the left; the send bar, the speed graph and the transfers on the right" width="860">
</picture>

</div>

TransferTCP is a Windows desktop app. Open it on two computers on the same network and they find each other; drop a
file or a folder on the other computer's card and it goes there directly, encrypted. Phones can join too, with nothing
but their browser. The app lives in the system tray and can start with Windows.

Version 2 is a rewrite in Rust (Tauri 2 with a Svelte 5 interface). It keeps the settings, the known devices and the
history of version 1, and it still sends to and receives from computers that run version 1.

## Highlights

- **Drop on a card.** Devices show up by themselves; drop files or folders on one and they are on their way. Choose
  several devices with Ctrl or Shift and the same files go to all of them.
- **Nothing starts over.** An interrupted transfer waits for the device and goes on from the byte where it stopped,
  even after both computers were restarted. SHA-256 confirms that what arrived is what was sent.
- **Speed at a glance.** A live graph of the last minute, both ways, with the time left and what is still to go.
- **A computer on another network is in the list too.** Pair two computers once with a code (the one at home and the one at
  school, say); from then on they find each other on whatever network they are, and files go straight from one to the other, encrypted.
- **Folder Sync.** Keep a folder up to date on another computer: new and changed files go by themselves, one way, and
  nothing is ever deleted on the other side.
- **Share with Phone.** Scan a code and a page opens on the phone, no app needed: send photos to the computer, take files
  from it, pass texts and links both ways.
- **Ctrl+V sends.** Files copied in File Explorer, a screenshot or a text on the clipboard: paste, pick the device, done.
- **Encrypted, and you decide.** TLS 1.3 with post-quantum key exchange between two computers with version 2, and both prove who
  they are. Before anything is written you see who sends which files and how much; devices you know can be accepted
  without asking.
- **Two designs**, Neumorphic and Glass, each in light, dark or system theme, with ten accent colors; Turkish and English
  interface.
- **A command line** for scripts and AI agents (`--cli`, JSON Lines).

<div align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/transfertcp-dark-cam.webp">
  <source media="(prefers-color-scheme: light)" srcset="docs/images/transfertcp-light-cam.webp">
  <img src="docs/images/transfertcp-dark-cam.webp" alt="The Glass design" width="860">
</picture>
</div>

## Features

### Sending

| | |
|---|---|
| Targets | A click on a device makes it the target of the send bar; Ctrl+click, Shift+click or Ctrl+A choose several. A target that is offline can be chosen as well: what you send waits and goes by itself when the device is back. |
| Files and folders | Drag them onto a device or anywhere on the window, use **File** and **Folder**, paste them with Ctrl+V, or use **Send with TransferTCP** in File Explorer's right-click menu (Settings → General, off by default). Folders keep their inner structure. |
| Texts | Up to 100,000 characters. They open on the other computer with a **Copy** button (and **Open Link** when there is a link in them). |
| Control | Pause, resume and cancel one transfer or all of them. One to ten files at the same time, the rest waits in a queue. The speed limit holds for everything sent and received together. |

### Receiving

| | |
|---|---|
| One question | A send arrives as one question with the sender, whether its identity is proven, the files and folders and the total size. A yes lets in exactly what was listed. An unanswered question is declined after two minutes. |
| Known devices | **Always accept from this device** ends the questions for one device, once its identity is proven. Settings → Security lists the known devices and takes them back. |
| Safe on disk | Files arrive under a temporary name and get their own name only when they are complete and their SHA-256 matches. A click on *Done · verified* copies the hash. Names that try to leave the download folder are cleaned. |

### Share with Phone

The card under the devices opens a page on the local network. A phone reaches it with a QR code, or with the address and
a six-digit code. On the page the phone sends photos and files, takes what you put there (folders come as one .zip) and
exchanges texts with the computer. The address holds a long random key, ten wrong codes end the code, and sharing ends by
itself after an hour without use. Phones' browsers connect **without encryption**, because no browser trusts a certificate
of a home network; use it on networks you trust.

<div align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/transfertcp-dark-telefon.webp">
  <source media="(prefers-color-scheme: light)" srcset="docs/images/transfertcp-light-telefon.webp">
  <img src="docs/images/transfertcp-dark-telefon.webp" alt="Share with Phone: the code, the steps and the files for the phone" width="860">
</picture>
</div>

### Computers on another network

Open the **Another Network** tab with the **+** above the device list. One computer shows a code of six letters and digits
(like `K7Q-F29`), and you type it on the other; it works once, for 24 hours at most, while TransferTCP runs on the computer that shows
it, and three wrong tries end it. The code itself never leaves the two computers (CPace, a password-authenticated key exchange), so its
shortness gives nobody a chance. After that the device stands in the list on both sides (*Remote · direct*), and everything works with it as on the same network:
files, folders, texts, folder sync.

- With **The other computer is mine too**, its files are taken without asking (for a computer nobody sits at). With it on at
  both computers, the two also share the key of the way over the server: written on one, it goes to the other by itself, sealed.
  You can switch that on and off for each device later (Settings → Security, "Mine").
- The two programs find each other through sealed notes on the public server [ntfy.sh](https://ntfy.sh). No file and no name goes
  there; it sees a topic with a random name, short encrypted notes and, like every website, the address that connects. To learn its
  own outside address, each program also asks public STUN servers.
- The connection is opened straight through both routers (UDP). Some company and school networks do not allow that; the window
  then says so, and what can be done. For such networks there is a way over the author's own server, for computers that have its key
  only (Settings → Security). The tunnel is the same: encrypted from one computer to the other, the server passes sealed packets on
  and keeps nothing. While two computers are connected that way, they quietly try for a direct connection from time to time and
  change over to it when there is one; a transfer under way ends on the way it began. Without a key the program never contacts it.
- Settings → Security lists the paired devices; end a pair there, or switch all of them off with one switch. The program of somebody
  who never pairs a device connects to none of these servers.

### Folder Sync

Choose a folder and a device: what is new or changed goes there by itself, a few seconds after you save it, and whatever
was missed goes when the device is back online. It works one way and only adds or replaces; deleting a file on
this side deletes nothing on the other. Both computers need version 2 with encryption on.

### Application

| | |
|---|---|
| History | Everything sent and received, by day, with a search that also looks inside texts. |
| Tray | Closing the window keeps the app in the tray, ready to receive. |
| Notifications | What arrived while the window is closed, and every question. |
| Single instance | Starting a second copy brings the first window forward. |
| Settings | General, Transfer, Security, Updates and About; every change is saved at once, and one button brings the defaults back. |

<div align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/transfertcp-dark-gecmis.webp">
  <source media="(prefers-color-scheme: light)" srcset="docs/images/transfertcp-light-gecmis.webp">
  <img src="docs/images/transfertcp-dark-gecmis.webp" alt="The history, grouped by day" width="860">
</picture>
</div>

## Installation

**Official binary.** Download `TransferTCP.exe` from [macik.com.tr](https://macik.com.tr) on both computers. It is a single
file and needs no installer. If Windows Firewall asks on the first start, allow access on **private networks**. Put it in a
folder you can write to (for example the Desktop) so that updates can replace it. It needs the Microsoft Edge WebView2
Runtime, which Windows 11 and current Windows 10 already have.

Each [GitHub release](https://github.com/Aseloth99/transfertcp/releases/latest) also carries an exe built from this
repository's source at that version's tag. It takes its updates from the same channel as the official build.

**Unattended install:** the same exe saved as `TransferTCP-Katılımsız.exe` (any file name containing "Katılımsız" or
"Katilimsiz" works) installs TransferTCP for the current user when opened, without questions or administrator rights: it
goes to `%LOCALAPPDATA%\Programs\TransferTCP`, gets Start menu and desktop shortcuts and an entry in Settings > Apps, where
it can be removed (or `TransferTCP.exe --kaldir`, with `--sessiz` for a silent removal). Under any other name the exe runs
as a portable app.

Where things are stored:

| What | Where |
|---|---|
| Settings | `%APPDATA%\TransferTCP\config.json` (the same file as version 1) |
| Identity of this computer | `%LOCALAPPDATA%\TransferTCP\certs\` |
| Known devices | `%LOCALAPPDATA%\TransferTCP\trusted_devices.json` |
| Paired devices on other networks | `%LOCALAPPDATA%\TransferTCP\remote_devices.json` (their keys are protected with your Windows account) |
| Key of the way over the server | `%LOCALAPPDATA%\TransferTCP\remote_relay.json` (protected with your Windows account; only if you entered one) |
| History, folder syncs, waiting transfers | `%LOCALAPPDATA%\TransferTCP\transfertcp.db` |
| Log | `%LOCALAPPDATA%\TransferTCP\logs\` (never file contents or texts) |
| Previous version after an update | `%LOCALAPPDATA%\TransferTCP\update\` until the new one has run for a minute |

### Keyboard shortcuts of the window

| Keys | Action |
|---|---|
| `Ctrl+O`, `Ctrl+Shift+O` | Send files, send folders |
| `Ctrl+T` | Send a text |
| `Ctrl+V` | Send what was copied |
| `Ctrl+A` | Choose all online devices |
| `Ctrl+F` | Search the history |
| `Ctrl+,` | Settings |
| `Ctrl+Q` | Quit (closing the window only hides it) |

## Network and security

| | |
|---|---|
| Ports | TCP 38520 for transfers (Settings → Transfer), UDP 38521 to find devices (38522 or 38523 when it is taken), and a TCP port for the phone's page while sharing is on. For devices paired over the internet only outgoing traffic: HTTPS to ntfy.sh (the meeting point), STUN to learn the public address, and UDP straight to the other computer. |
| Encryption | TLS 1.3 with [rustls](https://github.com/rustls/rustls) and aws-lc-rs. Between two computers with version 2 the key exchange is X25519MLKEM768, which also protects against a later decryption with a quantum computer. |
| Identity | Every installation makes its own certificate on the first run. Both sides show theirs, and it is remembered with the first accepted or confirmed transfer; from then on nobody else can pass for that device. A changed certificate is asked about, with a code you can compare with **Identity Code of This Computer** on the other side. |
| Devices on another network | A code of 80 bits introduces the two computers, then a shared secret of 32 bytes stays. Between the programs stands a QUIC tunnel (TLS 1.3) whose two ends prove to each other that they know the secret; inside it goes the usual encrypted transfer with its certificates checked. |
| Limits | Requests from one address are limited, a declined device cannot ask again right away, and names, sizes and paths that come from outside are checked before use. |

There is no certificate authority on a home network: the first contact rests on your yes. **Encrypt Transfers** can be
turned off for old devices; then anyone on the network can read what is sent, and folder sync is not available. When it is on here and off on the other computer, you are
asked before anything is sent or taken unencrypted; a yes can be kept for a device at its current address.

## Updates and announcements

TransferTCP asks `https://macik.com.tr/api/updates/check` once a day whether a newer version exists (turn it off in
Settings → Updates, or press **Check for Updates** there). The request carries the app's name and its version, nothing else.

- The download address must use `https` and belong to `macik.com.tr`; the file must be a Windows program for this CPU and
  match the SHA-256 checksum the server sends.
- The running exe is replaced in place and the app restarts. If the new version fails to start twice, the previous one comes
  back and that version is not offered again.
- With **Install Updates Automatically** on (the default), an update goes in by itself when nothing is being transferred and
  the window is closed. An update never interrupts a transfer unless you say so.

The server can also send an announcement: one line at the top of the window, plain text, gone for good once dismissed.

## Command line (for scripts and AI)

`TransferTCP.exe --cli <command> [options]` sends files, folders and text to devices this PC already trusts, and lists devices, without opening a window: no tray icon, no notifications, no update check. It also works while the window is open.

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

## Building from source

Requirements: Windows 10 or 11, [Rust](https://rustup.rs) (the toolchain is pinned in `rust-toolchain.toml`; rustup
installs it by itself; like every Rust program on Windows it needs the C++ build tools of Visual Studio),
[Node.js](https://nodejs.org) 22 or newer, and [CMake](https://cmake.org) (for the encryption library).

```powershell
git clone https://github.com/Aseloth99/transfertcp.git
cd transfertcp
npm ci
npm run build
cargo build --release -p transfertcp --features custom-protocol
```

The program is `target\release\transfertcp.exe`. For development, `npm run tauri dev` starts the interface with live reload;
`npm run dev` alone serves the interface in a browser with sample data. A development build keeps its settings and data in a
folder of its own and never updates itself.

Tests:

```powershell
cargo test --workspace
cargo clippy --workspace --all-targets
npm run check
npm test
```

`cargo test` stays on this computer (127.0.0.1) and in temporary folders; it never touches your settings, your clipboard or the
registry.

## Architecture

```
transfertcp/
├── crates/
│   ├── tt-core/       pure logic, no network: protocol messages, settings, trust records, admission of incoming sends,
│   │                  file names, transfer states
│   ├── tt-win/        Windows layer: network interfaces, files and free space, the identity of the device
│   ├── tt-net/        the engine: device discovery, TLS, sending and receiving with resume, folder sync, the phone's page
│   │                  (web/), the SQLite store
│   └── link-kit/      the way to a computer on another network: meeting point, hole punching, QUIC tunnel
├── src-tauri/         the app: windows, tray, notifications, updater, Explorer menu, unattended install, start at login,
│                      --cli
├── src/               Svelte 5 interface: main window, dialogs, settings, tray menu; app.css (Neumorphic) and glass.css
│                      (Glass)
├── tests/             tests of the interface logic (node --test)
└── docs/              README images
```

Transfers use one thread per connection and non-blocking sockets; only the tunnel to other networks runs on tokio, and only once a device is paired. Reading, encrypting and writing overlap, so a
fast network and not the program is the limit.

## License

[MIT](LICENSE) © 2026 Mustafa Açık
