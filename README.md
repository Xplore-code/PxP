<div align="center">

# PxP

**Send files, folders and text between your phone and PC over Wi-Fi.**
No cloud. No account. No cable. Scan one QR code and go.

![PC](https://img.shields.io/badge/PC-Windows-0078D4?logo=windows&logoColor=white)
![Phone](https://img.shields.io/badge/Phone-Android_10%2B-3DDC84?logo=android&logoColor=white)
![Encryption](https://img.shields.io/badge/Encrypted-TLS_1.2%2B-success)
![Cloud](https://img.shields.io/badge/Cloud-none-lightgrey)
![License](https://img.shields.io/badge/Windows_app-MIT-blue)

<img src="docs/screenshot-pc.png" alt="PxP on Windows, with a file being dragged onto the QR code" width="440">&nbsp;&nbsp;<img src="docs/screenshot-phone-home.png" alt="PxP on Android" width="170">

</div>

---

## Why PxP?

| | PxP | Cloud drive / chat app |
|---|:---:|:---:|
| Works without internet (Offline mode) | ✅ | ❌ |
| Files stay on your own network | ✅ | ❌ |
| No account or sign-up | ✅ | ❌ |
| Full Wi-Fi speed, no upload limit | ✅ | ❌ |
| Resume a broken transfer | ✅ | ⚠️ |
| Reconnects by itself | ✅ | ✅ |

## Features

- 📷 **Pair with one scan.** Open PxP on the PC, scan the QR code with the phone. Done.
- 🔁 **Auto-reconnect.** Saved devices reconnect when Wi-Fi turns on and after a restart. Turn it off per device, forget one device, or **Forget all devices**.
- 🖱️ **Drag and drop** files and folders onto the PC window. The QR code lights up while you drag and confirms when the files are added. You can also use *Send to* from Explorer.
- 📋 **Send clipboard text and links** both ways. Text lands on the other device's clipboard (nothing is saved, no history).
- 📁 **Received files are sorted** into Images, Videos, Documents, Apps and more.
- ⏯️ **Resume and verify.** Interrupted transfers continue where they stopped, and each file is checked with SHA-256.
- 🪟 **Mini mode.** Shrink the window to just the QR code and four buttons. Drag it anywhere, even by its buttons. Hover any button to see what it does.
- 📶 **Offline mode.** The PC makes its own Wi-Fi (Wi-Fi Direct), so no router or internet is needed.
- 🔒 **Encrypted** between the PC and the Android app, with the PC's certificate pinned from the QR code.
- 📱 **Phone to phone**, and a **browser page** for devices that don't have the app.

<div align="center">
<img src="docs/screenshot-pc-mini.png" alt="PxP mini mode" width="150">&nbsp;&nbsp;<img src="docs/screenshot-phone-settings.png" alt="PxP Android settings" width="170">
</div>

## Get started

### 1. Install

| Device | Download |
|---|---|
| 🖥️ Windows | `PxP-portable.zip` from [**Releases**](../../releases/latest). Unzip and run `PxP.exe`. |
| 📱 Android | `PxP.apk` from [**Releases**](../../releases/latest). Allow *Install unknown apps* when asked. |

Needs **Android 10 or newer** (Android 9 and older can't install it).

> **Windows SmartScreen / Play Protect warning?** The Windows app is not signed with a paid certificate, so Windows may say "unknown publisher". The Android app is installed from outside the Play Store, so Android asks you to allow it. In both cases, check that the SHA-256 in the release notes matches your download (see [Verify your download](#verify-your-download)).

### 2. Connect

1. Open **PxP** on the PC. A QR code appears.
2. Open **PxP** on the phone, tap **Scan QR to pair**, and scan it. Both devices must be on the same Wi-Fi.
3. Send something. Next time they find each other on their own.

No router, or on a trip? Press **Offline mode** on the PC, then scan the new QR code.

### 3. Send

| From | To | How |
|---|---|---|
| PC | Phone | Drag files onto the window, **Send files**, **Send folder**, or **Send clipboard** |
| Phone | PC | **Send** in the app, or *Share → PxP* from any app |
| Phone | Phone | **My QR** on one phone, scan it from the other |

## Known issue: some Wi-Fi networks block PxP

Some routers stop devices on the same Wi-Fi from talking to each other (often called *client isolation* or *AP isolation*). This is common on some ISP routers (for example some PLDT ones), and on guest, hotel, school and public Wi-Fi. When it happens, the phone scans the QR code but cannot connect, or the transfer never starts.

**Workarounds (any one of these works):**

| # | Workaround | How |
|---|---|---|
| 1 | **PxP Offline mode** | Press **Offline mode** on the PC, scan the new QR to join the PC's own Wi-Fi, then scan the QR in the main window. No router needed. |
| 2 | **Laptop or PC hotspot** | Turn on *Mobile hotspot* in Windows (it can share your existing Wi-Fi), join it with the phone, then press **New QR** and scan. |
| 3 | **Phone hotspot** | Turn on the phone's hotspot (using the existing Wi-Fi), join it with the PC, then scan the QR. |
| 4 | **Mobile data hotspot** | Turn on the phone's hotspot with mobile data, join it with the PC or laptop, then scan the QR. Uses no router, but PxP itself uses no data: files go straight between your devices. |

If your router has an *AP isolation* or *client isolation* setting, turning it off also fixes this. If it still fails, run **Fix phone connection** from the tray icon once (it opens the Windows firewall for your local network only).

## How it works

```mermaid
sequenceDiagram
    participant PC as 🖥️ PxP on PC
    participant Phone as 📱 PxP on phone
    PC->>Phone: QR code (address + secret key + certificate fingerprint)
    Phone->>PC: Scan once: pair and pin the certificate
    Note over PC,Phone: Encrypted connection (TLS) on your Wi-Fi
    Phone->>PC: Files, folders, text
    PC->>Phone: Files, folders, text
    Note over PC,Phone: Next time: reconnects automatically
```

Everything stays on your local network. PxP never sends your files to the internet, and the Android app refuses pairing links that point outside a local network.

## Privacy and security

- **Encrypted** PC ↔ Android over TLS 1.2+. The phone trusts only the exact certificate from the QR code, so a stranger on the Wi-Fi cannot read your files or pose as your PC.
- **No cloud, no accounts, no tracking.** Nothing leaves your network.
- **Not encrypted yet:** the phone browser page and phone-to-phone transfers. Turn on *Settings → Encrypted only* to switch the browser page off.
- Made for **networks you trust** (home, your own hotspot). Read [SECURITY.md](SECURITY.md) for the full picture, including how to sign everyone out and how to report a problem.
- **Never share a screenshot of the QR code.** Anyone who has it can send you files until you press **New QR** or sign out all phones.

## Verify your download

Each release lists a SHA-256 for every file. Compare it with your download.

Windows (PowerShell):

```powershell
Get-FileHash .\PxP.apk -Algorithm SHA256
Get-FileHash .\PxP-portable.zip -Algorithm SHA256
```

The two values must match exactly. If they don't, delete the file and download it again from this page.

## Build the Windows app yourself

<details>
<summary><b>Windows (Python)</b></summary>

Needs Python 3.10+ on Windows.

```bat
cd windows
build.bat
```

The app is created in `windows\PxP-portable\PxP.exe`. To run without building:

```bat
pip install pystray pillow qrcode cryptography tkinterdnd2
python pxp_app.py
```

</details>

The Android app is released as a signed apk only. Its source code is not published.

## Project layout

```
PxP/
├── windows/            PC app (Python, Tkinter)
│   ├── pxp.py          server, transfers, encryption
│   ├── pxp_app.py      window, drag and drop, settings
│   ├── ui.py           look, buttons and hover tips, help, known phones
│   ├── offline.py      Offline mode (Wi-Fi Direct)
│   └── build.bat       builds PxP.exe
├── docs/               screenshots
├── SECURITY.md
└── README.md
```

## Ports PxP uses

| Port | Protocol | Use |
|---|---|---|
| 8765 | TCP | Plain connection (browser page, phone to phone) |
| 8767 | TCP | Encrypted connection (PC ↔ Android app) |
| 8766 | UDP | Finding the PC again if its address changes |

The **Fix phone connection** button opens these in the Windows firewall for your local network only.

## Contributing

Ideas and bug reports are welcome: please open an **issue**. Pull requests are welcome for the Windows app. The Android app is not open source, so report its problems as issues too. For security problems, use a private advisory (see [SECURITY.md](SECURITY.md)).

## License

The Windows app and this documentation are under the [MIT license](LICENSE): free to use, change and share. The Android app (`PxP.apk`) is free to download and use, but its source code is not published.

---

<div align="center">

Made by **K R A M**. If PxP helped you, give it a ⭐

</div>
