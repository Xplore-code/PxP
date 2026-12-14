"""PxP look and extras: themes, pill buttons, sounds, settings, autostart."""
import ctypes, json, os, queue, sys, threading, time, traceback, tkinter as tk
from tkinter import font as tkfont, messagebox, ttk
from pathlib import Path
from PIL import Image, ImageDraw, ImageTk
import pxp

THEMES = {  # iOS system colours
    "light": dict(bg="#f2f2f7", glass="#ffffff", edge="#d8d8de", text="#000000", soft="#6c6c70", accent="#007aff", on="#ffffff"),
    "dark": dict(bg="#1c1c1e", glass="#2c2c2e", edge="#48484a", text="#ffffff", soft="#aeaeb2", accent="#0a84ff", on="#ffffff"),
}
FILE = pxp.HOME / "settings.json"
cfg = {"theme": "dark", "mini": False, "sound": True, "newkey": False, "pin": False, "secure": False}
try:
    cfg.update(json.loads(FILE.read_text()))
except (OSError, ValueError):
    pass


moved = [False]  # True while the current mouse press is dragging the window


def save():
    FILE.write_text(json.dumps(cfg))


def note_error(error=None):
    """Keep the last errors in PxP/error.log (the .exe has no console to print them to)."""
    try:
        log = pxp.HOME / "error.log"
        with log.open("w" if log.exists() and log.stat().st_size > 200_000 else "a") as f:
            text = "".join(traceback.format_exception(error)) if error else traceback.format_exc()
            f.write(time.strftime("\n%Y-%m-%d %H:%M:%S\n") + text)
    except OSError:
        pass


class Worker:
    """One background thread for slow work, so it never freezes the window. Jobs run in order."""

    def __init__(self):
        self.jobs = queue.Queue()
        threading.Thread(target=self.loop, daemon=True).start()

    def loop(self):
        while True:
            self.jobs.get()()

    def run(self, root, work, done=None):
        """Run work() in the background, then done(result, error) back on the window's thread."""
        box = []

        def job():
            try:
                box.append((work(), None))
            except Exception as error:
                note_error()
                box.append((None, error))

        def check():
            if box:
                done(*box[0])
            else:
                root.after(50, check)

        self.jobs.put(job)
        if done:
            root.after(50, check)



def color(name):
    return THEMES[cfg["theme"]][name]


def rounded(c, x1, y1, x2, y2, r, **kw):
    p = (x1+r, y1, x2-r, y1, x2, y1, x2, y1+r, x2, y2-r, x2, y2, x2-r, y2,
         x1+r, y2, x1, y2, x1, y2-r, x1, y1+r, x1, y1)
    kw.setdefault("outline", "")
    return c.create_polygon(p, smooth=True, **kw)


# Small mode shows these three buttons side by side: an icon over a short word, so each is still easy to recognise.
SHORT = {
    "Send clipboard": "\U0001F4CB\nClipboard", "Sent": "\u2713\nSent", "No text copied": "\U0001F4CB\nEmpty", "Too long": "\u26A0\nToo long",
    "Open folder": "\U0001F4C2\nFolder", "Offline mode": "\U0001F4F6\nOffline", "Starting\u2026": "\U0001F4F6\nWait\u2026",
    "Stop offline mode": "\U0001F4F6\nStop", "Send folder": "\U0001F4C1\nSend folder", "Adding\u2026": "\u23F3\nAdding\u2026",
    "Can't read it": "\u26A0\nCan't read", "Folder is empty": "\U0001F4C1\nEmpty", "New QR": "\U0001F504\nNew QR",
    "New QR made": "\u2713\nNew QR",
}


class Pill(tk.Canvas):
    """A rounded button. tile=True: icon over a short word. flat=True: no border until the mouse is over it."""

    def __init__(self, parent, text, command, w=150, h=30, accent=lambda: False, tile=False, flat=False, fsize=9, tip=None):
        super().__init__(parent, width=w, height=h, highlightthickness=0, bd=0, cursor="hand2")
        self.tip, self.tipwin, self.tipjob = tip, None, None
        self.text, self.size, self.accent = text, (w, h), accent
        self.base, self.tile, self.flat, self.hover, self.fsize = (w, h), tile, flat, False, fsize
        # a press that turned into a drag must not also count as a click
        self.bind("<ButtonRelease-1>", lambda e: None if moved[0] else command())
        self.bind("<Enter>", lambda e: self.glow(True))
        self.bind("<Leave>", lambda e: self.glow(False))
        self.bind("<ButtonPress-1>", lambda e: self.hide_tip(), add="+")
        self.bind("<Destroy>", lambda e: self.hide_tip(), add="+")
        self.paint()

    def glow(self, on):
        self.hover = on
        self.paint()
        self.hide_tip()
        if on and self.tip:  # a short pause first, so tips do not flash while the mouse passes by
            self.tipjob = self.after(450, self.show_tip)

    def hide_tip(self):
        try:
            if self.tipjob:
                self.after_cancel(self.tipjob)
            if self.tipwin:
                self.tipwin.destroy()
        except tk.TclError:
            pass
        self.tipjob = self.tipwin = None

    def show_tip(self):
        """A small label under the button (above it when there is no room) saying what it does."""
        self.tipjob = None
        text = self.tip() if callable(self.tip) else self.tip
        if not text or not self.winfo_exists():
            return
        w = self.tipwin = tk.Toplevel(self.winfo_toplevel(), bg=color("edge"))
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        tk.Label(w, text=text, font=("Segoe UI", 9), bg=color("glass"), fg=color("text"), padx=8, pady=4,
                 wraplength=230, justify="left").pack(padx=1, pady=1)
        w.update_idletasks()
        tw, th = w.winfo_reqwidth(), w.winfo_reqheight()
        x = self.winfo_rootx() + self.winfo_width() // 2 - tw // 2
        y = self.winfo_rooty() + self.winfo_height() + 8
        if y + th > self.winfo_screenheight() - 48:
            y = self.winfo_rooty() - th - 8
        w.geometry(f"+{max(4, min(x, self.winfo_screenwidth() - tw - 4))}+{y}")

    def paint(self):
        w, h = self.size
        hot = self.accent()
        tk.Canvas.configure(self, bg=color("bg"))
        self.delete("all")
        if hot:
            fill = edge = color("accent")
        elif self.flat:
            fill = edge = color("glass") if self.hover else color("bg")
        else:
            fill, edge = (color("edge"), color("edge")) if self.hover else (color("glass"), color("edge"))
        # drawn 4x larger then shrunk, for smooth edges
        art = Image.new("RGB", (w * 4, h * 4), color("bg"))
        ImageDraw.Draw(art).rounded_rectangle(
            (2, 2, w * 4 - 3, h * 4 - 3), radius=min(h // 2, 14) * 4, width=4, fill=fill, outline=edge)
        self.img = ImageTk.PhotoImage(art.resize((w, h), Image.LANCZOS))
        self.create_image(0, 0, image=self.img, anchor="nw")
        shown = SHORT.get(self.text, self.text) if (self.tile or cfg["mini"]) else self.text
        fg = color("on" if hot else "text")
        if "\n" in shown and w < 50:  # a very narrow tile: the icon alone
            self.create_text(w // 2, h // 2, text=shown.split("\n", 1)[0], font=("Segoe UI Emoji", 13), fill=fg)
        elif "\n" in shown:  # icon over a short word
            icon, word = shown.split("\n", 1)
            self.create_text(w // 2, int(h * 0.36), text=icon, font=("Segoe UI Emoji", 12), fill=fg)
            size = 8
            while size > 6 and tkfont.Font(family="Segoe UI", size=size).measure(word) > w - 8:
                size -= 1  # a long word shrinks a little instead of being cut off, at any screen scaling
            self.create_text(w // 2, int(h * 0.74), text=word, font=("Segoe UI", size), fill=fg)
        else:
            size = self.fsize
            while size > 6 and tkfont.Font(family="Segoe UI", size=size).measure(shown) > w - 10:
                size -= 1
            self.create_text(w // 2, h // 2, text=shown, font=("Segoe UI", size), fill=fg)

    def fit(self, w=None, h=None):
        """Resize the button, or give it its normal size back."""
        self.size = (w, h) if w else self.base
        tk.Canvas.configure(self, width=self.size[0], height=self.size[1])
        self.paint()

    def config(self, text=None):
        self.text = text or self.text
        self.paint()


_windows = []  # (window, [(widget, role)]) for extra windows that must follow the theme


def register(win, parts):
    """Make an extra window (help, offline QR) follow the theme, now and on every later change."""
    _windows.append((win, parts))
    repaint()
    win.after(80, repaint)  # Windows only honours the dark title bar once the window is on screen


def repaint():
    for item in list(_windows):
        win, parts = item
        try:
            if not win.winfo_exists():
                _windows.remove(item)
                continue
            win.configure(bg=color("bg"))
            for widget, role in parts:
                if role:
                    widget.configure(bg=color("bg"), fg=color(role))
            titlebar(win)
        except tk.TclError:
            if item in _windows:
                _windows.remove(item)


def titlebar(root):
    try:  # dark title bar and rounded corners on Windows 11
        hwnd = ctypes.windll.user32.GetParent(root.winfo_id())
        for attr, value in ((20, int(cfg["theme"] == "dark")), (33, 2)):
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(ctypes.c_int(value)), 4)
    except (AttributeError, OSError):
        pass


def sound(kind):
    if not cfg["sound"]:
        return
    try:
        import winsound
        name = {"Received": "Windows Notify Messaging", "Sent": "Windows Notify Email",
                "Failed": "Windows Error"}[kind]
        path = Path(os.environ["WINDIR"]) / "Media" / f"{name}.wav"
        winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_ASYNC)
    except (ImportError, KeyError, RuntimeError):
        pass


RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"


def autostart(on=None):
    """Read (on=None) or set 'start with Windows'."""
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN, 0, winreg.KEY_ALL_ACCESS) as key:
        if on is None:
            try:
                winreg.QueryValueEx(key, "PxP")
                return True
            except OSError:
                return False
        if on:
            exe = f'"{sys.executable}"'
            if not getattr(sys, "frozen", False):
                script = Path(__file__).with_name("pxp_app.py")
                exe = f'"{Path(sys.executable).with_name("pythonw.exe")}" "{script}"'
            winreg.SetValueEx(key, "PxP", 0, winreg.REG_SZ, exe + " --hidden")
        else:
            winreg.DeleteValue(key, "PxP")


HELP = (
    ("Connect", "Same Wi-Fi: scan the QR code with PxP on your phone.\n"
                "No router: press Offline mode, scan the new QR to join the PC\u2019s Wi-Fi, turn mobile data off, "
                "then scan the QR in the main window."),
    ("Send", "PC \u2192 phone: drop files or folders here (a folder shows as one row).\nPhone \u2192 PC: choose files on the phone. "
             "Open folder shows what you received."),
    ("Text and links", "Send clipboard puts text on the other device\u2019s clipboard. No history, nothing is saved."),
    ("Auto reconnect", "Phones with the PxP app reconnect by themselves. Turn on Settings \u2192 Start with Windows. "
                       "Stuck? Tray icon \u2192 Fix phone connection."),
    ("Known phones", "Settings \u2192 Known phones: see who connected, Clear list, or Sign out all phones (new QR key)."),
    ("Encryption", "The PxP app connects encrypted. The phone browser page does not: "
                   "Settings \u2192 Encrypted only turns it off."),
    ("Small mode", "The arrow button shrinks the window. Send clipboard stays. Drag it from anywhere."),
    ("", "Works without internet.  K R A M \u270c"),
)
_help = [None]


def show_help(root):
    if _help[0] and _help[0].winfo_exists():
        _help[0].destroy()
    w = _help[0] = tk.Toplevel(root, bg=color("bg"), padx=14, pady=10)
    w.title("PxP help")
    w.resizable(False, False)
    w.attributes("-topmost", cfg["pin"])
    parts = []
    for title, body in HELP:
        for text, font, fg in ((title, ("Segoe UI", 10, "bold"), "text"), (body, ("Segoe UI", 9), "soft")):
            label = tk.Label(w, text=text, font=font, bg=color("bg"), fg=color(fg), wraplength=290,
                             justify="left", anchor="w")
            label.pack(fill="x", pady=(0, 6 if fg == "soft" else 0))
            parts.append((label, fg))
    w.update_idletasks()
    register(w, parts)  # follows the theme button even while the help is open


_phones = [None]


def show_phones(root):
    """Phones that have reached this PC, when each was last seen, and a way to clear the list or sign them all out."""
    if _phones[0] and _phones[0].winfo_exists():
        _phones[0].lift()
        return
    w = _phones[0] = tk.Toplevel(root, bg=color("bg"), padx=14, pady=10)
    w.title("PxP phones")
    w.resizable(False, False)
    w.attributes("-topmost", cfg["pin"])
    parts, pills = [], []

    def label(text, font, role, **kw):
        l = tk.Label(w, text=text, font=font, bg=color("bg"), fg=color(role), justify="left", anchor="w", **kw)
        l.pack(fill="x", pady=(0, 4))
        parts.append((l, role))

    label("Known phones", ("Segoe UI", 10, "bold"), "text")
    label("Phones with the PxP Android app reconnect by themselves when they are on the same Wi-Fi as this PC.",
          ("Segoe UI", 9), "soft", wraplength=320)
    tree = ttk.Treeview(w, columns=("seen",), height=6, selectmode="browse")
    tree.heading("#0", text="Phone", anchor="w")
    tree.heading("seen", text="Last seen", anchor="w")
    tree.column("#0", width=170)
    tree.column("seen", width=150)
    tree.pack(pady=6)
    bar = tk.Frame(w, bg=color("bg"))
    bar.pack(fill="x")
    parts.append((bar, None))

    def fill():
        if not w.winfo_exists():
            return
        with pxp.lock:
            rows = sorted(pxp.phones.items(), key=lambda kv: kv[1]["seen"], reverse=True)
        tree.delete(*tree.get_children())
        for ip, info in rows:
            ago = time.time() - info["seen"]
            seen = "Connected now" if ago < 15 else time.strftime("%d %b  %I:%M %p", time.localtime(info["seen"]))
            tree.insert("", "end", text=(info["name"] or "Phone") + "  \u00b7  " + ip, values=(seen,))
        if not rows:
            tree.insert("", "end", text="No phones yet", values=("",))
        for p in pills:
            p.paint()
        w.after(2000, fill)

    def clear():
        if messagebox.askyesno("PxP", "Clear the list of known phones? They can still connect, and show up again.", parent=w):
            pxp.clear_phones()
            fill()

    def sign_out():
        if messagebox.askyesno("PxP", "Sign out all phones? Each phone must scan the QR code again. "
                               "Files already on your phones are not touched.", parent=w):
            pxp.new_key()
            pxp.clear_phones()
            fill()

    for text, action, width in (("Clear list", clear, 90), ("Sign out all phones", sign_out, 150)):
        p = Pill(bar, text, action, w=width, h=26)
        p.pack(side="left", padx=(0, 6))
        pills.append(p)
    w.update_idletasks()
    register(w, parts)
    fill()


def app_icon(size=256):
    """Blue circle with two opposite arrows."""
    art = Image.new("RGBA", (1024, 1024), (0, 0, 0, 0))
    d = ImageDraw.Draw(art)
    d.ellipse((16, 16, 1008, 1008), fill="#0a84ff")
    for line in (((284, 384), (710, 384)), ((582, 256), (724, 384), (582, 512)),
                 ((740, 654), (314, 654)), ((442, 526), (300, 654), (442, 782))):
        d.line(line, fill="white", width=80, joint="curve")
        for x, y in (line[0], line[-1]):  # round the line ends
            d.ellipse((x - 40, y - 40, x + 40, y + 40), fill="white")
    return art.resize((size, size), Image.LANCZOS)
