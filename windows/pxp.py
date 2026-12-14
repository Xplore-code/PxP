"""PxP: send files between a Windows PC and a phone over the same Wi-Fi."""
import hashlib, hmac, io, json, os, re, secrets, shutil, socket, ssl, stat, subprocess, sys, tempfile, threading, time, uuid, webbrowser, zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse
from urllib.request import Request, urlopen

PORT = 8765
HOME = (Path(sys.executable).parent if getattr(sys, "frozen", False) else Path.home()) / "PxP"
INBOX, OUTBOX = HOME / "Received", HOME / "Outbox"
for folder in (INBOX, OUTBOX):
    folder.mkdir(parents=True, exist_ok=True)
KEYFILE = HOME / "key.txt"
if not KEYFILE.exists():
    KEYFILE.write_text(secrets.token_urlsafe(12))
KEY = KEYFILE.read_text().strip()
PARTIAL = HOME / "Partial"  # unfinished uploads, kept so they can resume
PARTIAL.mkdir(exist_ok=True)
for old in PARTIAL.glob("*.part"):
    if time.time() - old.stat().st_mtime > 7 * 86400:
        old.unlink(missing_ok=True)
busy = set()  # fingerprints being uploaded right now
hashes = {}  # (path, size, modified) -> sha256
shared = {}  # id -> file waiting for the phone
lock = threading.Lock()
added = {}  # id -> when it was shared
origins = {}  # id -> "pc" or "phone"
dirs = {}  # id -> folder path, for files shared as part of a folder
newest = {}  # path -> id of its latest share


TYPES = {"Photos": "jpg jpeg png gif webp heic bmp", "Videos": "mp4 mov mkv avi webm 3gp",
         "Audio": "mp3 m4a wav flac ogg aac", "Documents": "pdf doc docx xls xlsx ppt pptx txt csv",
         "Apps": "apk exe msi", "Archives": "zip rar 7z"}


def sha_of(path):
    st = path.stat()
    key = (str(path), st.st_size, st.st_mtime_ns)
    if key not in hashes:
        h = hashlib.sha256()
        with path.open("rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        hashes[key] = h.hexdigest()
    return hashes[key]


def is_sha(s):
    return re.fullmatch("[0-9a-f]{64}", s or "") is not None


def kind(name):
    ext = Path(name).suffix.lower().lstrip(".")
    return next((k for k, v in TYPES.items() if ext in v.split()), "Other")


RESERVED = re.compile(r"(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?", re.I)  # Windows device names


def safe_name(raw, fallback="file"):
    """A sender's file name made safe: no folders, no device names like CON or NUL."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", raw or "").strip(" .")[:150] or fallback
    return "_" + name if RESERVED.fullmatch(name) else name


def mark_downloaded(path):
    """Mark a received file as coming from outside, so Windows SmartScreen warns before an .exe from a phone runs."""
    if os.name == "nt":
        try:
            with open(f"{path}:Zone.Identifier", "w") as f:
                f.write("[ZoneTransfer]\nZoneId=3\n")
        except OSError:
            pass


def safe_dir(raw):
    """A sender's folder path made safe: it can never leave the received folder."""
    parts = [safe_name(s, "") for s in re.split(r"[/\\]", raw or "")]
    return "/".join([s for s in parts if s][:16])


def share(path, origin="pc", folder=""):
    path = Path(path).resolve()
    if path.is_dir():
        for f in sorted(path.rglob("*"))[:5000]:
            if f.is_file():
                share(f, origin, f.parent.relative_to(path.parent).as_posix())
    elif path.is_file():
        with lock:
            key = uuid.uuid4().hex
            added[key] = time.time()
            origins[key] = origin
            dirs[key] = folder
            shared[key] = path
            newest[path] = key


def folder_of(path):
    """The top folder a shared file was sent in (as a path), or None for a single file."""
    path = Path(path)
    with lock:
        key = newest.get(path)  # the newest share of this file decides
        d = dirs.get(key) if key in shared else None
    if not d:
        return None
    root = path.parent
    for _ in range(len(d.split("/")) - 1):  # d is like Trip/day1: climb from the file's folder to Trip
        root = root.parent
    return root


def picked(ids):
    with lock:
        return [shared[i] for i in ids.split(",") if i in shared and shared[i].is_file()]


_ips = [0.0, []]


def usable(ip):
    return not ip.startswith(("127.", "169.254.", "0."))


def lan_ips():
    """All usable IPv4 addresses of this PC, default-route address first (cached 5 s)."""
    if time.time() - _ips[0] < 5 and _ips[1]:
        return _ips[1]
    found = []
    for target in ("10.255.255.255", "192.168.255.255", "172.31.255.255", "8.8.8.8"):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect((target, 1))
            ip = s.getsockname()[0]
            if usable(ip) and ip not in found:
                found.append(ip)
        except OSError:
            pass
        finally:
            s.close()
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            if usable(ip) and ip not in found:
                found.append(ip)
    except OSError:
        pass
    _ips[0], _ips[1] = time.time(), found or ["127.0.0.1"]
    return _ips[1]


def lan_ip():
    return lan_ips()[0]


TLS_PORT = PORT + 2  # the encrypted door, used by the PxP Android app
CERT, CERTKEY = HOME / "cert.pem", HOME / "cert.key"
FINGERPRINT = ""  # SHA-256 of our certificate: the QR code carries it, so the phone knows it reached this PC
tls_server = [None]
SECURE_ONLY = [False]  # True: the plain door (phone browser page) is closed to other devices


def make_cert():
    """A certificate made once on this PC and kept. Nobody else signs it: phones trust it by the fingerprint in the QR code."""
    global FINGERPRINT
    try:
        import datetime
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.x509.oid import NameOID
        if not (CERT.exists() and CERTKEY.exists()):
            key = ec.generate_private_key(ec.SECP256R1())
            name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "PxP")])
            now = datetime.datetime.now(datetime.timezone.utc)
            cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                    .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
                    .not_valid_after(now + datetime.timedelta(days=3650)).sign(key, hashes.SHA256()))
            CERTKEY.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                  serialization.NoEncryption()))
            CERT.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        FINGERPRINT = x509.load_pem_x509_certificate(CERT.read_bytes()).fingerprint(hashes.SHA256()).hex()
        return True
    except Exception:  # no cryptography package, or an unreadable certificate: PxP still works, unencrypted
        return False


def start_tls(handler):
    """Open the encrypted door next to the plain one. Returns False if it could not start."""
    if not make_cert():
        return False
    try:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(CERT, CERTKEY)
        server = Server(("0.0.0.0", TLS_PORT), handler)
        server.socket = ctx.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
    except (OSError, ssl.SSLError):
        return False
    tls_server[0] = server
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return True


def phone_url():
    url = f"http://{lan_ip()}:{PORT}/?k={KEY}"
    # the Android app reads these two and switches to the encrypted door; a phone browser just ignores them
    return url + f"&fp={FINGERPRINT}&s={TLS_PORT}" if FINGERPRINT and tls_server[0] else url


FIND_PORT = PORT + 1


def answer_searches():
    """Let a paired phone find this PC after its address changes. The key is proven, never sent."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.bind(("0.0.0.0", FIND_PORT))
    except OSError:
        return

    last = {}  # sender -> when it was last answered: a search is answered at most once a second

    def loop():
        while True:
            try:
                data, sender = s.recvfrom(256)
                now = time.time()
                if not data.startswith(b"PXP? ") or not 16 <= len(data) - 5 <= 64 or now - last.get(sender[0], 0) < 1:
                    continue  # too short a nonce would make the answer bigger than the question
                if len(last) > 256:
                    last.clear()
                last[sender[0]] = now
                probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                probe.connect(sender)
                ip = probe.getsockname()[0]  # the address this phone can reach us on
                probe.close()
                proof = hmac.new(KEY.encode(), data[5:] + b"|" + ip.encode(), "sha256").hexdigest()
                s.sendto(b"PXP! " + proof.encode(), sender)
            except OSError:
                pass

    threading.Thread(target=loop, daemon=True).start()


PHONES = HOME / "phones.json"
try:
    phones = json.loads(PHONES.read_text())  # ip -> {"name", "seen"}: phones that reached this PC with the key
except (OSError, ValueError):
    phones = {}
_saved = [0.0]


def note_phone(ip, name=""):
    name = re.sub(r"[^ -~]", "", name or "")[:40].strip()
    now = time.time()
    with lock:
        old = phones.get(ip)
        phones[ip] = {"name": name or (old or {}).get("name", ""), "seen": now}
        if old is None or old["name"] != phones[ip]["name"] or now - _saved[0] > 300:
            _saved[0] = now
            try:
                PHONES.write_text(json.dumps(phones))
            except OSError:
                pass


def clear_phones():
    with lock:
        phones.clear()
        try:
            PHONES.write_text("{}")
        except OSError:
            pass


def new_key():
    """Every phone paired so far stops working until it scans the QR code again."""
    global KEY
    KEY = secrets.token_urlsafe(12)
    KEYFILE.write_text(KEY)


outgoing = [None]  # the latest text for phones to pick up


def set_text(body):
    outgoing[0] = {"id": uuid.uuid4().hex, "body": body, "time": time.time()}


def current_text():
    note = outgoing[0]
    return note if note and time.time() - note["time"] < 600 else None


def qr_svg():
    try:
        import qrcode, qrcode.image.svg
    except ImportError:
        return b""
    out = io.BytesIO()
    qrcode.make(phone_url(), image_factory=qrcode.image.svg.SvgPathImage).save(out)
    return out.getvalue()


PAGE = """<!doctype html><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>PxP</title>
<style>
body{margin:0;background:#2433d6;color:#fff;font:16px system-ui,'Segoe UI',Roboto,sans-serif}
main{max-width:860px;margin:auto;padding:24px}
h1{font-size:clamp(72px,18vw,150px);margin:0;letter-spacing:-.06em;line-height:1}
#drop{display:block;background:#ffd62e;color:#111a6b;border-radius:48px 8px;padding:56px 20px;
 text-align:center;font-size:28px;font-weight:800;cursor:pointer;margin:20px 0}
#drop.over{background:#fff}
#pick{position:absolute;opacity:0;width:1px}
#drop:focus-within{outline:4px solid #fff}
li{list-style:none;display:flex;justify-content:space-between;gap:12px;padding:14px 0;
 border-bottom:2px solid #ffffff40;overflow-wrap:anywhere}
ul{padding:0}a{color:#ffd62e;font-weight:800}
#qr{display:flex;gap:20px;align-items:center;flex-wrap:wrap;overflow-wrap:anywhere}
#qr img{width:180px;background:#fff;border-radius:12px}
button{font:inherit;padding:8px 18px;border:2px solid #fff;background:none;color:#fff;border-radius:99px}
[hidden]{display:none!important}
#tabs{display:flex;gap:8px;overflow-x:auto;margin:10px 0}
#tabs button{white-space:nowrap}
#tabs .on{background:#fff;color:#111a6b}
#all{width:100%;background:#ffd62e;color:#111a6b;border:0;padding:14px;font-weight:800}
li{background:#ffffff18;border:0;border-radius:14px;padding:14px;margin:8px 0;align-items:center}
li a{background:#ffd62e;color:#111a6b;border-radius:99px;padding:8px 14px;text-decoration:none;white-space:nowrap}
@media(max-width:600px){h1{font-size:56px}main{padding:16px}#drop{padding:30px 16px;font-size:22px}}
#autob{width:100%;margin:8px 0}
#go{width:100%;background:#fff;color:#111a6b;font-weight:800;padding:16px;font-size:20px}
</style><main><h1>PxP</h1>
<div id="qr" hidden><img alt="QR code for your phone"><p>Scan with your phone camera, on the same Wi-Fi.<br><span></span></p></div>
<label id="drop"><span id="say"></span><input id="pick" type="file" multiple></label>
<button id="autob" hidden></button><p id="status" role="status"></p><h2 id="title"></h2><div id="tabs"></div><button id="all" hidden></button><ul id="list"></ul>
<button id="quit" hidden>Quit PxP</button></main>
<script>
const k=new URLSearchParams(location.search).get('k'),$=id=>document.getElementById(id);
const pc=['127.0.0.1','localhost'].includes(location.hostname), url=p=>p+(p.includes('?')?'&':'?')+'k='+k;
$('say').textContent=pc?'Drop files here to send to your phone':'Tap to choose and send files';
$('title').textContent=pc?'Ready for your phone':'Shared files';
if(pc){$('qr').hidden=$('quit').hidden=false;document.querySelector('#qr img').src=url('/qr')}
function send(file,tries=0){return new Promise((ok,no)=>{const x=new XMLHttpRequest();
 x.open('PUT',url('/upload?name='+encodeURIComponent(file.name)));
 x.upload.onprogress=e=>$('status').textContent=file.name+': '+Math.floor(e.loaded/e.total*100)+'%';
 x.onload=()=>x.status===200?ok():no('PC answered '+x.status);x.onerror=()=>no('connection lost');x.send(file)})
 .catch(r=>tries<2&&r==='connection lost'?($('status').textContent=file.name+': connection lost, trying again...',
 new Promise(w=>setTimeout(w,1500)).then(()=>send(file,tries+1))):Promise.reject(r))}
let queue=Promise.resolve();
function sendAll(files){const n=files.length;for(const [i,f] of [...files].entries())queue=queue.then(()=>send(f))
 .then(()=>$('status').textContent=f.name+(pc?' is ready on your phone page':' saved on your PC ('+(i+1)+' of '+n+')'))
 .catch(r=>$('status').textContent=f.name+' did not send ('+r+'). Keep this screen on, stay on the same Wi-Fi, check free space on the PC, then retry.')}
$('pick').onchange=e=>{sendAll(e.target.files);e.target.value=''};
addEventListener('dragover',e=>{e.preventDefault();$('drop').classList.add('over')});
addEventListener('dragleave',()=>$('drop').classList.remove('over'));
addEventListener('drop',e=>{e.preventDefault();$('drop').classList.remove('over');sendAll(e.dataTransfer.files)});
let files=[],seen='',tab='All',known=null,dlq=[],busy=false,auto=true;
try{auto=localStorage.getItem('auto')!=='0'}catch(e){}
function showAuto(){$('autob').textContent='Auto-download new files: '+(auto?'ON (keep this page open)':'OFF')}
if(!pc){$('autob').hidden=false;showAuto();$('autob').onclick=()=>{auto=!auto;try{localStorage.setItem('auto',auto?'1':'0')}catch(e){}showAuto()}}
function pump(){if(busy||!dlq.length)return;busy=true;const f=dlq.shift(),a=document.createElement('a');
 a.href=url('/get?id='+f.id);a.download=f.name;document.body.append(a);a.click();a.remove();
 $('status').textContent='Downloading '+f.name;setTimeout(()=>{busy=false;pump()},1500)}
function watch(list){if(pc)return;if(known===null){known=new Set(list.map(f=>f.id));return}
 for(const f of [...list].reverse())if(!known.has(f.id)){known.add(f.id);if(auto&&f.from==='pc')dlq.push(f)}pump()}
function draw(){const kinds=['All',...new Set(files.map(f=>f.kind))];if(!kinds.includes(tab))tab='All';
 $('tabs').replaceChildren(...kinds.map(t=>{const b=document.createElement('button');
  b.textContent=t+' '+files.filter(f=>t==='All'||f.kind===t).length;b.className=t===tab?'on':'';
  b.onclick=()=>{tab=t;draw()};return b}));
 const show=files.filter(f=>tab==='All'||f.kind===tab);
 $('all').hidden=pc||show.length<2;$('all').textContent='Download all '+show.length+' as one ZIP';
 $('all').onclick=()=>location.href=url('/zip?id='+show.map(f=>f.id).join(','));
 $('list').replaceChildren(...show.map(f=>{const li=document.createElement('li');
  const info=document.createElement('span'),when=document.createElement('small');
  when.style.display='block';
  const d=new Date(f.time*1000),y=new Date();y.setDate(y.getDate()-1);
  const day=d.toDateString()===new Date().toDateString()?'Today':d.toDateString()===y.toDateString()?'Yesterday':d.toLocaleDateString();
  when.textContent=day+' '+d.toLocaleTimeString();
  info.append(f.name+' ('+(f.size/1048576).toFixed(1)+' MB)',when);li.append(info);
  if(!pc){const a=document.createElement('a');a.href=url('/get?id='+f.id);a.textContent='Download';li.append(a)}
  return li}))}
async function refresh(){try{const d=await (await fetch(url('/list'))).json();
 if(pc)document.querySelector('#qr span').textContent=d.phone;
 watch(d.files);const now=JSON.stringify(d.files);if(now!==seen){seen=now;files=d.files;draw()}}catch(e){$('status').textContent='PxP on your PC is not reachable.'}}
refresh();setInterval(refresh,2000);
$('quit').onclick=async()=>{await fetch(url('/quit'),{method:'POST'});document.body.textContent='PxP is closed.'};
</script>"""


DENY = ("<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
        "<title>PxP</title><body style=\"font:18px system-ui,sans-serif;padding:24px;background:#2433d6;color:#fff;"
        "line-height:1.5\"><h1 style='font-size:64px;margin:0'>PxP</h1>"
        "<p><b>PxP is running, but this link is missing its key, or the key is old.</b></p>"
        "<p>Fix: on your PC open the PxP window and scan the QR code again. "
        "Or press <i>Copy link</i> in the PxP window and send the whole link to your phone.</p>"
        "<p>Still stuck? Close PxP completely (tray icon, Quit), check Task Manager for any other PxP.exe, "
        "pythonw.exe or python.exe that is still running, end it, then open PxP once more.</p>"
        "<p style='opacity:.7'>Error 403: wrong or missing key.</p></body>")


CSP = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src 'self' data:; "
       "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")


class Handler(BaseHTTPRequestHandler):
    timeout = 60  # a silent or half-open connection cannot hold a thread forever

    def log_message(self, *args):
        pass

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")  # the key is in the link: never pass it on
        super().end_headers()

    def length(self):
        """The Content-Length of this request, or None when it is missing, negative or not a number."""
        raw = self.headers.get("Content-Length", "0").strip()
        return int(raw) if raw.isdigit() else None

    def reply(self, body=b"", kind="text/plain", code=200):
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        if kind.startswith("text/html"):
            self.send_header("Content-Security-Policy", CSP)
            self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def route(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        ok = secrets.compare_digest(q.get("k", "").encode(), KEY.encode())
        return u.path, q, ok

    def local(self):
        return self.client_address[0] == "127.0.0.1"

    def refused(self):
        """Secure mode: other devices may only use the encrypted door."""
        return SECURE_ONLY[0] and tls_server[0] is not None and not self.local() and not isinstance(self.connection, ssl.SSLSocket)

    def do_GET(self):
        path, q, ok = self.route()
        if path == "/ping":  # no key needed: lets you test the connection from the phone
            return self.reply(b"PxP is running. The connection works.")
        if self.refused():
            return self.reply(b"Secure mode is on. Use the PxP app on your phone.", code=403)
        if not ok:
            return self.reply(DENY.encode(), "text/html; charset=utf-8", 403)
        if path == "/list" and not self.local():
            note_phone(self.client_address[0], q.get("n", ""))
        if path == "/":
            self.reply(PAGE.encode(), "text/html; charset=utf-8")
        elif path == "/qr" and self.local():
            self.reply(qr_svg(), "image/svg+xml")
        elif path == "/list":
            with lock:
                items = list(reversed(list(shared.items())))
            files = []
            for i, p in items:  # the disk is read outside the lock, so uploads never wait for it
                try:
                    st = p.stat()
                except OSError:
                    continue  # moved or deleted
                if stat.S_ISREG(st.st_mode):
                    files.append({"id": i, "name": p.name, "size": st.st_size, "kind": kind(p.name), "time": added[i],
                                  "from": origins.get(i, "pc"), "dir": dirs.get(i, "")})
            self.reply(json.dumps({"files": files, "phone": phone_url(), "name": socket.gethostname(), "text": current_text()}).encode(), "application/json")
        elif path == "/hash" and q.get("id") in shared and shared[q["id"]].is_file():
            self.reply(sha_of(shared[q["id"]]).encode())
        elif path == "/offset" and is_sha(q.get("sha")):
            part = PARTIAL / f"{q['sha']}.part"
            self.reply(str(part.stat().st_size if part.exists() else 0).encode())
        elif path == "/get" and q.get("id") in shared and shared[q["id"]].is_file():
            file = shared[q["id"]]
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            size = file.stat().st_size
            off = int(q["off"]) if q.get("off", "").isdigit() else 0
            off = off if off <= size else 0
            self.send_header("Content-Length", str(size - off))
            self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + quote(file.name))
            self.end_headers()
            with file.open("rb") as f:
                f.seek(off)
                shutil.copyfileobj(f, self.wfile, 1 << 20)
        elif path == "/zip" and picked(q.get("id", "")):
            with tempfile.TemporaryFile(dir=OUTBOX) as tmp:
                with zipfile.ZipFile(tmp, "w") as z:
                    for n, file in enumerate(picked(q["id"])):
                        name = file.name if file.name not in z.namelist() else f"{n}-{file.name}"
                        z.write(file, name)
                size = tmp.tell()
                tmp.seek(0)
                self.send_response(200)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Length", str(size))
                self.send_header("Content-Disposition", 'attachment; filename="PxP-files.zip"')
                self.end_headers()
                shutil.copyfileobj(tmp, self.wfile, 1 << 20)
        else:
            self.reply(b"Not found.", code=404)

    do_HEAD = do_GET

    def got_text(self, body):
        pass

    def do_PUT(self):
        path, q, ok = self.route()
        if self.refused():
            return self.reply(b"Secure mode is on. Use the PxP app on your phone.", code=403)
        if ok and path == "/text" and not self.local():
            size = self.length()
            if not size or size > 400_000:
                return self.reply(b"Too long.", code=413)
            self.got_text(self.rfile.read(size).decode("utf-8", "replace"))
            return self.reply(b"ok")
        if not ok or path != "/upload":
            return self.reply(b"Not allowed.", code=403)
        name = safe_name(q.get("name", ""))
        sub = safe_dir(q.get("dir"))
        folder = OUTBOX if self.local() else INBOX / "Folders" / sub if sub else INBOX / kind(name)
        folder.mkdir(parents=True, exist_ok=True)
        sha = q.get("sha") if is_sha(q.get("sha")) else None
        left = self.length()
        if left is None:
            return self.reply(b"Bad request.", code=400)
        if shutil.disk_usage(PARTIAL).free < left + (256 << 20):  # keep room: a full disk must not break the PC
            return self.reply(b"Not enough free space on the PC.", code=507)
        part = PARTIAL / f"{sha or uuid.uuid4().hex}.part"
        off = int(q["off"]) if sha and q.get("off", "").isdigit() else 0
        with lock:
            have = part.stat().st_size if part.exists() else 0
            if sha in busy or (off and off != have):
                return self.reply(b"Try again.", code=409)
            if sha:
                busy.add(sha)
        try:
            if sha:
                self.connection.settimeout(30)  # a vanished phone must not hold the file forever
            running = hashlib.sha256() if sha and not off else None  # check while writing, not by reading it all again
            with part.open("ab" if off else "wb") as f:
                while left:
                    chunk = self.rfile.read(min(left, 1 << 20))
                    if not chunk:
                        raise ConnectionError("upload stopped")
                    f.write(chunk)
                    if running:
                        running.update(chunk)
                    left -= len(chunk)
            if sha and (running.hexdigest() if running else sha_of(part)) != sha:
                part.unlink()
                return self.reply(b"File arrived damaged.", code=422)
            with lock:
                target, n = folder / name, 1
                while target.exists():
                    target = folder / f"{Path(name).stem} ({n}){Path(name).suffix}"
                    n += 1
                part.rename(target)
            mark_downloaded(target)
        except OSError:  # includes lost connections and timeouts
            if not sha:
                part.unlink(missing_ok=True)
            return self.reply(b"Could not save the file.", code=500)
        finally:
            busy.discard(sha)
        share(target, "phone")  # also lets other phones download it
        self.reply(b"ok")

    def do_POST(self):
        path, _, ok = self.route()
        if not ok or not self.local():
            return self.reply(b"Not allowed.", code=403)
        if path == "/add":
            size = self.length()
            if not size or size > 1_000_000:
                return self.reply(b"Bad request.", code=400)
            for p in json.loads(self.rfile.read(size)):
                share(p)
        self.reply(b"ok")
        if path == "/quit":
            threading.Thread(target=self.server.shutdown).start()


def install():
    """Add PxP to the right-click Send to menu and the desktop."""
    quoted = lambda s: "'" + str(s).replace("'", "''") + "'"
    pyw = Path(sys.executable).with_name("pythonw.exe")
    script = Path(__file__).resolve()
    ps = "$w = New-Object -ComObject WScript.Shell\n"
    for folder, name in (("SendTo", "PxP - send to my phone"), ("Desktop", "PxP")):
        ps += (f"$s = $w.CreateShortcut((Join-Path $w.SpecialFolders.Item('{folder}') '{name}.lnk'))\n"
               f"$s.TargetPath = {quoted(pyw)}\n"
               f"$s.Arguments = {quoted(chr(34) + str(script) + chr(34))}\n$s.Save()\n")
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True)
    print("Done. PxP is on your desktop and in the right-click 'Send to' menu.")


class Server(ThreadingHTTPServer):
    allow_reuse_address = False  # so a second copy cannot take the same port
    request_queue_size = 64  # many files at once must not get "connection refused"

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], OSError):  # phones drop connections all the time, and some talk to the wrong door
            super().handle_error(request, client_address)


def main():
    if "--install" in sys.argv:
        return install()
    files = [str(Path(a).resolve()) for a in sys.argv[1:]]
    page = f"http://127.0.0.1:{PORT}/?k={KEY}"
    try:
        server = Server(("0.0.0.0", PORT), Handler)
    except OSError:  # already running: hand over the files
        urlopen(Request(f"http://127.0.0.1:{PORT}/add?k={KEY}",
                        data=json.dumps(files).encode(), method="POST"), timeout=5)
        if not files:
            webbrowser.open(page)
        return
    for f in files:
        share(f)
    answer_searches()
    start_tls(Handler)
    webbrowser.open(page)
    server.serve_forever()


if __name__ == "__main__":
    main()
