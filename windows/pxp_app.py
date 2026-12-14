"""PxP tray app for Windows. Keep next to pxp.py."""
import sys
if __name__ == "__main__" and sys.argv[1:2] == ["--offline-host"]:  # the Wi-Fi helper: start at once, load no window libraries
    import offline
    offline.host(sys.argv[2], sys.argv[3], int(sys.argv[4]))
    raise SystemExit

import json, math, os, queue, subprocess, sys, threading, time, tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from urllib.parse import parse_qs, urlparse
from urllib.request import Request, urlopen
import pystray, qrcode
from PIL import Image, ImageDraw, ImageFont, ImageTk
from tkinterdnd2 import DND_FILES, TkinterDnD
import pxp
import offline
import secrets
import ui

BLUE, YELLOW, NAVY = "#2433d6", "#ffd62e", "#111a6b"
events = queue.Queue()


transfers = {}  # id -> [verb, name, bytes done, bytes total]
finished = {}  # file path -> when it last downloaded completely
last = threading.local()
_share = pxp.share


def tracked_share(path, origin="pc", folder=""):
    last.path = Path(path)
    _share(path, origin, folder)


pxp.share = tracked_share
class Counter:
    def __init__(self, stream, row):
        self.stream, self.row = stream, row

    def read(self, n):
        data = self.stream.read(n)
        self.row[2] += len(data)
        return data

    def write(self, data):
        n = self.stream.write(data)
        self.row[2] += len(data)
        return n

    def __getattr__(self, name):
        return getattr(self.stream, name)


class Handler(pxp.Handler):
    def got_text(self, body):
        events.put({"text": body})

    def do_PUT(self):
        path, q, ok = self.route()
        if not ok or self.local() or path != "/upload":
            return super().do_PUT()
        row = ["Receiving", q.get("name", "file"), 0, int(self.headers.get("Content-Length", 0))]
        if q.get("off", "").isdigit():  # resumed upload: count what is already here
            row[2] = int(q["off"])
            row[3] += row[2]
        transfers[id(row)], last.path = row, None
        self.rfile = Counter(self.rfile, row)
        try:
            super().do_PUT()
        finally:
            transfers.pop(id(row))
            events.put(("Received", last.path) if last.path else ("Failed", row[1]))

    def do_GET(self):
        path, q, ok = self.route()
        files = pxp.picked(q.get("id", "")) if ok and path in ("/get", "/zip") else []
        if not files or self.local():
            return super().do_GET()
        name = files[0].name if path == "/get" else f"{len(files)} files (ZIP)"
        row = ["Sending", name, 0, sum(f.stat().st_size for f in files)]
        if path == "/get" and q.get("off", "").isdigit():
            row[2] = int(q["off"])
        transfers[id(row)] = row
        self.wfile = Counter(self.wfile, row)
        done = False
        try:
            super().do_GET()
            done = True
        except OSError:
            pass  # phone browsers often cut the first connection and then re-request the file
        finally:
            transfers.pop(id(row))
            stopped = time.time()
            for f in files:
                if done:
                    finished[str(f)] = stopped
                    events.put(("Sent", f))
                else:  # only report a failure if no complete download follows within 6 seconds
                    threading.Timer(6, lambda f=f: finished.get(str(f), 0) < stopped
                                    and events.put(("Failed", f.name))).start()

    def do_POST(self):
        path, _, ok = self.route()
        if path == "/show" and ok and self.local():
            events.put("show")
            return self.reply(b"ok")
        super().do_POST()


def call(path, data):
    url = f"http://127.0.0.1:{pxp.PORT}{path}?k={pxp.KEY}"
    urlopen(Request(url, data=json.dumps(data).encode(), method="POST"), timeout=60)  # a big folder takes a while


def add_send_to():
    q = lambda s: "'" + str(s).replace("'", "''") + "'"
    exe, args = Path(sys.executable), ""
    if not getattr(sys, "frozen", False):
        exe, args = exe.with_name("pythonw.exe"), f'"{Path(__file__).resolve()}"'
    ps = ("$w = New-Object -ComObject WScript.Shell\n"
          "$s = $w.CreateShortcut((Join-Path $w.SpecialFolders.Item('SendTo') 'PxP - send to my phone.lnk'))\n"
          f"$s.TargetPath = {q(exe)}\n$s.Arguments = {q(args)}\n$s.Save()")
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True,
                   creationflags=subprocess.CREATE_NO_WINDOW)


def allow_firewall():
    """Allow phones on the same Wi-Fi, and on the offline network, to reach PxP (asks for admin once)."""
    rule = (f"netsh advfirewall firewall delete rule name=PxP & netsh advfirewall firewall add rule name=PxP "
            f"dir=in action=allow protocol=TCP localport={pxp.PORT},{pxp.TLS_PORT} remoteip=LocalSubnet,192.168.137.0/24 profile=any & netsh advfirewall firewall add rule name=PxP "
            f"dir=in action=allow protocol=UDP localport={pxp.FIND_PORT} remoteip=LocalSubnet,192.168.137.0/24 profile=any")
    ps = f"Start-Process cmd -Verb RunAs -WindowStyle Hidden -Wait -ArgumentList '/c {rule}'"
    try:
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True, timeout=120,
                       creationflags=subprocess.CREATE_NO_WINDOW)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def received():
    """Every received file as (time, path). scandir is far cheaper than rglob + stat on big folders."""
    found, folders = [], [pxp.INBOX]
    while folders:
        try:
            with os.scandir(folders.pop()) as entries:
                for e in entries:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            folders.append(e.path)
                        elif not e.name.endswith(".part"):
                            found.append((e.stat().st_mtime, Path(e.path)))
                    except OSError:
                        pass  # deleted while we were looking
        except OSError:
            pass
    return found


def list_rows(items, cleared):
    """Turn (time, verb, path, top folder) into the newest 200 rows of (time, verb, path, files in folder)."""
    rows, folders = [], {}
    for when, verb, p, top in items:  # a folder is one row with its name, not one row per file
        if when <= cleared:
            continue
        if top is None:
            rows.append((when, verb, p, 0))
        else:
            g = folders.setdefault((verb, str(top)), [when, verb, top, set()])
            g[0] = max(g[0], when)
            g[3].add(str(p))
    rows += [(w, v, r, len(names)) for w, v, r, names in folders.values()]
    return sorted(rows, key=lambda r: r[0], reverse=True)[:200]


def keep_awake(on):
    """Stop Windows from sleeping in the middle of a transfer."""
    try:
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000001 if on else 0x80000000)
    except (AttributeError, OSError):
        pass


def folder_root(p):
    """For a file received inside a folder: that top folder. Otherwise None."""
    try:
        parts = Path(p).relative_to(pxp.INBOX / "Folders").parts
    except ValueError:
        return None
    return pxp.INBOX / "Folders" / parts[0] if len(parts) > 1 else None


def reveal(f):
    if f and f.exists():
        subprocess.Popen(f'explorer /select,"{f}"')
    else:
        os.startfile(pxp.INBOX)


def toast(root, title, name, path):
    key = "#010203"
    w = tk.Toplevel(root, bg=key)
    w.overrideredirect(True)
    w.attributes("-topmost", True)
    try:
        w.attributes("-transparentcolor", key)
        w.attributes("-alpha", 0.95)
    except tk.TclError:
        pass
    c = tk.Canvas(w, width=250, height=50, bg=key, highlightthickness=0, cursor="hand2")
    c.pack()
    ui.rounded(c, 1, 1, 249, 49, 18, fill=ui.color("glass"))
    c.create_oval(14, 20, 24, 30, fill=ui.color("accent"), outline="")
    c.create_text(34, 16, text=title, anchor="w", fill=ui.color("text"), font=("Segoe UI", 9, "bold"))
    c.create_text(34, 34, text=name[:32], anchor="w", fill=ui.color("soft"), font=("Segoe UI", 8))
    w.geometry(f"250x50+{w.winfo_screenwidth() - 262}+{w.winfo_screenheight() - 112}")

    def click(e):
        if path:
            reveal(path)
        w.destroy()

    c.bind("<Button-1>", click)
    w.after(4000, w.destroy)
    return w


def main():
    if sys.argv[1:2] == ["--offline-host"]:  # the Wi-Fi helper started by offline mode, no window
        return offline.host(sys.argv[2], sys.argv[3], int(sys.argv[4]))
    files = [str(Path(a).resolve()) for a in sys.argv[1:] if a != "--hidden"]
    try:
        server = pxp.Server(("0.0.0.0", pxp.PORT), Handler)
    except OSError:  # already running
        try:
            call("/add" if files else "/show", files)
        except OSError:
            tk.Tk().withdraw()
            messagebox.showerror("PxP", f"Port {pxp.PORT} is used by another program or an older PxP "
                                 "that has a different key (this is why a phone can show an error after "
                                 "scanning). End PxP.exe, pythonw.exe and python.exe in Task Manager, "
                                 "then open PxP again.")
        return
    if ui.cfg["newkey"]:  # only after the port is ours, so a second copy cannot change it
        pxp.new_key()
    def tidy():  # leftovers from earlier versions; not needed to show the window
        for p in list(pxp.INBOX.iterdir()):
            try:
                if p.suffix == ".part":
                    p.unlink()
                elif p.is_file():
                    (pxp.INBOX / pxp.kind(p.name)).mkdir(exist_ok=True)
                    p.rename(pxp.INBOX / pxp.kind(p.name) / p.name)
            except OSError:
                pass  # in use or same name already there
        for old in pxp.HOME.glob("offline-stop-*"):  # left by a helper that was closed hard
            old.unlink(missing_ok=True)

    threading.Thread(target=tidy, daemon=True).start()

    def share_all(paths):
        for f in paths:
            try:
                pxp.share(f)
            except OSError:
                ui.note_error()

    threading.Thread(target=share_all, args=(files,), daemon=True).start()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    pxp.answer_searches()
    pxp.SECURE_ONLY[0] = ui.cfg["secure"]
    # the encrypted door for the Android app: loading the crypto library is slow, so the window does not wait for it
    tls_ready = threading.Thread(target=pxp.start_tls, args=(Handler,), daemon=True)
    tls_ready.start()

    root = TkinterDnD.Tk()
    root.report_callback_exception = lambda kind, error, trace: ui.note_error(error)  # no console: log it
    root.title("PxP")
    root.configure(padx=10, pady=8)
    root.resizable(False, False)
    root.attributes("-alpha", 0.94)
    root.protocol("WM_DELETE_WINDOW", root.withdraw)
    style = ttk.Style(root)
    style.theme_use("clam")
    frames, labels, pills = [root], [], []
    adder, shell = ui.Worker(), ui.Worker()  # folder scanning and PowerShell run in the background

    def every(ms, job):
        """Repeat job forever. One error must never stop the list or the notifications for good."""
        def tick():
            try:
                if job() is False:
                    return
            except Exception:
                ui.note_error()
            root.after(ms, tick)
        tick()

    def fix_firewall():
        def done(ok, error):
            if ok:
                messagebox.showinfo("PxP", "Done. Phones on your Wi-Fi can now reach PxP. Scan the QR code again.")
            else:
                messagebox.showerror("PxP", "Could not change the firewall (admin permission was refused).\n"
                                     "Without it a phone may not be able to send files to the PC.")
        shell.run(root, allow_firewall, done)

    def send_to():
        def done(_, error):
            if error:
                messagebox.showerror("PxP", f"Could not add to the Send to menu.\n{error}")
            else:
                messagebox.showinfo("PxP", "Added to the right-click Send to menu.")
        shell.run(root, add_send_to, done)

    def frame(parent):
        frames.append(tk.Frame(parent))
        return frames[-1]

    def label(parent, role="text", **kw):
        labels.append((tk.Label(parent, **kw), role))
        return labels[-1][0]

    def pill(parent, text, command, **kw):
        pills.append(ui.Pill(parent, text, command, **kw))
        return pills[-1]

    def paint():
        for f in frames:
            f.configure(bg=ui.color("bg"))
        for w, role in labels:
            w.configure(bg=ui.color("bg"), fg=ui.color(role))
        for p in pills:
            p.paint()
        look = dict(background=ui.color("glass"), foreground=ui.color("text"), borderwidth=0)
        style.configure("Treeview", fieldbackground=ui.color("glass"), rowheight=22, font=("Segoe UI", 9), **look)
        style.configure("Treeview.Heading", relief="flat", font=("Segoe UI", 8), **look)
        style.layout("Treeview", [("Treeview.treearea", {"sticky": "nswe"})])
        style.map("Treeview", background=[("selected", ui.color("accent"))], foreground=[("selected", ui.color("on"))])
        ui.titlebar(root)
        ui.repaint()  # help and offline windows follow the theme as well

    left, right = frame(root), frame(root)
    left.pack(side="left", fill="y")
    head = frame(left)
    head.pack(fill="x")
    brand = label(head, "text", text="PxP", font=("Segoe UI", 11, "bold"))
    brand.pack(side="left", padx=(4, 0))

    def flip(name, a, b):
        ui.cfg[name] = b if ui.cfg[name] == a else a
        ui.save()

    def theme():
        flip("theme", "dark", "light")
        paint()

    def layout():
        mini = ui.cfg["mini"]
        for w in (addr, drop, tiles, right):
            w.pack_forget()
        for w in (pick_folder, clip, newqr, folder, off):
            w.grid_forget()
        brand.pack_forget()
        if mini:  # one row of icon-only tiles, together exactly as wide as the QR code
            for col, w in enumerate((newqr, clip, folder, off)):
                w.fit(38, 38)
                w.grid(row=0, column=col, padx=1, pady=2)
            tiles.pack(pady=(2, 0))
        else:
            brand.pack(side="left", padx=(4, 0))
            addr.pack(fill="x", pady=(0, 6))
            drop.fit(176, 38)
            drop.pack(pady=(0, 4))
            for n, w in enumerate((pick_folder, clip, newqr, off)):
                w.fit(84, 50)
                w.grid(row=n // 2, column=n % 2, padx=2, pady=2)
            tiles.pack()
            right.pack(side="left", fill="both", padx=(12, 0))
        size.config(text="\u2922" if ui.cfg["mini"] else "\u2013")
        for w in pills:
            w.paint()

    def dock():  # pinned: stay above other apps, without moving
        root.attributes("-topmost", ui.cfg["pin"])
        root.geometry("")

    def mini():
        flip("mini", True, False)
        layout()
        dock()

    def pin():
        flip("pin", True, False)
        pinned.paint()
        dock()

    last_menu = [None]

    def settings():
        if last_menu[0]:
            last_menu[0].destroy()  # do not pile up a new menu on every click
        menu = last_menu[0] = tk.Menu(root, tearoff=False)
        for text, name in (("Sounds", "sound"), ("New QR key at every start", "newkey")):
            v = tk.BooleanVar(value=ui.cfg[name])
            menu.add_checkbutton(label=text, variable=v, command=lambda n=name: flip(n, True, False))
            setattr(menu, name, v)
        secure = tk.BooleanVar(value=ui.cfg["secure"])

        def toggle_secure():
            ui.cfg["secure"] = secure.get()
            pxp.SECURE_ONLY[0] = secure.get()
            ui.save()
        menu.add_checkbutton(label="Encrypted only (phone browser off)", variable=secure, command=toggle_secure,
                             state="normal" if pxp.tls_server[0] else "disabled")
        menu.secure = secure
        menu.add_command(label="Known phones...", command=lambda: ui.show_phones(root))
        try:
            menu.auto = tk.BooleanVar(value=ui.autostart())
            menu.add_checkbutton(label="Start with Windows", variable=menu.auto,
                                 command=lambda: ui.autostart(menu.auto.get()))
        except (ImportError, OSError):
            pass
        menu.tk_popup(root.winfo_pointerx(), root.winfo_pointery())

    size = pill(head, "", mini, w=28, h=28, flat=True, fsize=13,
                tip=lambda: "Full size window" if ui.cfg["mini"] else "Small mode (just the QR code)")
    size.pack(side="right")
    pinned = pill(head, "\U0001F4CC", pin, w=28, h=28, accent=lambda: ui.cfg["pin"], flat=True, fsize=13,
                  tip=lambda: "Pinned: stays on top (click to unpin)" if ui.cfg["pin"] else "Pin: keep PxP on top of other windows")
    pinned.pack(side="right")
    for icon_, action, tip_ in (("\u2699", settings, "Settings"), ("\u25d0", theme, "Switch dark / light theme"),
                                ("?", lambda: ui.show_help(root), "Help")):
        pill(head, icon_, action, w=28, h=28, flat=True, fsize=13, tip=tip_).pack(side="right")
    qr = tk.Label(left, bg="white", bd=6)
    qr.pack(pady=(8, 4))
    addr = frame(left)  # the short address, and a button for the whole link
    link = label(addr, "soft", font=("Segoe UI", 8), justify="left")
    link.pack(side="left", padx=(4, 0))
    tiles = frame(left)

    def copy_link():
        root.clipboard_clear()
        root.clipboard_append(pxp.phone_url())
        copy.config(text="Copied")
        root.after(1500, lambda: copy.config(text="Copy link"))

    def choose():
        chosen = filedialog.askopenfilenames(parent=root)
        if chosen:
            adder.run(root, lambda: share_all(chosen))

    def send_clipboard():
        try:
            body = root.clipboard_get()
        except tk.TclError:  # empty, or holds a picture or files
            body = ""
        ok = 0 < len(body) <= 100_000
        if ok:
            pxp.set_text(body)
        clip.config(text="Sent" if ok else "No text copied" if not body else "Too long")
        root.after(1500, lambda: clip.config(text="Send clipboard"))

    def choose_folder():
        chosen = filedialog.askdirectory(parent=root)
        if not chosen:
            return
        before = len(pxp.shared)
        pick_folder.config(text="Adding\u2026")

        def done(_, error):
            n = len(pxp.shared) - before  # say what happened, so a folder never seems to vanish
            pick_folder.config(text="Can't read it" if error else
                               f"{n} file{'s' if n != 1 else ''} ready" if n else "Folder is empty")
            root.after(2000, lambda: pick_folder.config(text="Send folder"))

        adder.run(root, lambda: pxp.share(chosen), done)

    def new_qr():
        """A new key at once: the QR code changes now, and phones that scanned the old one must scan again."""
        pxp.new_key()
        if snapshot[0]:
            snapshot[0] = (pxp.phone_url(), snapshot[0][1], snapshot[0][2])
            refresh()
        newqr.config(text="New QR made")
        root.after(1500, lambda: newqr.config(text="New QR"))

    copy = pill(addr, "Copy link", copy_link, w=70, h=22, tip="Copy the full link, to open it in a phone browser")
    copy.pack(side="right")
    newqr = pill(tiles, "New QR", new_qr, tile=True, tip="New QR code. Phones that scanned the old one must scan again")
    pick_folder = pill(tiles, "Send folder", choose_folder, tile=True, tip="Choose a whole folder to send to the phone")
    clip = pill(tiles, "Send clipboard", send_clipboard, tile=True, tip="Send the text you copied to the phone's clipboard")
    drop = pill(left, "Send files", choose, h=38, accent=lambda: True, tip="Choose files to send to the phone (or drop them on the QR code)")
    folder = pill(tiles, "Open folder", lambda: reveal(None), tile=True, tip="Open the folder with files received from the phone")  # small mode only
    off = pill(tiles, "Offline mode", lambda: offline.toggle(root, off, allow_firewall), tile=True,
               accent=lambda: offline.running(),
               tip=lambda: "Stop offline mode (the PC's own Wi-Fi)" if offline.running()
               else "Offline mode: the PC makes its own Wi-Fi when there is no router")

    view = tk.StringVar(value="All")
    tabs = frame(right)
    tabs.pack(fill="x")
    for name, tip_ in (("All", "Everything sent and received"), ("Received", "Only files from the phone"),
                       ("Sent", "Only files sent to the phone")):
        pill(tabs, name, lambda n=name: (view.set(n), [p.paint() for p in pills]),
             w=70, h=24, accent=lambda n=name: view.get() == n, tip=tip_).pack(side="left", padx=(0, 4))
    foot = frame(right)  # packed before the list so the list takes all the free height
    foot.pack(side="bottom", fill="x")
    tree = ttk.Treeview(right, columns=("info",), height=8, selectmode="browse")
    tree.heading("#0", text="File", anchor="w")
    tree.heading("info", text="Status", anchor="w")
    tree.column("#0", width=185)
    tree.column("info", width=125)
    tree.pack(fill="both", expand=True, pady=(6, 6))
    paths = {}

    def selected():
        s = tree.selection()
        return paths.get(s[0]) if s else None

    tree.bind("<Double-Button-1>", lambda e: selected() and os.startfile(selected()))
    shared = label(foot, "soft", font=("Segoe UI", 8))
    shared.pack(side="left")
    pill(foot, "Open folder", lambda: reveal(selected()), w=90, h=24,
         tip="Show the selected file in Explorer (or open the received folder)").pack(side="right")

    log = pxp.HOME / "sent.json"
    try:
        sent = json.loads(log.read_text())
    except (OSError, ValueError):
        sent = []
    url, seen = [None], [None]
    mark = pxp.HOME / "cleared.txt"
    try:
        cleared = [float(mark.read_text())]
    except (OSError, ValueError):
        cleared = [0.0]

    def clear():
        if messagebox.askyesno("PxP", "Clear the whole list and stop sharing? No files are deleted.", parent=root):
            cleared[0] = time.time()
            sent.clear()
            with pxp.lock:
                pxp.shared.clear()
                pxp.newest.clear()
            try:
                mark.write_text(str(cleared[0]))
                log.write_text("[]")
            except OSError:
                ui.note_error()
            changed.set()

    pill(foot, "Clear list", clear, w=76, h=24, tip="Clear the list and stop sharing. No files are deleted").pack(side="right", padx=(0, 4))

    # --- drop feedback: the QR code turns blue while a file is over the window, green when it is added ---
    fx = {"mode": None, "t0": 0.0, "n": 0, "job": None, "leave": None}
    try:
        big = ImageFont.truetype("segoeuib.ttf", 15)
    except OSError:
        big = ImageFont.load_default()

    def show_qr(img):
        qr.image = ImageTk.PhotoImage(img)
        qr.config(image=qr.image)

    def fx_frame():
        img, size = base[0], base[0].size[0]
        t = time.monotonic() - fx["t0"]
        mid = size // 2
        if fx["mode"] == "over":
            tint, alpha, edge = ui.color("accent"), 0.80 + 0.06 * math.sin(t * 6), ui.color("accent")
        else:
            p = min(t / 1.3, 1.0)
            tint, edge = "#30d158", "#30d158"
            alpha = 0.92 if p < 0.55 else 0.92 * (1 - (p - 0.55) / 0.45)
        out = Image.blend(img, Image.new("RGB", img.size, tint), max(alpha, 0))
        d = ImageDraw.Draw(out)
        if fx["mode"] == "over":
            bob = 5 * math.sin(t * 7)  # the arrow bobs, the dashed frame marches
            d.line(((mid, 36 + bob), (mid, 80 + bob)), fill="white", width=9)
            d.line(((mid - 20, 62 + bob), (mid, 84 + bob), (mid + 20, 62 + bob)), fill="white", width=9, joint="curve")
            label_ = "Drop to send"
            step, shift = 16, int(t * 20) % 16
            for pos in range(-shift, size, step):
                a_, b_ = max(pos, 8), min(pos + 8, size - 8)
                if a_ < b_:
                    for line in (((a_, 8), (b_, 8)), ((a_, size - 9), (b_, size - 9)),
                                 ((8, a_), (8, b_)), ((size - 9, a_), (size - 9, b_))):
                        d.line(line, fill="white", width=3)
        else:
            if p < 0.75:
                s = min(1.0, t / 0.2) * (1 + 0.15 * math.sin(min(t / 0.2, 1) * math.pi))  # pops in with a little overshoot
                pts = [(mid + x * s, 62 + y * s) for x, y in ((-24, 2), (-8, 18), (26, -18))]
                d.line(pts, fill="white", width=10, joint="curve")
            label_ = f"{fx['n']} added" if fx["n"] != 1 else "1 added"
        if fx["mode"] == "over" or p < 0.75:
            d.text((mid, 116), label_, fill="white", font=big, anchor="mm")
        qr.config(bg=edge)
        show_qr(out)
        return t

    def fx_tick():
        fx["job"] = None
        if fx["mode"] is None or base[0] is None:
            return
        try:
            t = fx_frame()
        except Exception:
            ui.note_error()
            return fx_stop()
        if fx["mode"] == "done" and t > 1.3:
            return fx_stop()
        fx["job"] = root.after(40, fx_tick)

    def fx_start(mode, n=0):
        fx.update(mode=mode, t0=time.monotonic(), n=n)
        if not fx["job"]:
            fx_tick()

    def fx_stop():
        fx["mode"] = None
        qr.config(bg="white")
        if base[0] is not None:
            show_qr(base[0])

    def drop_enter(e):
        if fx["leave"]:
            root.after_cancel(fx["leave"])
            fx["leave"] = None
        if fx["mode"] != "over":
            fx_start("over")
        return e.action

    def drop_leave(e):  # moving between widgets inside the window also sends a leave: wait a moment before reacting
        if fx["leave"]:
            root.after_cancel(fx["leave"])
        fx["leave"] = root.after(120, lambda: fx["mode"] == "over" and fx_stop())
        return e.action

    def dropped(e):
        paths_ = root.tk.splitlist(e.data)  # files and whole folders both work
        if fx["leave"]:
            root.after_cancel(fx["leave"])
            fx["leave"] = None
        if paths_ and base[0] is not None:
            fx_start("done", len(paths_))
        elif fx["mode"] == "over":
            fx_stop()
        if paths_:
            n = len(paths_)
            toast(root, "Ready to send", f"{n} item{'s' if n != 1 else ''} added: {Path(paths_[0]).name}" if n == 1
                  else f"{n} items added", None)
        adder.run(root, lambda: share_all(paths_))
        return e.action

    def accept(w):  # drag and drop works anywhere in the window
        w.drop_target_register(DND_FILES)
        w.dnd_bind("<<DropEnter>>", drop_enter)
        w.dnd_bind("<<DropLeave>>", drop_leave)
        w.dnd_bind("<<Drop>>", dropped)
        for child in w.winfo_children():
            accept(child)

    accept(root)
    grab = [0, 0, 0, 0]

    def press(e):
        ui.moved[0] = False
        if e.widget.winfo_class() != "Treeview":  # buttons now drag too: a tap clicks, a drag moves
            grab[:] = [e.x_root, e.y_root, root.winfo_x(), root.winfo_y()]

    def drag(e):
        if e.widget.winfo_class() == "Treeview":
            return
        dx, dy = e.x_root - grab[0], e.y_root - grab[1]
        if not ui.moved[0] and abs(dx) < 4 and abs(dy) < 4:
            return  # still a tap
        ui.moved[0] = True
        x = min(max(grab[2] + dx, -root.winfo_width() + 60), root.winfo_screenwidth() - 60)  # never lose the window off-screen
        y = min(max(grab[3] + dy, 0), root.winfo_screenheight() - 40)
        root.geometry(f"+{x}+{y}")

    root.bind("<ButtonPress-1>", press, add="+")  # the QR, labels, buttons and empty areas all move the window
    root.bind("<B1-Motion>", drag, add="+")
    layout()
    paint()
    dock()
    if "--hidden" in sys.argv:
        root.withdraw()

    def day(when):
        d = time.strftime("%d %b %Y", time.localtime(when))
        if d == time.strftime("%d %b %Y"):
            return "Today"
        noon = time.mktime(time.localtime()[:3] + (12, 0, 0, 0, 0, -1))
        return "Yesterday" if d == time.strftime("%d %b %Y", time.localtime(noon - 86400)) else d

    base = [None]  # the plain QR picture; the drop animation paints over a copy of it
    snapshot = [None]  # (link, addresses, rows per tab), prepared in the background
    changed = threading.Event()

    def watch():
        """Reading thousands of files takes time, so it never happens on the window's thread."""
        tls_ready.join(5)  # the QR code carries the certificate fingerprint
        try:
            snapshot[0] = (pxp.phone_url(), pxp.lan_ips(), {"All": [], "Received": [], "Sent": []})  # QR first, lists after
        except Exception:
            ui.note_error()
        while True:
            changed.clear()
            start = time.monotonic()
            try:
                mark_ = cleared[0]
                got = [(t, "Received", p, folder_root(p)) for t, p in received()]
                out = [(t, "Sent", Path(p), Path(r[0]) if r and r[0] else None) for t, p, *r in list(sent)]
                got, out = list_rows(got, mark_), list_rows(out, mark_)
                both = sorted(got + out, key=lambda r: r[0], reverse=True)[:200]
                snapshot[0] = (pxp.phone_url(), pxp.lan_ips(), {"All": both, "Received": got, "Sent": out})
            except Exception:
                ui.note_error()
            # the slower the disk, the longer the rest, so this never competes with a transfer
            changed.wait(max(1.0, 9 * (time.monotonic() - start)))

    def refresh():
        if snapshot[0] is None:
            return
        now, ips, tabs_ = snapshot[0]
        if now != url[0]:
            url[0] = now
            base[0] = qrcode.make(now).convert("RGB").resize((148, 148), Image.NEAREST)
            if fx["mode"] is None:  # not in the middle of a drop animation
                show_qr(base[0])
            link.config(text=now.split("/")[2] + (f"  (+{len(ips) - 1})" if len(ips) > 1 else ""))
        count_ = f"{len(pxp.shared)} file(s) shared"
        if shared.cget("text") != count_:
            shared.config(text=count_)
        rows = tabs_[view.get()]
        state = (rows, time.strftime("%d"))
        if state != seen[0]:
            seen[0] = state
            keep, top_ = selected(), tree.yview()[0]  # a new file must not lose your place in the list
            tree.delete(*[i for i in tree.get_children() if not i.startswith("t")])
            paths.clear()
            for n, (when, verb, p, count) in enumerate(rows):
                paths[f"f{n}"] = p
                head = "d:" + day(when)
                if not tree.exists(head):
                    tree.insert("", "end", head, text=day(when), open=True)
                tree.insert(head, "end", f"f{n}", text=p.name + (f"  ({count} file{'s' if count != 1 else ''})" if count else ""),
                            values=(f"{verb} {time.strftime('%I:%M:%S %p', time.localtime(when))}",))
                if p == keep:
                    tree.selection_set(f"f{n}")
                    keep = None
            tree.yview_moveto(top_)

    awake = [False]

    def progress():
        active = {f"t{k}": r for k, r in list(transfers.items())}
        if bool(active) != awake[0]:
            awake[0] = bool(active)
            keep_awake(awake[0])
        for i in tree.get_children():
            if i.startswith("t") and i not in active:
                tree.delete(i)
        for i, (verb, name, done, total) in active.items():
            percent = min(100, done * 100 // (total or 1))
            info = "\u2588" * (percent // 10) + "\u2591" * (10 - percent // 10) + f" {percent}%"
            if not tree.exists(i):
                tree.insert("", 0, i, text=f"{verb}: {name}", values=(info,))
            elif tree.set(i, "info") != info:
                tree.item(i, values=(info,))

    news = {}  # "Sent" / "Received" / "Failed" -> [how many, last name, last path]
    popup = [None, 0.0]  # the notification on screen, and when it was made

    def notify():
        """Many files finishing together give one notification, not hundreds."""
        if not news or time.monotonic() - popup[1] < 1.5:
            return
        verb = next(v for v in ("Failed", "Received", "Sent") if v in news)
        count, name, path = news.pop(verb)
        if popup[0] and popup[0].winfo_exists():
            popup[0].destroy()
        popup[1] = time.monotonic()
        ui.sound(verb)
        if verb == "Failed":
            title = "Transfer failed" if count == 1 else f"{count} transfers failed"
        else:
            title = f"File {verb.lower()}" if count == 1 else f"{count} files {verb.lower()}"
        popup[0] = toast(root, title, name, path)

    def poll():
        logged = False
        for _ in range(200):  # a flood of events is handled in slices so the window stays alive
            if events.empty():
                break
            e = events.get()
            if isinstance(e, tuple):
                verb, item_ = e
                if verb == "Sent":
                    sent.append([time.time(), str(item_), str(pxp.folder_of(item_) or "")])
                    logged = True
                group = news.setdefault(verb, [0, "", None])
                group[:] = [group[0] + 1, item_ if verb == "Failed" else item_.name,
                            None if verb == "Failed" else item_]
            elif isinstance(e, dict):
                root.clipboard_clear()
                root.clipboard_append(e["text"])
                ui.sound("Received")
                toast(root, "Copied from phone", " ".join(e["text"].split()), None)
            elif e == "show":
                root.deiconify()
                root.lift()
            elif e == "sendto":
                send_to()
            elif e == "firewall":
                fix_firewall()
            elif e == "offline":
                offline.toggle(root, off, allow_firewall)
            elif e == "offlineqr":
                offline.show_window()
            elif e == "quit":
                threading.Timer(10, lambda: os._exit(0)).start()  # whatever is stuck, the app still ends
                keep_awake(False)
                offline.stop(wait=True)  # takes the offline Wi-Fi down first
                for closing in (icon.stop, server.shutdown, lambda: pxp.tls_server[0] and pxp.tls_server[0].shutdown()):
                    try:
                        closing()
                    except Exception:
                        pass
                try:
                    root.destroy()
                finally:
                    os._exit(0)  # no helper, tray icon or thread is left behind
        if logged:
            del sent[:-200]
            try:
                log.write_text(json.dumps(sent))  # once per batch, not once per file
            except OSError:
                ui.note_error()
            changed.set()
        notify()

    art = ui.app_icon(64)
    root.logo = ImageTk.PhotoImage(art)
    root.iconphoto(True, root.logo)
    item = lambda text, event, **kw: pystray.MenuItem(text, lambda: events.put(event), **kw)
    icon = pystray.Icon("PxP", art, "PxP", pystray.Menu(
        item("Open PxP", "show", default=True), item("Add to right-click Send to", "sendto"),
        item("Fix phone connection (firewall)", "firewall"),
        pystray.MenuItem(lambda item: "Stop offline mode" if offline.running() else "Start offline mode",
                         lambda: events.put("offline")),
        pystray.MenuItem("Show offline Wi-Fi QR", lambda: events.put("offlineqr"),
                         visible=lambda item: offline.running()),
        item("Quit", "quit")))
    icon.run_detached()
    threading.Thread(target=watch, daemon=True).start()
    every(300, refresh)
    every(300, progress)
    every(200, poll)
    root.mainloop()


if __name__ == "__main__":
    main()
