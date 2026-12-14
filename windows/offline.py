"""Offline mode: the PC makes its own Wi-Fi (Wi-Fi Direct), no router or internet needed.

Windows' Wi-Fi calls can stall for a long time or never answer on some PCs. So they run in a small
helper process (PxP started a second time): the window can never freeze, a stuck helper is simply
closed, and the message says which step it stopped at. The helper keeps the network up while it
runs; if the network drops it is started again with the same name and password.
"""
import asyncio, os, secrets, socket, subprocess, sys, threading, time, traceback
from pathlib import Path
import pxp


class _Later:
    """Load a window library only when the window side needs it: the helper process must start fast."""

    def __init__(self, name):
        self.name = name

    def __getattr__(self, attr):
        import importlib
        return getattr(importlib.import_module(self.name), attr)


ui, tk = _Later("ui"), _Later("tkinter")


def log_error(error):
    try:
        with (pxp.HOME / "error.log").open("a") as f:
            f.write(time.strftime("\n%Y-%m-%d %H:%M:%S\n") + "".join(traceback.format_exception(error)))
    except OSError:
        pass

_lan_ips = pxp.lan_ips
state = {"proc": None, "window": None, "creds": None, "ip": None, "busy": False, "gen": 0,
         "root": None, "button": None, "asked": False, "fails": 0, "since": 0.0}
REPORT = pxp.HOME / "offline-status.txt"  # the helper writes what it is doing here
PREFERRED = pxp.HOME / "offline-method.txt"  # which way of making the network worked last time
ADDRESS = "192.168.137.1"  # where Windows puts the PC on a network it makes itself
PATIENCE = 60  # seconds to wait for the helper (it reports its own, shorter, limits first)


def addresses():
    try:
        return set(socket.gethostbyname_ex(socket.gethostname())[2])
    except OSError:
        return set()


def running():
    return state["proc"] is not None and not state["busy"]


def stop_file(pid):
    return pxp.HOME / f"offline-stop-{pid}"


def end_helper(wait=False):
    """Ask the helper to take its Wi-Fi network down, then make sure it is gone.

    The Windows hotspot stays on if its helper is simply killed, so the helper is asked first (it
    watches for a stop file). wait=True holds until it is gone; otherwise it is closed in the background."""
    proc, state["proc"] = state["proc"], None
    if not proc or proc.poll() is not None:
        return
    try:
        stop_file(proc.pid).write_text("stop")
    except OSError:
        pass

    def kill():
        if proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass
        stop_file(proc.pid).unlink(missing_ok=True)

    if wait:
        try:
            proc.wait(6)
        except subprocess.TimeoutExpired:
            pass
        kill()
    else:
        threading.Timer(8, kill).start()


def stop(wait=False):
    state["gen"] += 1  # cancels any pending callback
    end_helper(wait)
    state.update(creds=None, ip=None, busy=False, fails=0)
    pxp.lan_ips = _lan_ips
    pxp._ips[0] = 0
    if state["window"]:
        try:
            state["window"].destroy()
        except tk.TclError:
            pass
        state["window"] = None
    if state["button"]:
        state["button"].config(text="Offline mode")


def firewall_ok():
    """True if the PxP firewall rule also covers the offline network (it is a new network to Windows)."""
    try:
        out = subprocess.run(["netsh", "advfirewall", "firewall", "show", "rule", "name=PxP"],
                             capture_output=True, text=True, timeout=10,
                             creationflags=subprocess.CREATE_NO_WINDOW).stdout
    except (OSError, subprocess.SubprocessError, AttributeError):
        return True  # cannot tell, so do not nag
    return "192.168.137" in out


def publish(name, password, say=lambda line: None):
    say("step: loading the Wi-Fi Direct parts")
    from winrt.windows.devices.wifidirect import WiFiDirectAdvertisementPublisher
    from winrt.windows.security.credentials import PasswordCredential
    say("step: making the publisher")
    pub = WiFiDirectAdvertisementPublisher()
    say("step: setting the network name")
    pub.advertisement.is_autonomous_group_owner_enabled = True
    legacy = pub.advertisement.legacy_settings
    legacy.is_enabled = True
    legacy.ssid = name
    say("step: setting the password")
    credential = PasswordCredential()
    credential.password = password
    legacy.passphrase = credential
    say("step: asking Windows to start the network")
    pub.start()
    return pub


def status():
    from winrt.windows.devices.wifidirect import WiFiDirectAdvertisementPublisherStatus as Status
    return Status


def wifi_service_running():
    """Windows' Wi-Fi calls stall when the WLAN AutoConfig service is stopped (None = cannot tell)."""
    try:
        out = subprocess.run(["sc", "query", "WlanSvc"], capture_output=True, text=True, timeout=10,
                             creationflags=subprocess.CREATE_NO_WINDOW).stdout
    except (OSError, subprocess.SubprocessError, AttributeError):
        return None
    if "RUNNING" in out:
        return True
    return False if ("STOPPED" in out or "1060" in out) else None


# ---------------- the helper process ----------------

def alive(pid):
    """Is PxP itself still running? A helper must not keep the network up after PxP is gone."""
    if os.name == "nt":
        import ctypes
        kernel = ctypes.windll.kernel32
        kernel.OpenProcess.restype = ctypes.c_void_p
        handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not handle:
            return False
        waiting = kernel.WaitForSingleObject(ctypes.c_void_p(handle), 0) == 0x102  # still running
        kernel.CloseHandle(ctypes.c_void_p(handle))
        return waiting
    return os.getppid() == pid


class Network:
    """A running Wi-Fi network: is it still up, and take it down."""

    def __init__(self, up, down):
        self.up, self.down = up, down


def wifi_direct(name, password, say):
    """Way 1: Wi-Fi Direct. Works with no internet at all, but on some PCs Windows never answers."""
    pub = publish(name, password, say)
    say("waiting for Windows to start it")
    for _ in range(60):  # up to 12 s until Windows says started or gives up
        if pub.status in (status().STARTED, status().ABORTED):
            break
        time.sleep(0.2)
    if pub.status != status().STARTED:
        raise OSError(f"Windows could not start Wi-Fi Direct (status: {pub.status.name}).")
    return Network(lambda: pub.status == status().STARTED, pub.stop)


def mobile_hotspot(name, password, say):
    """Way 2: Windows' own Mobile Hotspot. It needs this PC to be connected to some network."""
    from winrt.windows.networking.connectivity import NetworkInformation
    from winrt.windows.networking.networkoperators import (
        NetworkOperatorTetheringAccessPointConfiguration, NetworkOperatorTetheringManager)
    say("step: looking for a network connection")
    profile = NetworkInformation.get_internet_connection_profile()
    if profile is None:
        profile = next(iter(NetworkInformation.get_connection_profiles()), None)
    if profile is None:
        raise OSError("this PC is not connected to any network, which Windows' Mobile Hotspot needs.")
    manager = NetworkOperatorTetheringManager.create_from_connection_profile(profile)
    on = lambda: int(manager.tethering_operational_state) == 1  # 1 = on

    async def start():
        if on():  # one left running by an earlier PxP: ours must replace it
            say("step: closing the old hotspot")
            await manager.stop_tethering_async()
        config = NetworkOperatorTetheringAccessPointConfiguration()
        config.ssid = name
        config.passphrase = password
        say("step: setting up the hotspot")
        await manager.configure_access_point_async(config)
        say("step: asking Windows to start the hotspot")
        result = await manager.start_tethering_async()
        if int(result.status) != 0:  # 0 = success
            raise OSError(f"Windows would not start the hotspot ({result.status.name} {result.error_message or ''}).")

    asyncio.run(start())
    return Network(on, lambda: asyncio.run(manager.stop_tethering_async()))


def attempt(job, seconds):
    """Run job in the background for at most `seconds`. Returns {"ok": value}, {"error": e}, or {} if it is stuck."""
    box = {}

    def work():
        try:
            box["ok"] = job()
        except BaseException as error:
            box["error"] = error

    threading.Thread(target=work, daemon=True).start()
    end = time.monotonic() + seconds
    while time.monotonic() < end and not box:
        time.sleep(0.1)
    return dict(box)


def _host(name, password, parent):
    def say(line):
        with REPORT.open("a", encoding="utf-8") as f:
            f.write(line.replace("\n", " ") + "\n")

    def last_step():
        try:
            lines = [l for l in REPORT.read_text(encoding="utf-8").splitlines() if l.startswith("step: ")]
            return lines[-1][6:] if lines else "starting"
        except OSError:
            return "starting"

    mine = stop_file(os.getpid())
    network = None
    try:
        say("reading the network addresses")
        before = addresses()
        ways = [("direct", "Wi-Fi Direct", wifi_direct, 12), ("hotspot", "Mobile Hotspot", mobile_hotspot, 30)]
        try:
            if PREFERRED.read_text().strip() == "hotspot":  # Wi-Fi Direct hung on this PC last time
                ways.reverse()
        except OSError:
            pass
        problems = []
        for key, label, way, seconds in ways:
            say(f"creating the Wi-Fi network ({label})")
            box = attempt(lambda: way(name, password, say), seconds)
            if "ok" in box:
                network = box["ok"]
                PREFERRED.write_text(key)
                break
            if "error" in box:
                log_error(box["error"])
                problems.append(f"{label}: {box['error']}")
            else:
                problems.append(f"{label}: Windows stopped answering at \"{last_step()}\".")
        if not network:
            if wifi_service_running() is False:
                problems.append("The Windows service \"WLAN AutoConfig\" is not running: turn Wi-Fi on.")
            say("error " + " ".join(problems))
            os._exit(1)  # a stuck Windows call cannot be cancelled
        ip = ""
        for _ in range(25):  # the address shows up a moment after the network starts
            now = addresses()
            new = {i for i in now - before if pxp.usable(i)}
            ip = ADDRESS if ADDRESS in now else next(iter(new), "")
            if ip:
                break
            time.sleep(0.2)
        say("ready " + (ip or ADDRESS))
        while alive(parent) and not mine.exists():
            if not network.up():
                return say("lost")
            time.sleep(0.5)
    except Exception as error:
        log_error(error)
        say(f"error {error}")
    finally:
        if network:
            attempt(network.down, 5)
        mine.unlink(missing_ok=True)


def host(name, password, parent):
    try:
        _host(name, password, parent)
    finally:
        os._exit(0)  # leave at once, even if a stuck Windows call is still hanging around


# ---------------- the window's side ----------------

def command():
    if getattr(sys, "frozen", False):
        return [sys.executable, "--offline-host"]
    return [sys.executable, str(Path(__file__).with_name("pxp_app.py")), "--offline-host"]


def launch(name, password):
    return subprocess.Popen(command() + [name, password, str(os.getpid())],
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def begin(name, password, restart):
    end_helper(True)
    state["busy"] = True
    state["gen"] += 1
    gen = state["gen"]
    state["button"].config(text="Starting\u2026")
    state["creds"] = (name, password)
    try:
        REPORT.write_text("", encoding="utf-8")
        state["proc"] = launch(name, password)
    except OSError as error:
        return failed(error, restart)
    state["since"] = time.monotonic()
    state["root"].after(100, follow, gen, restart)


def follow(gen, restart):
    """Read what the helper says, a few times a second. Nothing here can block."""
    if gen != state["gen"]:
        return
    try:
        lines = REPORT.read_text(encoding="utf-8").splitlines(keepends=True)
    except (OSError, ValueError):
        lines = []
    lines = [line.strip() for line in lines if line.endswith("\n")]  # skip a half-written line
    last = lines[-1] if lines else "starting the helper"
    exited = state["proc"].poll() is not None
    if last.startswith("error "):
        return failed(OSError(last[6:]), restart or not state["busy"])
    if exited or last == "lost":  # Windows dropped the network, or the helper died
        return failed(OSError(f"The network stopped while {last}."), restart or not state["busy"])
    if state["busy"]:
        if last == "ready" or last.startswith("ready "):
            ip = last[6:] or (state["ip"] if restart else None)
            if not ip:
                return failed(OSError("The network started but got no address."), restart)
            finish(ip, restart)
        elif time.monotonic() - state["since"] > PATIENCE:
            return failed(OSError(f"Windows did not answer for {PATIENCE} seconds while {last.removeprefix('step: ')}."), restart)
    state["root"].after(150 if state["busy"] else 2000, follow, gen, False if not state["busy"] else restart)


def finish(ip, restart):
    state.update(ip=ip, busy=False, fails=0)
    pxp.lan_ips = lambda: [ip]
    pxp._ips[0] = 0
    state["button"].config(text="Stop offline mode")
    if not restart:
        show_window()


def failed(error, restart):
    from tkinter import messagebox
    root = state["root"]
    ui.note_error(error)
    end_helper()
    state["fails"] += 1
    state["gen"] += 1
    if restart and state["fails"] < 3:  # try again quietly a few times
        state["busy"] = False
        root.after(3000, retry, state["gen"])
        return
    stop()
    messagebox.showerror("PxP", f"Offline mode failed.\n{error}\n\nYou can use your phone instead: turn on its "
                         "hotspot, connect this PC to it, then scan the QR code in the PxP window.", parent=root)


def retry(gen):
    if gen == state["gen"] and state["creds"]:
        begin(*state["creds"], True)


_worker = []  # netsh and the admin prompt only: they are slow, and must never hold up the QR code


def check_firewall(root, allow_firewall):
    """allow_firewall() adds the rule and returns True or False. It runs in the background."""
    def done(ok, error):
        if not ok:
            from tkinter import messagebox
            messagebox.showerror("PxP", "Could not change the firewall (admin permission was refused).\n"
                                 "Without it a phone may not be able to send files to the PC.", parent=root)

    if not _worker:
        _worker.append(ui.Worker())
    _worker[0].run(root, lambda: firewall_ok() or allow_firewall(), done)


def toggle(root, button, allow_firewall=None):
    state["root"], state["button"] = root, button
    if state["busy"]:
        return
    if state["creds"]:  # running, or about to try again
        stop()
        return
    begin("PxP-" + secrets.token_hex(2), secrets.token_hex(5), False)
    if allow_firewall and not state["asked"]:
        state["asked"] = True  # once per run; the phone cannot send to the PC without this rule
        check_firewall(root, allow_firewall)


def show_window():
    """The Wi-Fi QR for the phone. Closing it only hides it; the tray menu brings it back."""
    root, creds = state["root"], state["creds"]
    if not creds:
        return
    w = state["window"]
    if w and w.winfo_exists():
        w.deiconify()
        w.lift()
        return
    name, password = creds
    w = state["window"] = tk.Toplevel(root, padx=16, pady=12)
    w.title("PxP offline")
    w.attributes("-topmost", True)
    w.after(800, lambda: w.winfo_exists() and w.attributes("-topmost", ui.cfg["pin"]))
    w.protocol("WM_DELETE_WINDOW", w.withdraw)
    import qrcode
    from PIL import Image, ImageTk
    w.image = ImageTk.PhotoImage(qrcode.make(f"WIFI:T:WPA;S:{name};P:{password};;")
                                 .convert("RGB").resize((220, 220), Image.NEAREST))
    head = tk.Label(w, text="1. Scan to join the PC's Wi-Fi", font=("Segoe UI", 11, "bold"))
    code = tk.Label(w, image=w.image, bg="white", bd=8)  # a QR code must stay black on white
    info = tk.Label(w, text=f"Network: {name}\nPassword: {password}\n\n"
                    "2. Stay connected even if it says No internet.\nTurn mobile data off.\n"
                    "3. Scan the QR code in the main PxP window.\n\n"
                    "Offline mode keeps running in the background,\nyou can close this window.")
    head.pack()
    code.pack(pady=4)
    info.pack()
    ui.register(w, [(head, "text"), (info, "soft")])
