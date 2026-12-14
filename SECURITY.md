# Security

PxP is made for sending files between your own devices on a network you trust (home Wi-Fi, your own hotspot).
It is **not** built for public Wi-Fi or hostile networks.

## How it protects you
- **Encryption (PC <-> Android app):** the app connects over TLS 1.2+. The PC makes its own certificate once; the QR code carries its SHA-256 fingerprint and the phone only trusts that exact certificate. A stranger on the Wi-Fi can neither read the traffic nor pose as your PC. The key never travels in clear text. The certificate private key (`cert.key`) stays in the PxP folder on your PC: never share it.
- **Key:** every link and QR code carries a random secret key. Requests without it get 403. Only `/ping` answers without it.
- **Local network only:** the Android app only accepts pairing links that point at a local address (10.x, 172.16-31.x, 192.168.x, 169.254.x, 100.64-127.x). The Windows firewall rule only allows the local subnet.
- **Safe file names:** names and folders from the other device cannot leave the Received folder (no `..`, no drive letters, no Windows device names like CON or NUL).
- **Windows marks received files** as coming from outside (SmartScreen warns before an .exe from a phone runs). PxP never opens or runs received files by itself.
- **Limits:** request sizes, upload space (the PC keeps 256 MB free), idle timeouts, and one answer per second for address searches.
- **Integrity:** with the Android app each file is checked with SHA-256 after it arrives.
- **Sign out:** Settings -> Known phones -> *Sign out all phones* makes a new key, so every phone must scan again.
  Android: Settings -> *Forget all devices*. The Android app does not back its pairing keys up to the cloud.

## The Android app
The Android app is released only as a signed apk on the GitHub Releases page, and its source code is not published. Always download it from there and check that its SHA-256 matches the one in the release notes (`Get-FileHash .\PxP.apk -Algorithm SHA256` in PowerShell). The Windows app source is public, so you can read how it talks to the phone.

## Known limits of the network
- **Some Wi-Fi networks block devices from reaching each other** (client isolation). PxP cannot work around that on the same network: use Offline mode or a hotspot instead (see the README, *Known issue*).

## What it does NOT do
- **The phone browser page is not encrypted** (plain HTTP). Phone-to-phone transfers are not encrypted yet either. Someone on the same network could read what you send that way. Turn on Settings -> *Encrypted only* to switch the browser page off.
- **The first scan matters.** The QR code is what proves it is your PC. Scan it in person, never from a photo someone sent you.
- **The key is the only password.** Anyone who gets the link or QR code can send you files and text, and download what you share, until you sign out. Do not post screenshots of the QR code or the link.
- **Text goes to the clipboard.** A paired device can put text on your clipboard. Check before pasting commands.
- **Received files are untrusted.** Do not open files from devices you do not know.

## Report a problem
Please open a private security advisory on GitHub (Security tab -> Report a vulnerability) instead of a public issue.
