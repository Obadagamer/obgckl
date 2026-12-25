#!/usr/bin/env python3
# OBG AI LOCAL - تشغيل واحد: يحدّث الحزم، يثبّت Ollama والموديل، يختبره، ثم يفتح الواجهة | موديل محلي بلا إنترنت أو رصيد
import os, sys, re, json, time, uuid, signal, threading, subprocess, shutil, base64, contextlib, platform
import socket as socket_mod
import urllib.parse, urllib.request, urllib.error, html
from pathlib import Path
from html.parser import HTMLParser
try:
    from flask import Flask, request, jsonify, Response
except ImportError:
    print("[OBG] Installing Flask...", flush=True)
    subprocess.check_call([sys.executable, "-m", "pip", "install", "flask"])
    from flask import Flask, request, jsonify, Response

IS_WIN = os.name == "nt"
IS_TERMUX = "com.termux" in os.environ.get("PREFIX", "") or os.path.exists("/data/data/com.termux")
for _st in (sys.stdout, sys.stderr):  # كونسول ويندوز القديم ينهار مع العربية/الإيموجي بدون هذا
    try: _st.reconfigure(encoding="utf-8", errors="replace")
    except Exception: pass

def atomic_write(path, text, mode=None):
    """كتابة آمنة ضد انقطاع الكهرباء: ملف مؤقت ثم استبدال، مع نسخة .bak من القديم."""
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    if mode is not None:
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
        f = os.fdopen(fd, "w", encoding="utf-8")
    else:
        f = open(str(tmp), "w", encoding="utf-8")
    with f:
        f.write(text); f.flush()
        try: os.fsync(f.fileno())
        except OSError: pass
    if path.exists():
        try: shutil.copy2(str(path), str(path) + ".bak")
        except OSError: pass
    os.replace(str(tmp), str(path))

APP_NAME = "OBG AI LOCAL"
def _env(*names, default=""):
    for n in names:
        v = os.environ.get(n, "").strip()
        if v: return v
    return default

API_KEY = _env("OBG_LOCAL_KEY")
API_URL = _env("OBG_LOCAL_URL", default="http://127.0.0.1:11434/v1/chat/completions")
MODEL = _env("OBG_LOCAL_MODEL", default="hf.co/bartowski/Dolphin3.0-Llama3.2-3B-GGUF:Q4_K_M")
MAX_TOKENS = int(os.environ.get("OBG_MAX_TOKENS", "2048"))  # حد طول الرد
TEMPERATURE = float(os.environ.get("OBG_TEMPERATURE", "0.4"))
TEMP_CHAT = float(os.environ.get("OBG_TEMP_CHAT", "0.4"))   # حرارة المحادثة (أقل = هلوسة أقل)
TEMP_DEV = float(os.environ.get("OBG_TEMP_DEV", "0.15"))    # حرارة وضع المطوّر
NUM_CTX = int(os.environ.get("OBG_NUM_CTX", "4096" if IS_TERMUX else "8192"))        # حجم السياق للموديل المضبوط
TUNE = os.environ.get("OBG_TUNE", "1") == "1"               # ضبط الموديل تلقائياً (Modelfile)
REQ_TIMEOUT = int(os.environ.get("OBG_TIMEOUT", "600"))  # مهلة انتظار رد الموديل بالثواني
USE_REASONING = os.environ.get("OBG_REASONING", "0") == "1"  # خاص ببعض المزودين مثل OpenRouter
HOST = os.environ.get("OBG_HOST", "127.0.0.1")
PORT = int(os.environ.get("OBG_PORT", "5001"))
HOME = Path.home().resolve()
WORK_DIR = Path(os.environ.get("OBG_WORK_DIR", str(HOME / "obg_workspace"))).expanduser().resolve()
WORK_DIR.mkdir(parents=True, exist_ok=True)
LOG_PATH = WORK_DIR / "obg_terminal.log"
try:
    if LOG_PATH.exists() and LOG_PATH.stat().st_size > 2_000_000:
        os.replace(str(LOG_PATH), str(LOG_PATH) + ".old")
except OSError:
    pass
PROFILE_PATH = WORK_DIR / "environment_profile.json"
CONFIG_PATH = WORK_DIR / "config_local.json"
LEGACY_CONFIG = WORK_DIR / "config_local_unused.json"
APP_DIR = Path(__file__).resolve().parent
VERSION = "6.3"
UPDATE_URL = _env("OBG_UPDATE_URL", default="https://raw.githubusercontent.com/Obadagamer/obgckl/main/obg_local.py")

def load_config():
    global API_KEY, API_URL, MODEL, UPDATE_URL
    for p in (CONFIG_PATH, Path(str(CONFIG_PATH) + ".bak"), LEGACY_CONFIG):
        try:
            if p.exists():
                c = json.loads(p.read_text(encoding="utf-8"))
                API_KEY = str(c.get("api_key") or API_KEY).strip()
                API_URL = str(c.get("api_url") or API_URL).strip()
                MODEL = str(c.get("model") or MODEL).strip()
                UPDATE_URL = str(c.get("update_url") or UPDATE_URL).strip()
                return
        except Exception:
            continue

def mask_key(k):
    k = str(k or "")
    if not k: return "غير مضبوط"
    return (k[:8] + "…" + k[-4:]) if len(k) > 16 else "••••••••"

def save_config(key, url, model, update_url=""):
    global API_KEY, API_URL, MODEL, UPDATE_URL
    key, url, model, update_url = [str(x or "").strip() for x in (key, url, model, update_url)]
    for label, u in (("رابط API", url), ("رابط التحديث", update_url)):
        if u and not u.startswith(("https://", "http://")): raise ValueError(label + " يجب أن يبدأ بـ https://")
    if key and re.search(r"\s", key): raise ValueError("المفتاح لا يجب أن يحوي مسافات.")
    if model and re.search(r"\s", model): raise ValueError("اسم الموديل لا يجب أن يحوي مسافات.")
    if key: API_KEY = key
    if url: API_URL = url
    if model: MODEL = model
    if update_url: UPDATE_URL = update_url
    atomic_write(CONFIG_PATH, json.dumps({"api_key": API_KEY, "api_url": API_URL, "model": MODEL, "update_url": UPDATE_URL}, ensure_ascii=False), 0o600)

load_config()
MAX_BODY = 14 * 1024 * 1024
MAX_STEPS = int(os.environ.get("OBG_MAX_STEPS", "40"))
COMMAND_TIMEOUT = 600
MAX_OUTPUT = 8000
API_RETRIES = 6
CONTEXT_LIMIT = 14000

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = MAX_BODY
app.config["JSON_AS_ASCII"] = False
log_lock = threading.RLock()
task_lock = threading.Lock()
sessions_lock = threading.RLock()
jobs_lock = threading.RLock()
sessions, jobs = {}, {}
terminal_lines = []
terminal_seq = 0
profile = {}
try:
    if PROFILE_PATH.exists():
        profile = json.loads(PROFILE_PATH.read_text(encoding="utf-8"))
except Exception:
    profile = {}

SHELL = "/data/data/com.termux/files/usr/bin/bash"
if not Path(SHELL).exists():
    SHELL = shutil.which("bash") or "/bin/sh"

# ---------------- أدوات مساعدة ----------------
def redact(value):
    s = str(value)
    if API_KEY:
        s = s.replace(API_KEY, "[API KEY HIDDEN]")
    return re.sub(r"(dlm_live_|sk-or-v1-)[A-Za-z0-9_-]+", "[API KEY HIDDEN]", s)

def terminal_log(text, echo=True):
    global terminal_seq
    text = redact(text)
    with log_lock:
        for line in str(text).splitlines() or [""]:
            terminal_seq += 1
            item = {"id": terminal_seq, "time": time.strftime("%H:%M:%S"), "text": line[:3000]}
            terminal_lines.append(item)
            if len(terminal_lines) > 1500:
                del terminal_lines[:400]
            try:
                with LOG_PATH.open("a", encoding="utf-8") as f:
                    f.write("[%s] %s\n" % (item["time"], line[:3000]))
            except OSError:
                pass
            if echo:
                try:
                    print("[OBG] " + line[:3000], flush=True)
                except Exception:
                    pass

def allowed_path(raw):
    raw = str(raw or "").strip()
    if not raw:
        raise ValueError("اكتب مساراً.")
    p = Path(raw).expanduser()
    if not p.is_absolute():
        p = HOME / p
    p = p.resolve()
    roots = [HOME]
    shared = HOME / "storage" / "shared"
    if shared.exists():
        roots.append(shared.resolve())
    if not any(p == r or r in p.parents for r in roots):
        raise ValueError("المسار خارج Termux home أو التخزين المشترك.")
    return p

def kill_proc(proc):
    if IS_WIN:
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, timeout=15)
        except Exception:
            try: proc.kill()
            except Exception: pass
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except Exception:
        try: proc.terminate()
        except Exception: pass
    try:
        proc.wait(timeout=3)
    except Exception:
        try: os.killpg(proc.pid, signal.SIGKILL)
        except Exception:
            try: proc.kill()
            except Exception: pass

def clean_html(s):
    return html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]*>", "", s))).strip()

def environment_report():
    parts = ["## System\n%s | Python %s" % (platform.platform(), platform.python_version())]
    try:
        du = shutil.disk_usage(str(HOME))
        parts.append("## Disk\nfree %.1f GB of %.1f GB" % (du.free / 1e9, du.total / 1e9))
    except Exception:
        pass
    names = ("python", "pip", "git", "node", "ollama", "curl", "pkg", "winget", "apt")
    parts.append("## Tools\n" + "\n".join("%s: %s" % (n, shutil.which(n) or "-") for n in names))
    parts.append("## Shell\n%s" % ("Windows cmd.exe" if IS_WIN else SHELL))
    parts.append("## Home\n%s" % HOME)
    return "\n\n".join(parts)

def platform_info():
    if IS_WIN:
        return ("the user's Windows PC (commands run in cmd.exe)",
                "Windows: install with winget or pip (never sudo). Use Windows commands (dir, type, copy), not Linux ones. Add -y or --silent to installs.")
    if IS_TERMUX:
        return ("the user's Android phone inside Termux", "Termux: use pkg (never apt or sudo). Add -y to installs.")
    return ("the user's Linux computer", "Linux: never use sudo; prefer pip or user-level tools. Add -y to installs.")

def find_ollama():
    exe = shutil.which('ollama')
    if exe: return exe
    if IS_WIN:  # بعد التثبيت لا يُحدَّث PATH حتى تُعاد فتح الطرفية
        for base in (os.environ.get("LOCALAPPDATA"), os.environ.get("ProgramFiles"), r"C:\Program Files"):
            if not base: continue
            for rel in ("Programs/Ollama/ollama.exe", "Ollama/ollama.exe"):
                p = Path(base) / rel
                if p.exists(): return str(p)
    return None

def save_profile(text):
    global profile
    profile = {"description": str(text or "")[:4000], "updated": time.strftime("%Y-%m-%d %H:%M:%S"),
               "detected": environment_report()}
    try:
        atomic_write(PROFILE_PATH, json.dumps(profile, ensure_ascii=False, indent=2))
    except OSError:
        pass
    terminal_log("تم حفظ بيئة العمل وفحص Termux.")
    return profile

# ---------------- الويب ----------------
UA = {"User-Agent": "Mozilla/5.0 (Linux; Android 13) OBG-AI-Termux/5.0"}

def real_url(href):
    href = html.unescape(href)
    if href.startswith("//"):
        href = "https:" + href
    q = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
    return urllib.parse.unquote(q["uddg"][0]) if "uddg" in q else href

def search_web(query):
    q = str(query or "").strip()[:500]
    if not q:
        return "عبارة البحث فارغة."
    req = urllib.request.Request("https://html.duckduckgo.com/html/?q=" + urllib.parse.quote(q), headers=UA)
    with urllib.request.urlopen(req, timeout=30) as r:
        page = r.read().decode("utf-8", "replace")
    links = re.findall(r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>', page, re.S | re.I)
    snips = re.findall(r'<(?:a|div)[^>]+class="result__snippet"[^>]*>(.*?)</(?:a|div)>', page, re.S | re.I)
    out = []
    for i, (href, title) in enumerate(links[:8]):
        snip = clean_html(snips[i]) if i < len(snips) else ""
        out.append("%d. %s\n%s\n%s" % (i + 1, clean_html(title), real_url(href), snip))
    return "\n\n".join(out) or "لم يتم استخراج نتائج. جرّب عبارة أخرى."

class TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__(); self.parts = []; self.skip = 0
    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript", "svg"): self.skip += 1
    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "svg") and self.skip: self.skip -= 1
    def handle_data(self, data):
        if not self.skip and data.strip(): self.parts.append(data.strip())

def fetch_page(url):
    url = str(url or "").strip()
    if not url.startswith(("https://", "http://")):
        raise ValueError("الرابط يجب أن يبدأ بـ http:// أو https://")
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=30) as r:
        raw = r.read(1_500_000).decode("utf-8", "replace"); final = r.geturl()
    p = TextExtractor(); p.feed(raw)
    return "URL: %s\n\n%s" % (final, "\n".join(p.parts)[:14000])

def see_image(url):
    url = str(url or "").strip()
    if not url.startswith(("https://", "http://")):
        raise ValueError("رابط غير صالح.")
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=30) as r:
        ctype = (r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        raw = r.read(4_000_001)
    if len(raw) > 4_000_000: raise ValueError("الصورة أكبر من 4MB.")
    if not ctype.startswith("image/"): raise ValueError("الرابط ليس صورة (%s)." % (ctype or "؟"))
    return "data:%s;base64,%s" % (ctype, base64.b64encode(raw).decode())

def download(url, path):
    url = str(url or "").strip()
    if not url.startswith(("https://", "http://")):
        raise ValueError("رابط غير صالح.")
    p = allowed_path(path); p.parent.mkdir(parents=True, exist_ok=True)
    size = 0
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=60) as r, open(str(p) + ".part", "wb") as f:
        while True:
            chunk = r.read(65536)
            if not chunk: break
            size += len(chunk)
            if size > 80 * 1024 * 1024:
                raise ValueError("الملف أكبر من 80MB.")
            f.write(chunk)
    os.replace(str(p) + ".part", str(p))
    terminal_log("تم التنزيل: %s (%d bytes)" % (p, size))
    return "تم التنزيل: %s (%d bytes)" % (p, size)

# ---------------- الأوامر ----------------
def command_guard(command):
    c = command.strip()
    if len(c) > 8000: return "الأمر أطول من الحد."
    bad = [r"(^|[;&|\s])rm\s+-[a-z]*r[a-z]*f?[a-z]*\s+(/|~|\$HOME|\"\$HOME\")(\s|$|/\*)",
           r"(^|[;&|\s])mkfs(\.|\s)", r"(^|[;&|\s])dd\s+if=", r"(^|[;&|\s])(reboot|shutdown|poweroff)(\s|$)",
           r"(^|[;&|\s])su(\s|$)", r":\(\)\s*\{", r">\s*/dev/(sd|mmcblk|block)", r"chmod\s+-R\s+777\s+/",
           r"curl[^\n|]*\|\s*(sudo\s+)?(bash|sh)", r"wget[^\n|]*\|\s*(sudo\s+)?(bash|sh)",
           r"(^|[;&|\s])format\s+[a-z]:", r"(^|[;&|\s])(del|erase)\s+/[sfq][^\n]*[a-z]:\\",
           r"(^|[;&|\s])(rd|rmdir)\s+/s[^\n]*[a-z]:\\", r"remove-item[^\n]*-recurse[^\n]*([a-z]:\\|\$env:userprofile|~)", r"remove-item[^\n]*([a-z]:\\|\$env:userprofile|~)[^\n]*-recurse",
           r"(^|[;&|\s])diskpart(\s|$)", r"reg\s+delete\s+hk", r"(^|[;&|\s])(restart-computer|stop-computer)(\s|$)"]
    if any(re.search(p, c, re.I) for p in bad):
        return "رُفض الأمر لأنه قد يمسح النظام أو يسبب ضرراً واسعاً. استخدم بديلاً أضيق أو نفّذه يدوياً."
    return None

def stream_process(proc, bucket, done, label):
    try:
        for line in iter(proc.stdout.readline, ""):
            if not line: break
            bucket.append(line)
            terminal_log("[%s] %s" % (label, line.rstrip()))
            if sum(len(x) for x in bucket) > MAX_OUTPUT * 2:
                bucket[:] = bucket[-200:]
    except Exception as e:
        terminal_log("[%s] خطأ قراءة: %s" % (label, e))
    finally:
        try: proc.stdout.close()
        except Exception: pass
        done.set()

def spawn(command):
    env = {**os.environ, "OBG_WORK_DIR": str(WORK_DIR), "DEBIAN_FRONTEND": "noninteractive", "PYTHONUNBUFFERED": "1", "PYTHONUTF8": "1"}
    kw = dict(cwd=str(HOME), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
              text=True, encoding="utf-8", errors="replace", bufsize=1, env=env)
    if IS_WIN:
        return subprocess.Popen(command, shell=True, creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0), **kw)
    return subprocess.Popen([SHELL, "-lc", command], start_new_session=True, **kw)

def run_command(command, timeout=120, stop=None):
    command = str(command or "").strip()
    if not command: return "لم يحدد أمر."
    blocked = command_guard(command)
    if blocked: return blocked
    try: timeout = max(1, min(int(timeout), COMMAND_TIMEOUT))
    except Exception: timeout = 120
    terminal_log("$ " + command)
    try:
        proc = spawn(command)
        bucket, done = [], threading.Event()
        threading.Thread(target=stream_process, args=(proc, bucket, done, "CMD"), daemon=True).start()
        t0, code = time.time(), None
        while True:
            code = proc.poll()
            if code is not None: break
            if stop is not None and stop.is_set():
                kill_proc(proc); code = -998; terminal_log("أوقفها المستخدم."); break
            if time.time() - t0 > timeout:
                kill_proc(proc); code = -999; terminal_log("انتهت المهلة وأُوقفت العملية."); break
            time.sleep(0.2)
        done.wait(3)
        out = "".join(bucket)[-MAX_OUTPUT:]
        terminal_log("انتهى الأمر: exit_code=%s" % code)
        hint = "\n(انتهت المهلة؛ استخدم <start> للعمليات الطويلة)" if code == -999 else ""
        return "exit_code=%s\n%s%s" % (code, out or "(لا يوجد إخراج)", hint)
    except Exception as e:
        return "فشل تشغيل الأمر: %s" % e

def start_background(command):
    command = str(command or "").strip()
    if not command: return "لم يحدد أمر."
    blocked = command_guard(command)
    if blocked: return blocked
    sid = uuid.uuid4().hex[:8]
    terminal_log("$ [BACKGROUND] " + command)
    proc = spawn(command)
    bucket, done = [], threading.Event()
    threading.Thread(target=stream_process, args=(proc, bucket, done, "BG:" + sid), daemon=True).start()
    with sessions_lock:
        sessions[sid] = {"proc": proc, "command": command, "started": time.time(), "bucket": bucket}
    return "بدأت العملية بالخلفية. session_id=%s\nاقرأ مخرجاتها بـ <logs> وأوقفها بـ <stop>." % sid

def session_logs(sid):
    with sessions_lock: item = sessions.get(str(sid))
    if not item: return "لم أجد جلسة بهذا المعرّف."
    st = item["proc"].poll()
    return "الحالة: %s\n%s" % ("تعمل" if st is None else "انتهت exit_code=%s" % st, "".join(item["bucket"])[-MAX_OUTPUT:] or "(لا إخراج)")

def stop_background(sid):
    with sessions_lock: item = sessions.get(str(sid))
    if not item: return "لم أجد جلسة بهذا المعرّف."
    if item["proc"].poll() is None:
        kill_proc(item["proc"]); terminal_log("تم إيقاف الجلسة " + str(sid))
        return "تم إيقاف الجلسة."
    return "العملية منتهية مسبقاً exit_code=%s" % item["proc"].returncode

# ---------------- الملفات ----------------
def list_dir(path=""):
    p = allowed_path(path or str(HOME))
    if not p.is_dir(): return "ليس مجلداً."
    rows = []
    for x in sorted(p.iterdir(), key=lambda z: z.name.lower())[:300]:
        try: size = x.stat().st_size if x.is_file() else 0
        except OSError: size = 0
        rows.append("%s %s%s" % ("[dir] " if x.is_dir() else "[file]", x.name, ("  (%d B)" % size) if x.is_file() else ""))
    return "\n".join(rows) or "(المجلد فارغ)"

def read_file(path):
    p = allowed_path(path)
    if not p.is_file(): return "الملف غير موجود أو ليس ملفاً."
    if p.stat().st_size > 1_500_000: return "الملف أكبر من 1.5MB."
    return p.read_text(encoding="utf-8", errors="replace")[:MAX_OUTPUT]

def write_file(path, content, append=False):
    p = allowed_path(path); data = str(content or "")
    if len(data.encode("utf-8")) > 3_000_000: raise ValueError("الملف أكبر من 3MB.")
    p.parent.mkdir(parents=True, exist_ok=True)
    if append:
        with p.open("a", encoding="utf-8") as f: f.write(data)
    else:
        tmp = p.with_name(p.name + ".obgtmp")
        tmp.write_text(data, encoding="utf-8"); os.replace(tmp, p)
    terminal_log("تم %s الملف: %s" % ("الإلحاق على" if append else "حفظ", p))
    return "تم الحفظ: %s (%d حرف)" % (p, len(data))

def edit_file(path, old, new, all_=False):
    p = allowed_path(path)
    if not p.is_file(): return "الملف غير موجود."
    s = p.read_text(encoding="utf-8", errors="replace"); old = str(old or "")
    n = s.count(old)
    if not old or n == 0: return "النص القديم غير موجود في الملف."
    if n > 1 and not all_: return "النص القديم موجود %d مرات؛ وسّع السياق أو أرسل all=true." % n
    p.write_text(s.replace(old, str(new or "")) if all_ else s.replace(old, str(new or ""), 1), encoding="utf-8")
    terminal_log("تم تعديل: " + str(p))
    return "تم التعديل (%d موضع)." % (n if all_ else 1)

def make_dir(path):
    p = allowed_path(path); p.mkdir(parents=True, exist_ok=True)
    return "تم إنشاء المجلد: %s" % p

def delete_file(path):
    p = allowed_path(path)
    if p.is_dir(): raise ValueError("الحذف للملفات فقط.")
    if not p.exists(): return "الملف غير موجود."
    p.unlink(); terminal_log("تم حذف: " + str(p))
    return "تم حذف: %s" % p

def move_file(src, dst):
    a, b = allowed_path(src), allowed_path(dst)
    if not a.exists(): return "المصدر غير موجود."
    b.parent.mkdir(parents=True, exist_ok=True); shutil.move(str(a), str(b))
    return "تم النقل إلى %s" % b

def copy_file(src, dst):
    a, b = allowed_path(src), allowed_path(dst)
    if not a.exists(): return "المصدر غير موجود."
    b.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(a, b, dirs_exist_ok=True) if a.is_dir() else shutil.copy2(a, b)
    return "تم النسخ إلى %s" % b

def grep_files(path, pattern):
    root = allowed_path(path or str(HOME)); rx = re.compile(str(pattern), re.I)
    out = []
    files = [root] if root.is_file() else root.rglob("*")
    for f in files:
        if len(out) >= 80: break
        if any(x in f.parts for x in (".git", "node_modules", "__pycache__", ".cache")): continue
        try:
            if not f.is_file() or f.stat().st_size > 800_000: continue
            for i, line in enumerate(f.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                if rx.search(line):
                    out.append("%s:%d: %s" % (f, i, line.strip()[:200]))
                    if len(out) >= 80: break
        except Exception: continue
    return "\n".join(out) or "لا نتائج."

# ---------------- النموذج ----------------
def ollama_base():
    u = urllib.parse.urlparse(API_URL)
    return "%s://%s" % (u.scheme or "http", u.netloc or "127.0.0.1:11434")

def ollama_alive():
    try:
        with urllib.request.urlopen(ollama_base() + "/api/tags", timeout=3) as r:
            return r.status == 200
    except Exception:
        return False

_ollama_lock = threading.Lock()

def ensure_ollama():
    """يشغّل خادم Ollama إن كان مطفياً (محلياً فقط)."""
    if ollama_alive(): return True
    if (urllib.parse.urlparse(API_URL).hostname or "127.0.0.1") not in ("127.0.0.1", "localhost", "::1"): return False
    exe = find_ollama()
    if not exe:
        terminal_log("Ollama غير مثبت. نفّذ: pkg install ollama")
        return False
    with _ollama_lock:
        if ollama_alive(): return True
        terminal_log("تشغيل Ollama...")
        try:
            env = {**os.environ}
            for k, v in (("OLLAMA_CONTEXT_LENGTH", "4096"), ("OLLAMA_NUM_PARALLEL", "1"),
                         ("OLLAMA_MAX_LOADED_MODELS", "1"), ("OLLAMA_KEEP_ALIVE", "5m")):
                env.setdefault(k, v)
            lf = open(str(WORK_DIR / "ollama.log"), "ab")
            subprocess.Popen([exe, "serve"], stdout=lf, stderr=lf, stdin=subprocess.DEVNULL, env=env, **({"creationflags": 0x08000000} if IS_WIN else {"start_new_session": True}))
        except Exception as e:
            terminal_log("تعذر تشغيل Ollama: %s" % e)
            return False
        for _ in range(80):
            if ollama_alive():
                terminal_log("Ollama شغال.")
                return True
            time.sleep(0.5)
    terminal_log("Ollama لم يبدأ؛ راجع %s" % (WORK_DIR / "ollama.log"))
    return False

def model_installed(name=None):
    name = name or MODEL
    try:
        with urllib.request.urlopen(ollama_base() + "/api/tags", timeout=10) as r:
            names = [m.get("name", "") for m in json.loads(r.read().decode("utf-8", "replace")).get("models", [])]
        return (name in names or (name + ":latest") in names), names
    except Exception:
        return False, []

TUNED = {}
_tune_lock = threading.Lock()

def is_local():
    return (urllib.parse.urlparse(API_URL).hostname or "") in ("127.0.0.1", "localhost", "::1")

def tuned_name(base):
    return "obg-" + re.sub(r"[^a-z0-9._-]+", "-", base.lower()).strip("-")[:60]

def ensure_tuned(base):
    """ينشئ نسخة مضبوطة من الموديل عبر Modelfile: سياق أكبر (يمنع قصّ التعليمات)، حرارة منخفضة، عقوبة تكرار."""
    if not TUNE or not is_local() or base.startswith("obg-"): return None
    if base in TUNED: return TUNED[base]
    with _tune_lock:
        if base in TUNED: return TUNED[base]
        exe = find_ollama()
        if not exe or not model_installed(base)[0]: return None  # لا نخزّن النتيجة لنعيد المحاولة لاحقاً
        name = tuned_name(base)
        if model_installed(name)[0]:
            TUNED[base] = name
            return name
        mf = WORK_DIR / ("Modelfile." + name)
        try:
            mf.write_text("FROM %s\nPARAMETER num_ctx %d\nPARAMETER temperature 0.4\nPARAMETER top_p 0.9\nPARAMETER repeat_penalty 1.15\nPARAMETER num_predict 1536\n" % (base, NUM_CTX), encoding="utf-8")
            terminal_log("ضبط الموديل (سياق %d، تكرار أقل)..." % NUM_CTX)
            r = subprocess.run([exe, "create", name, "-f", str(mf)], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300, stdin=subprocess.DEVNULL)
            if r.returncode == 0 and model_installed(name)[0]:
                TUNED[base] = name
                terminal_log("✅ تم ضبط الموديل: " + name)
                return name
            terminal_log("تعذر ضبط الموديل، سأستخدمه كما هو: " + (r.stderr or r.stdout)[-200:])
        except Exception as e:
            terminal_log("تعذر ضبط الموديل: %s" % e)
        TUNED[base] = None
        return None

def effective_model():
    return ensure_tuned(MODEL) or MODEL

def model_request(messages, stop=None, retries=API_RETRIES, temperature=None):
    if not API_URL or not MODEL:
        raise RuntimeError("اضبط رابط API واسم الموديل (والمفتاح) من ☰ ← إعدادات API.")
    params = {"model": effective_model(), "messages": messages, "temperature": TEMPERATURE if temperature is None else temperature, "max_tokens": MAX_TOKENS}
    if is_local(): params["stop"] = ["<|im_end|>", "<|im_start|>", "<|eot_id|>", "\nUser:", "\nHuman:"]
    if USE_REASONING: params["reasoning"] = {"enabled": True}
    headers = {"Content-Type": "application/json", "Accept": "application/json", "User-Agent": "OBG-AI-PRO/" + VERSION}
    if API_KEY: headers["Authorization"] = "Bearer " + API_KEY
    host = urllib.parse.urlparse(API_URL).hostname or "؟"
    last, timeouts = "unknown", 0
    for i in range(retries):
        if stop is not None and stop.is_set(): raise InterruptedError("stopped")
        try:
            payload = json.dumps(params, ensure_ascii=False).encode("utf-8")
            req = urllib.request.Request(API_URL, data=payload, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=REQ_TIMEOUT) as r:
                data = json.loads(r.read().decode("utf-8", "replace"))
            content = data["choices"][0]["message"].get("content")
            if isinstance(content, list):
                content = "\n".join(x.get("text", "") for x in content if isinstance(x, dict))
            text = str(content or "")
            if not text.strip():
                raise RuntimeError("الموديل رجع رداً فارغاً (غالباً موديل تفكير استنفد الحد). جرّب موديلاً أخف أو زد OBG_MAX_TOKENS.")
            return text
        except urllib.error.HTTPError as e:
            err = redact(e.read().decode("utf-8", "replace")[:500])
            last = "HTTP %s %s" % (e.code, err)
            if e.code == 400:
                changed = False
                for k in ("temperature", "max_tokens", "reasoning", "stop"):
                    if k in err.lower() and k in params:
                        del params[k]; changed = True
                if changed: continue
            if e.code not in (408, 409, 425, 429, 500, 502, 503, 504):
                hint = {401: " — المفتاح غير صالح أو ناقص، غيّره من ☰ ← إعدادات API.",
                        402: " — الرصيد لا يكفي عند هذا المزود. اشحنه أو بدّل المزود/الموديل، أو قلّل الحد بـ OBG_MAX_TOKENS=4096.",
                        403: " — الوصول مرفوض: اقرأ الرسالة أعلاه (قد يكون الموديل غير متاح في منطقتك أو المفتاح غلط).",
                        404: " — الموديل «%s» غير منزّل. نزّله من ☰ ← 🔑 إعدادات الموديل (زر التنزيل) أو بالأمر: ollama pull %s" % (MODEL, MODEL)}.get(e.code, "")
                raise RuntimeError("المزود (%s) أعاد %s%s" % (host, last, hint))
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError, IndexError, TypeError, AttributeError) as e:
            last = redact(e)
            if i == 0: ensure_ollama()
            if isinstance(e, TimeoutError) or "timed out" in str(e).lower():
                timeouts += 1
                if timeouts >= 2:
                    raise RuntimeError("انتهت مهلة الموديل مرتين (%d ثانية). غالباً بطيء أو مزدحم أو اسمه غير متاح لمفتاحك، جرّب موديلاً أسرع." % REQ_TIMEOUT)
        terminal_log("إعادة محاولة API (%d/%d): %s" % (i + 1, retries, last), echo=False)
        for _ in range(min(2 ** i * 2, 30) * 2):
            if stop is not None and stop.is_set(): raise InterruptedError("stopped")
            time.sleep(0.5)
    raise RuntimeError("تعذر الوصول إلى المزود (%s) بعد عدة محاولات: %s" % (host, last))

DEV_PROMPT = r"""
You are OBG, an autonomous assistant that works on __PLATFORM__. Talk to the user in simple Arabic. Be short.

HOW YOU ACT (very important):
You can only DO things by writing a tool tag. Commands written as plain text or inside ``` blocks are NOT executed. Write exactly ONE tool tag per reply, then STOP and wait for the result. Never write the result yourself and never guess it.

Tool tags (plain text inside, no JSON needed):
<run>shell command</run>                          run and wait for the output
<start>command</start>                            background process (servers)
<read>path</read>  <list>folder</list>  <mkdir>path</mkdir>  <delete>file</delete>
<write path="file.py">full file content</write>   create or overwrite a file
<append path="file.py">extra content</append>
<edit path="file.py"><old>exact old text</old><new>new text</new></edit>
<grep path="folder">regex</grep>
<search>web query</search>  <fetch>https://url</fetch>  <see>https://image-url</see>
<logs>SESSION_ID</logs>  <stop>SESSION_ID</stop>  <inspect></inspect>

RULES:
1. __PKG_RULE__ Commands cannot ask questions.
2. Never say something worked until a tool result proves it. If a step fails: read the error, then try a different way.
3. Small task (1-3 steps): do it directly. Big task (a project, many installs): first answer ONLY with a plan and stop:
<plan>{"title":"short title","steps":["step 1","step 2"]}</plan>
After the user approves, do the steps one by one.
4. When everything is finished, write a short Arabic summary and end with [DONE].

EXAMPLES
User: ما إصدار بايثون عندي؟
You: <run>python --version</run>
(tool result arrives)
You: الإصدار 3.12. [DONE]

User: سوي ملف hello.py يطبع مرحبا
You: <write path="hello.py">print("مرحبا")</write>
(tool result arrives)
You: <run>python hello.py</run>
(tool result arrives)
You: تم إنشاء الملف وشغّلته وطبع: مرحبا. [DONE]

Device info:
<env>__ENV__</env>
"""

CHAT_PROMPT = r"""
You are OBG, a helpful assistant. Reply in simple Arabic, short and natural.
You may use web tools by writing ONE tag and then stopping to wait for the result:
<search>query</search>   <fetch>https://url</fetch>   <see>https://image-url</see>
Use them only for current or unknown facts, or when the user gives a link. After the result, answer briefly and list the links you used.
Never invent facts: if you are not sure, say so. You cannot run commands in this mode; if the user needs that, tell him to switch to developer mode.
"""

PLAIN_PROMPT = r"""
You are OBG, a friendly assistant. Reply in the user's language (usually Arabic), natural and concise.
If you do not know something, say so honestly; never invent facts, names, links or numbers.
Do not output special tokens or tool tags.
"""

TOOL_NAMES = "search|fetch|see|download|inspect|run|start|logs|stop|list|read|write|append|edit|grep|move|copy|mkdir|delete"
TOOL_RE = re.compile(r"<(%s)((?:\s+[\w-]+\s*=\s*(?:\"[^\"]*\"|'[^']*'))*)\s*>(.*?)</\1\s*>" % TOOL_NAMES, re.S | re.I)
UNCLOSED_RE = re.compile(r"<(%s)((?:\s+[\w-]+\s*=\s*(?:\"[^\"]*\"|'[^']*'))*)\s*/?>(.*)$" % TOOL_NAMES, re.S | re.I)
ATTR_RE = re.compile(r"""([\w-]+)\s*=\s*(?:"([^"]*)"|'([^']*)')""")
WEB_TOOLS = {"search", "fetch", "see"}
DEV_TOOLS = set(TOOL_NAMES.split("|")) - WEB_TOOLS

PRIMARY_ARG = {"run": "cmd", "start": "cmd", "search": "query", "fetch": "url", "see": "url", "read": "path",
               "list": "path", "mkdir": "path", "delete": "path", "logs": "id", "stop": "id", "grep": "pattern"}
ALIASES = {
    "cmd": ("command", "cmd", "code", "script", "shell", "bash"), "query": ("q", "text", "search", "keywords"),
    "url": ("link", "uri", "href"), "path": ("file", "filename", "dir", "directory", "folder", "filepath"),
    "content": ("text", "data", "body", "code", "file_content"), "id": ("session_id", "session", "sid"),
    "pattern": ("regex", "query", "search"), "src": ("source", "from"), "dst": ("dest", "destination", "to"),
}
WANT = {"run": ["cmd"], "start": ["cmd"], "search": ["query"], "fetch": ["url"], "see": ["url"], "download": ["url", "path"],
        "read": ["path"], "list": ["path"], "mkdir": ["path"], "delete": ["path"], "write": ["path", "content"],
        "append": ["path", "content"], "edit": ["path"], "grep": ["path", "pattern"], "logs": ["id"], "stop": ["id"],
        "move": ["src", "dst"], "copy": ["src", "dst"]}

def _norm_args(name, a):
    """يصحّح أسماء المفاتيح التي يخطئ فيها الموديل الصغير (command→cmd، file→path ...)."""
    a = dict(a)
    for want in WANT.get(name, []):
        if want in a: continue
        for alias in ALIASES.get(want, ()):
            if alias in a and isinstance(a[alias], (str, int, float)):
                a[want] = a[alias]; break
    return a

def _args_from_tag(name, attrs, body):
    a = {k.lower(): (v1 or v2) for k, v1, v2 in ATTR_RE.findall(attrs or "")}
    body = (body or "").strip()
    body = re.sub(r"^```[A-Za-z]*[ \t]*\n?|\n?[ \t]*```$", "", body).strip()
    if body.startswith("{"):
        try:
            d = json.loads(body, strict=False)
            if isinstance(d, dict):
                if name in ("write", "append") and not ("content" in d or "path" in d):
                    d = None  # محتوى ملف JSON عادي وليس وسائط
                if d is not None:
                    a.update(d)
                    return a, None
        except Exception:
            if name in ("write", "append", "edit"):
                if not (name in ("write", "append") and a.get("path")):
                    return a, 'JSON غير صالح. اكتب المحتوى كنص خام: <write path="file">المحتوى</write>'
    if name == "edit":
        mo = re.search(r"<old>(.*?)</old>\s*<new>(.*?)</new>", body, re.S | re.I)
        if mo: a["old"], a["new"] = mo.group(1), mo.group(2)
    elif name in ("write", "append"):
        if body: a.setdefault("content", body)
    elif name in PRIMARY_ARG and body:
        a.setdefault(PRIMARY_ARG[name], body)
    return a, None

def _parse_xml_tools(text):
    out = []
    for m in TOOL_RE.finditer(text):
        name = m.group(1).lower()
        a, err = _args_from_tag(name, m.group(2), m.group(3))
        out.append((name, a, err))
    if not out:  # وسم بلا إغلاق (يحدث كثيراً مع الموديلات الصغيرة)
        m = UNCLOSED_RE.search(text)
        if m:
            name = m.group(1).lower()
            body = m.group(3)
            if name not in ("write", "append", "edit"):
                body = body.strip().split("\n")[0]
            a, err = _args_from_tag(name, m.group(2), body)
            out.append((name, a, err))
    return out

SPECIAL_RE = re.compile(r"<\|[^<>|]{0,60}\|>")

def _parse_alt_tools(text):
    """يفهم صيغ استدعاء الأدوات الأصلية لبعض الموديلات، مثل {"name":"search","args":{...}} أو رموز <|...|>."""
    out, seen = [], set()
    dec = json.JSONDecoder(strict=False)
    for m in re.finditer(r'\{\s*"name"\s*:\s*"(%s)"' % TOOL_NAMES, text, re.I):
        try:
            obj, _ = dec.raw_decode(text[m.start():])
        except Exception:
            continue
        args = obj.get("args", obj.get("arguments", obj.get("parameters", {})))
        if isinstance(args, str):
            try: args = json.loads(args)
            except Exception: args = {}
        if not isinstance(args, dict): continue
        key = (str(obj.get("name")).lower(), json.dumps(args, sort_keys=True, ensure_ascii=False))
        if key in seen: continue
        seen.add(key)
        out.append((key[0], args, None))
    return out

def parse_tools(text):
    calls = _parse_xml_tools(text) or _parse_alt_tools(text)
    return [(n, _norm_args(n, a), e) for n, a, e in calls]

def cut_after_first_call(text):
    """يحذف كل ما بعد أول أداة (الموديل الصغير يخترع نتائج الأدوات بعدها)."""
    m = TOOL_RE.search(text)
    return text[:m.end()] if m else text

SHELL_HINT_RE = re.compile(r"```(?:bash|sh|shell|termux|zsh|console)\b|^\s*\$\s+\S|^\s*(?:pkg|apt|apt-get|pip3?|python3?|git|cd|ls|mkdir|cat|curl|wget|nano|chmod|echo)\s+\S", re.M | re.I)

def looks_like_shell(text):
    return bool(SHELL_HINT_RE.search(SPECIAL_RE.sub("", text)))

def clean_reply(t):
    """ينظّف رد الموديل: رموز خاصة، تمثيل دور المستخدم، تكرار حلقي."""
    t = SPECIAL_RE.sub("", t)
    t = re.split(r"\n\s*(?:User|Human|المستخدم)\s*[:：]", t)[0]
    lines, out, run = t.split("\n"), [], 0
    for ln in lines:
        if out and ln.strip() and ln.strip() == out[-1].strip():
            run += 1
            if run >= 2: continue
        else:
            run = 0
        out.append(ln)
    t = "\n".join(out)
    if len(t) > 300:
        m = re.search(r"(.{20,200}?)(?:\s*\1){3,}", t, re.S)
        if m: t = t[:m.start()] + m.group(1)
    return t.strip() or "تم."


def execute_tool(name, a, stop):
    g = a.get
    t = {"search": lambda: search_web(g("query")), "fetch": lambda: fetch_page(g("url")), "see": lambda: see_image(g("url")),
         "download": lambda: download(g("url"), g("path")), "inspect": environment_report,
         "run": lambda: run_command(g("cmd"), g("timeout", 120), stop), "start": lambda: start_background(g("cmd")),
         "logs": lambda: session_logs(g("id")), "stop": lambda: stop_background(g("id")),
         "list": lambda: list_dir(g("path", "")), "read": lambda: read_file(g("path")),
         "write": lambda: write_file(g("path"), g("content")), "append": lambda: write_file(g("path"), g("content"), True),
         "edit": lambda: edit_file(g("path"), g("old"), g("new"), str(g("all", "")).lower() in ("1", "true", "yes")),
         "grep": lambda: grep_files(g("path", ""), g("pattern", "")), "move": lambda: move_file(g("src"), g("dst")),
         "copy": lambda: copy_file(g("src"), g("dst")), "mkdir": lambda: make_dir(g("path")),
         "delete": lambda: delete_file(g("path"))}
    return t[name]() if name in t else "أداة غير معروفة."

# ---------------- المحادثة ----------------
def normalize_history(raw):
    if not isinstance(raw, list): raise ValueError("سجل المحادثة غير صحيح.")
    res = []
    for x in raw[-30:]:
        if not isinstance(x, dict) or x.get("role") not in ("user", "assistant"): continue
        item = {"role": x["role"], "content": str(x.get("content", ""))[:20000]}
        if x["role"] == "user" and x.get("img"): item["img"] = x["img"]
        res.append(item)
    return res

def make_messages(history, developer, approved=False, web=True):
    if developer:
        prof = profile.get("description", "") if profile else "لم يكتمل وصف البيئة."
        det = (profile.get("detected", "") if profile else "")[:600]
        sp = DEV_PROMPT.replace("__PLATFORM__", platform_info()[0]).replace("__PKG_RULE__", platform_info()[1]).replace("__ENV__", (prof[:800] + "\n" + det).strip()) + "\n\ndeveloper_mode=True"
        if approved: sp += "\nThe user APPROVED the plan. Start now with ONE tool tag. Do not ask for a plan again."
    else:
        sp = CHAT_PROMPT if web else PLAIN_PROMPT
    if not web and developer: sp += "\nWeb tools are OFF: do not use search, fetch or see."
    msgs = [{"role": "system", "content": sp}]
    for i, item in enumerate(history):
        content = item["content"]; img = item.get("img", "") if i == len(history) - 1 else ""
        if img:
            if not isinstance(img, str) or not img.startswith("data:image/"): raise ValueError("صيغة الصورة غير صحيحة.")
            if len(img) > 10_500_000: raise ValueError("الصورة أكبر من الحد.")
            content = [{"type": "text", "text": content or "حلل الصورة."}, {"type": "image_url", "image_url": {"url": img}}]
        msgs.append({"role": item["role"], "content": content})
    return msgs

def compact(messages):
    total = sum(len(m["content"]) if isinstance(m["content"], str) else 500 for m in messages)
    if total <= CONTEXT_LIMIT: return
    for m in messages[1:-8]:
        if isinstance(m["content"], str) and len(m["content"]) > 1500:
            m["content"] = m["content"][:900] + "\n...[قُصّ للتوفير]...\n" + m["content"][-400:]

def job_event(job, text):
    text = redact(text)[:MAX_OUTPUT]
    with jobs_lock: job["events"].append(text)
    terminal_log(text, echo=False)

PLAN_RE = re.compile(r"<plan>\s*(.*?)\s*</plan>", re.S | re.I)

def parse_plan(text):
    m = PLAN_RE.search(text)
    if not m: return None
    raw = m.group(1).strip()
    try:
        d = json.loads(raw, strict=False)
        steps = [str(s)[:300] for s in (d.get("steps") or [])][:25]
        return {"title": str(d.get("title") or "خطة التنفيذ")[:150], "steps": steps or ["تنفيذ المهمة"]}
    except Exception:
        steps = [l.strip(" -•\t") for l in raw.splitlines() if l.strip()][:25]
        return {"title": "خطة التنفيذ", "steps": steps or ["تنفيذ المهمة"]}

def plan_text(plan):
    return "📋 %s\n\n%s" % (plan["title"], "\n".join("%d. %s" % (i + 1, s) for i, s in enumerate(plan["steps"])))

def process_chat(job, history, developer, web=True, approved=False):
    stop = job["stop"]
    allowed = (WEB_TOOLS if web else set()) | (DEV_TOOLS if developer else set())
    limit = MAX_STEPS if developer else 14
    messages = make_messages(history, developer, approved, web)
    nudges = used = fmt_nudges = 0
    pending = []
    for step in range(limit + 1):
        if stop.is_set(): return "أُوقفت المهمة بطلبك."
        compact(messages)
        answer = model_request(messages, stop, temperature=(TEMP_DEV if developer else TEMP_CHAT))
        plan = parse_plan(answer) if developer else None
        calls = parse_tools(answer)[:1] if allowed else []
        if calls: answer = cut_after_first_call(answer)
        if plan and not approved:
            job["plan"] = plan
            return plan_text(plan)
        if plan and approved and not calls:
            messages.append({"role": "assistant", "content": answer})
            messages.append({"role": "user", "content": "The user approved the plan. Start now with ONE tool tag."})
            continue
        if not calls:
            done = "[DONE]" in answer
            cleaned = SPECIAL_RE.sub("", PLAN_RE.sub("", TOOL_RE.sub("", answer))).replace("[DONE]", "").strip() or SPECIAL_RE.sub("", answer).strip() or "تم."
            if developer and not done and not plan and fmt_nudges < 2 and looks_like_shell(answer):
                fmt_nudges += 1
                messages.append({"role": "assistant", "content": answer})
                messages.append({"role": "user", "content": "You wrote commands as plain text, so NOTHING ran. Reply with ONE tool tag only, for example <run>ls</run>. No explanation."})
                continue
            if developer and used and not done and nudges < 2:
                nudges += 1
                messages.append({"role": "assistant", "content": answer})
                messages.append({"role": "user", "content": "If the task is finished and verified, write a short Arabic summary ending with [DONE]. Otherwise continue with ONE tool tag."})
                continue
            return clean_reply(cleaned)
        if step >= limit:
            if not developer:
                messages.append({"role": "assistant", "content": answer})
                messages.append({"role": "user", "content": "Stop using tools. Write your final answer in Arabic now, using what you have."})
                return TOOL_RE.sub("", model_request(messages, stop)).strip() or "تعذر إكمال الإجابة."
            return "وصلت لحد الخطوات (%d). أرسل «أكمل» لمتابعة الباقي." % limit
        messages.append({"role": "assistant", "content": answer})
        results = []
        for name, args, err in calls:
            if stop.is_set(): return "أُوقفت المهمة بطلبك."
            used += 1; job["step"] = used; job["current"] = name
            job_event(job, "▶ %s %s" % (name, json.dumps(args, ensure_ascii=False)[:300]))
            try:
                if err: res = "خطأ في الاستدعاء: " + err
                elif name not in allowed: res = "الأداة %s غير مفعّلة في هذا الوضع." % name
                else: res = execute_tool(name, args, stop)
            except Exception as e:
                res = "فشل تنفيذ الأداة: %s: %s" % (type(e).__name__, e)
            if name == "see" and str(res).startswith("data:image/"):
                pending.append(res); res = "تم تحميل الصورة وإرفاقها بالرسالة التالية."
            res = redact(res)[:MAX_OUTPUT]
            job_event(job, "◀ [%s]\n%s" % (name, res[:1500]))
            results.append("[%s]\n%s" % (name, res))
        tail = ("\n\nContinue with ONE tool tag. If the task is finished, give a short Arabic summary ending with [DONE]. Do not claim success without evidence." if developer
                else "\n\nIf this is enough, answer the user briefly in Arabic and list the links used. Otherwise use ONE more tool tag.")
        text = "TOOL RESULT (real output):\n\n" + "\n\n".join(results) + tail
        if pending:
            content = [{"type": "text", "text": text}] + [{"type": "image_url", "image_url": {"url": u}} for u in pending]
            pending = []
        else:
            content = text
        messages.append({"role": "user", "content": content})
    job["current"] = ""
    return "انتهت الخطوات."

def job_worker(job, history, developer, web, approved):
    try:
        if developer and not profile: save_profile("")
        with (task_lock if developer else contextlib.nullcontext()):
            job["status"] = "running"
            job["reply"] = process_chat(job, history, developer, web, approved)
    except InterruptedError:
        job["reply"] = "أُوقفت المهمة."
    except Exception as e:
        terminal_log("خطأ داخلي: %s" % e, echo=False)
        job["error"] = redact(e)
    finally:
        job["status"] = "done"; job["current"] = ""
        job["finished"] = time.time()

def cleanup_jobs():
    with jobs_lock:
        for k in [k for k, v in jobs.items() if v.get("finished") and time.time() - v["finished"] > 3600]:
            del jobs[k]

# ---------------- المسارات ----------------
@app.get("/")
def index():
    return Response(PAGE, mimetype="text/html")

@app.get("/api/health")
def health():
    return jsonify({"ok": True, "app": APP_NAME, "api_configured": bool(API_URL and MODEL), "version": VERSION, "model": MODEL,
                    "home": str(HOME), "workspace": str(WORK_DIR), "profile_saved": bool(profile)})

@app.post("/api/setup")
def setup():
    try:
        p = save_profile((request.get_json(silent=True) or {}).get("description", ""))
        return jsonify({"ok": True, "profile": p["description"], "detected": p["detected"][:7000]})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.get("/api/terminal")
def terminal():
    try: after = int(request.args.get("after", "0"))
    except ValueError: after = 0
    with log_lock: data = [x for x in terminal_lines if x["id"] > after][-300:]
    return jsonify({"lines": data, "last": terminal_seq})

@app.get("/api/sessions")
def get_sessions():
    with sessions_lock:
        rows = [{"id": k, "command": v["command"], "running": v["proc"].poll() is None} for k, v in sessions.items()]
    return jsonify({"sessions": rows})

@app.post("/api/chat")
def chat_api():
    body = request.get_json(silent=True) or {}
    try:
        history = normalize_history(body.get("history", []))
        developer = bool(body.get("developer", False)); web = bool(body.get("web", True))
        approved = bool(body.get("approved", False)) or bool(body.get("auto", False))
        if not history: return jsonify({"error": "اكتب رسالة أولاً."}), 400
        cleanup_jobs()
        jid = uuid.uuid4().hex[:10]
        job = {"id": jid, "status": "queued", "events": [], "reply": "", "error": "", "plan": None, "step": 0,
               "current": "", "mode": "dev" if developer else "chat", "task": history[-1]["content"][:80],
               "created": time.time(), "stop": threading.Event()}
        with jobs_lock: jobs[jid] = job
        threading.Thread(target=job_worker, args=(job, history, developer, web, approved), daemon=True).start()
        return jsonify({"job_id": jid})
    except Exception as e:
        return jsonify({"error": str(e)}), 400

@app.get("/api/job/<jid>")
def job_status(jid):
    with jobs_lock: job = jobs.get(jid)
    if not job: return jsonify({"error": "المهمة غير موجودة."}), 404
    try: after = int(request.args.get("after", "0"))
    except ValueError: after = 0
    with jobs_lock: ev = job["events"][after:]
    return jsonify({"status": job["status"], "events": ev, "next": after + len(ev), "reply": job["reply"],
                    "error": job["error"], "plan": job["plan"]})

@app.post("/api/stop")
def stop_job():
    with jobs_lock: job = jobs.get((request.get_json(silent=True) or {}).get("job_id", ""))
    if job: job["stop"].set()
    return jsonify({"ok": True})

@app.get("/api/status")
def status():
    now = time.time()
    with jobs_lock:
        active = [{"id": j["id"], "mode": j["mode"], "status": j["status"], "step": j["step"], "current": j["current"],
                   "task": j["task"], "age": int(now - j["created"])} for j in jobs.values() if j["status"] != "done"]
    with sessions_lock:
        ss = [{"id": k, "command": v["command"][:140], "running": v["proc"].poll() is None,
               "age": int(now - v["started"])} for k, v in sessions.items()]
    return jsonify({"api": bool(API_URL and MODEL), "model": MODEL, "active": active, "sessions": ss, "profile": bool(profile)})

def http_get_text(url, headers=None, timeout=20, limit=3_000_000):
    req = urllib.request.Request(url, headers={**UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read(limit).decode("utf-8", "replace")

def models_url(url):
    u = (url or "").strip().rstrip("/")
    for suf in ("/chat/completions", "/completions"):
        if u.endswith(suf): return u[: -len(suf)] + "/models"
    return u + "/models"

def ver_tuple(v):
    try: return tuple(int(x) for x in str(v).split("."))
    except Exception: return None

def update_check():
    raw = http_get_text(UPDATE_URL)
    m = re.search(r'^VERSION = "([^"]+)"', raw, re.M)
    remote = m.group(1) if m else None
    a, b = ver_tuple(remote), ver_tuple(VERSION)
    available = (a > b) if (a and b) else bool(remote and remote != VERSION)
    return {"local": VERSION, "remote": remote or "؟", "available": available}

def do_update():
    """يرجع (نجاح، رسالة، هل تغيّر الملف)."""
    me = Path(__file__).resolve()
    if (APP_DIR / ".git").exists() and shutil.which("git"):
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        r = subprocess.run(["git", "-C", str(APP_DIR), "pull", "--ff-only"], capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=120, stdin=subprocess.DEVNULL, env=env)
        out = (r.stdout + r.stderr).strip()
        if r.returncode != 0:
            return False, "فشل git pull (قد توجد تعديلات محلية أو المستودع خاص): " + out[-300:], False
        if "up to date" in out.lower() or "up-to-date" in out.lower():
            return True, "أنت على آخر نسخة.", False
        try:
            compile(me.read_text(encoding="utf-8"), str(me), "exec")
        except SyntaxError as e:
            subprocess.run(["git", "-C", str(APP_DIR), "reset", "--hard", "ORIG_HEAD"], capture_output=True, timeout=60)
            return False, "النسخة الجديدة فيها خطأ برمجي (%s) فتم الرجوع للنسخة السابقة." % e, False
        return True, "تم التحديث من GitHub. جاري إعادة التشغيل...", True
    raw = http_get_text(UPDATE_URL, limit=5_000_000)
    try:
        compile(raw, "update", "exec")
    except SyntaxError as e:
        return False, "الملف المنزَّل فيه خطأ برمجي (%s)؛ لم يُطبَّق." % e, False
    if "Flask(" not in raw or "VERSION" not in raw:
        return False, "الملف المنزَّل لا يشبه برنامج OBG؛ تأكد من رابط التحديث.", False
    if raw == me.read_text(encoding="utf-8", errors="replace"):
        return True, "أنت على آخر نسخة.", False
    shutil.copy2(str(me), str(me) + ".bak")
    tmp = me.with_name(me.name + ".new")
    tmp.write_text(raw, encoding="utf-8"); os.replace(str(tmp), str(me))
    return True, "تم تنزيل النسخة الجديدة (النسخة السابقة محفوظة بامتداد .bak). جاري إعادة التشغيل...", True

def restart_app():
    terminal_log("إعادة تشغيل البرنامج بعد التحديث...")
    try:
        if IS_WIN:  # os.execv على ويندوز لا يستبدل العملية فعلاً
            subprocess.Popen([sys.executable, os.path.abspath(sys.argv[0])] + sys.argv[1:])
            os._exit(0)
        os.execv(sys.executable, [sys.executable, os.path.abspath(sys.argv[0])] + sys.argv[1:])
    except Exception as e:
        terminal_log("تعذرت إعادة التشغيل تلقائياً: %s — شغّله يدوياً." % e)

@app.post("/api/models/pull")
def models_pull():
    name = str((request.get_json(silent=True) or {}).get("name", "")).strip()
    if not re.fullmatch(r"[A-Za-z0-9._:/-]{1,100}", name): return jsonify({"error": "اسم موديل غير صالح."}), 400
    if not ensure_ollama(): return jsonify({"error": "Ollama غير شغال أو غير مثبت (pkg install ollama)."}), 400
    return jsonify({"ok": True, "result": start_background("ollama pull " + name)})

@app.get("/api/config")
def config_get():
    return jsonify({"api_key_masked": mask_key(API_KEY), "api_url": API_URL, "model": MODEL,
                    "update_url": UPDATE_URL, "version": VERSION, "configured": bool(API_URL and MODEL)})

@app.post("/api/config")
def config_set():
    b = request.get_json(silent=True) or {}
    try:
        save_config(b.get("api_key"), b.get("api_url"), b.get("model"), b.get("update_url"))
        terminal_log("تم تحديث إعدادات API.")
        return jsonify({"ok": True, "api_key_masked": mask_key(API_KEY), "api_url": API_URL, "model": MODEL})
    except Exception as e:
        return jsonify({"error": redact(e)}), 400

@app.post("/api/config/models")
def config_models():
    b = request.get_json(silent=True) or {}
    url = str(b.get("api_url") or API_URL).strip()
    key = str(b.get("api_key") or API_KEY).strip()
    if not url.startswith(("https://", "http://")): return jsonify({"ok": False, "error": "اكتب رابط API أولاً."})
    try:
        raw = http_get_text(models_url(url), {"Authorization": "Bearer " + key} if key else {})
        d = json.loads(raw)
        items = d.get("data") if isinstance(d, dict) else d
        if not items and isinstance(d, dict): items = d.get("models")
        ids = sorted({str(x.get("id") or x.get("name")) for x in (items or []) if isinstance(x, dict) and (x.get("id") or x.get("name"))})
        return jsonify({"ok": True, "models": ids[:600]})
    except urllib.error.HTTPError as e:
        return jsonify({"ok": False, "error": "HTTP %s من المزود (تأكد من المفتاح؛ بعض المزودين لا يدعمون قائمة الموديلات)." % e.code})
    except Exception as e:
        return jsonify({"ok": False, "error": redact(e)})

@app.post("/api/config/test")
def config_test():
    try:
        out = model_request([{"role": "user", "content": "قل: تم"}], None, 3)
        return jsonify({"ok": True, "reply": out[:100]})
    except Exception as e:
        return jsonify({"ok": False, "error": redact(e)})

@app.get("/api/update/check")
def update_check_api():
    try:
        return jsonify(update_check())
    except Exception as e:
        return jsonify({"error": "تعذر فحص التحديث: " + redact(e)})

@app.post("/api/update")
def update_apply():
    with jobs_lock:
        busy = any(j["status"] != "done" for j in jobs.values())
    if busy:
        return jsonify({"ok": False, "message": "توجد مهمة تعمل الآن؛ أوقفها أو انتظر قبل التحديث."})
    try:
        ok, msg, changed = do_update()
    except Exception as e:
        return jsonify({"ok": False, "message": "فشل التحديث: " + redact(e)})
    if ok and changed:
        threading.Timer(1.5, restart_app).start()
    return jsonify({"ok": ok, "message": msg, "restarting": bool(ok and changed)})

@app.errorhandler(Exception)
def on_error(e):
    from werkzeug.exceptions import HTTPException
    if isinstance(e, HTTPException): return e
    terminal_log("خطأ داخلي: %s" % e, echo=False)
    return jsonify({"error": "خطأ داخلي: " + redact(e)}), 500

@app.get("/api/session/<sid>")
def session_log_api(sid):
    return jsonify({"log": session_logs(sid)})

@app.post("/api/session/<sid>/stop")
def session_stop_api(sid):
    return jsonify({"result": stop_background(sid)})

PAGE = r"""
<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><meta name="theme-color" content="#17191d"><title>OBG AI LOCAL</title>
<style>
*{box-sizing:border-box}html,body{margin:0}body{background:#202226;color:#eee;font-family:Arial,Tahoma,sans-serif;height:100dvh;overflow:hidden}.app{height:100%;display:flex;flex-direction:column}
.top{height:56px;flex:0 0 56px;display:flex;align-items:center;justify-content:space-between;padding:0 12px;border-bottom:1px solid #393d44;background:#1a1d21}.topgroup{display:flex;align-items:center;gap:9px}
.circle{position:relative;border:0;border-radius:12px;background:#484e57;color:#fff;width:40px;height:40px;cursor:pointer;font-size:18px}.badge{position:absolute;top:-5px;left:-5px;min-width:18px;height:18px;border-radius:9px;background:#e67e22;color:#fff;font-size:11px;display:grid;place-items:center;padding:0 4px}
.seg{display:flex;background:#12151a;border:1px solid #444a52;border-radius:12px;padding:3px}.seg button{background:transparent;border:0;color:#aab;padding:7px 12px;border-radius:9px;cursor:pointer;font-size:14px}.seg button.on{background:#16865b;color:#fff}
.muted{font-size:12px;color:#9ba2ad;line-height:1.8}.chat{flex:1;overflow:auto;padding:20px 12px}
.msg{max-width:900px;margin:0 auto 22px;display:flex;gap:12px;line-height:1.8;white-space:pre-wrap;overflow-wrap:anywhere}.avatar{width:32px;height:32px;flex:0 0 32px;border-radius:50%;display:grid;place-items:center;background:#176b50;font-size:10px;font-weight:bold}.user .avatar{background:#66508c}.body{flex:1;min-width:0}.body a{color:#7fd4ff}.body img{max-width:100%;max-height:280px;border-radius:12px;display:block;margin-top:8px}
.prog .avatar{background:#3b4149}.prog .body{font:12px/1.6 monospace;direction:ltr;text-align:left;color:#9fd9b8;background:#14181d;border-radius:10px;padding:8px 10px;max-height:200px;overflow:auto}
.plan{background:#1b2a24;border:1px solid #2c6e53;border-radius:14px;padding:14px}.plan .pt{font-weight:bold;font-size:16px;margin-bottom:6px}.plan ol{margin:6px 0 10px;padding-right:22px}.plan li{margin-bottom:4px}
.pbar{display:flex;gap:8px;flex-wrap:wrap;margin-top:10px}.pbar button{border:0;border-radius:10px;padding:10px 14px;font-weight:bold;cursor:pointer;color:#fff}.pok{background:#16865b}.pedit{background:#4a5360}.pno{background:#7a2e2e}.pbar button:disabled{opacity:.4}
.termwrap{border-top:1px solid #3b4149;background:#101419;max-height:170px;display:flex;flex-direction:column}.termhead{display:flex;justify-content:space-between;padding:6px 12px;color:#8fe0b4;font-size:12px}.terminal{overflow:auto;padding:6px 12px;color:#b8e8c9;font:12px/1.55 monospace;white-space:pre-wrap;direction:ltr;text-align:left;min-height:40px}
.smallbtn{background:#262a30;border:1px solid #444a52;color:#eee;border-radius:10px;padding:6px 10px;cursor:pointer}
.composearea{padding:9px 12px 13px}.compose{max-width:900px;margin:auto;display:flex;gap:8px;align-items:flex-end;background:#30343a;border:1px solid #50565f;border-radius:17px;padding:9px}.compose textarea{flex:1;min-width:0;background:transparent;color:#fff;border:0;outline:0;resize:none;max-height:130px;min-height:28px;font:16px Arial;line-height:1.5}.send{background:#eee;color:#111;font-size:20px;font-weight:bold}.send.stop{background:#c0392b;color:#fff}.hint{text-align:center;color:#9ba0a9;font-size:11px;margin-top:7px}
.back{position:fixed;inset:0;background:#0009;z-index:8}.panel{position:fixed;top:0;bottom:0;right:0;width:min(370px,90vw);background:#171a1f;border-left:1px solid #3b4149;z-index:9;transform:translateX(110%);transition:transform .25s;overflow:auto;padding:14px}.panel.open{transform:none}
.ph{display:flex;justify-content:space-between;align-items:center;font-size:18px;margin-bottom:12px}.ps{background:#20242a;border:1px solid #343a42;border-radius:14px;padding:12px;margin-bottom:12px}.ps h4{margin:0 0 10px;color:#8fe0b4;font-size:14px}
.sw{display:flex;justify-content:space-between;align-items:center;gap:10px;padding:8px 0;font-size:14px;line-height:1.5}.sw input{width:22px;height:22px;accent-color:#16865b;flex:0 0 22px}
.chips{display:flex;flex-wrap:wrap;gap:6px;margin-top:6px}.chip{font-size:12px;padding:5px 10px;border-radius:20px;background:#2b3038;color:#778}.chip.on{background:#124b35;color:#b7f8d8}
.item{background:#14171c;border-radius:10px;padding:9px 10px;margin-bottom:8px;font-size:13px;line-height:1.6}.item small{display:block;color:#9ba2ad}.item .row{display:flex;gap:6px;margin-top:6px}.item button{background:#333a42;border:0;color:#fff;border-radius:8px;padding:6px 10px;cursor:pointer;font-size:12px}.item button.red{background:#7a2e2e}
.logbox{background:#0c0f13;color:#b8e8c9;font:11px/1.5 monospace;direction:ltr;text-align:left;white-space:pre-wrap;max-height:200px;overflow:auto;border-radius:10px;padding:8px;margin:8px 0 0}
.wide{width:100%;margin-bottom:8px;background:#262a30;border:1px solid #444a52;color:#eee;border-radius:10px;padding:11px;cursor:pointer}
.setup{position:fixed;inset:0;background:#000b;display:flex;align-items:center;justify-content:center;padding:18px;z-index:20}.setupcard{width:min(560px,100%);background:#20242a;border:1px solid #4b535e;border-radius:18px;padding:20px}.setupcard h2{margin:0 0 8px}.setupcard p{color:#b5bdc8;font-size:13px;line-height:1.7}.setupcard textarea{width:100%;min-height:110px;background:#12161b;border:1px solid #4b535e;border-radius:12px;padding:12px;color:white;font:15px Arial;resize:vertical}.setupcard button{margin-top:10px;background:#16865b;color:white;border:0;border-radius:10px;padding:12px 18px;width:100%;font-weight:bold}.setupcard button.skip{background:#333a42}.setupcard input{width:100%;background:#12161b;border:1px solid #4b535e;border-radius:12px;padding:12px;color:#fff;font:15px Arial;margin-bottom:8px}.lbl{display:block;font-size:13px;color:#b5bdc8;margin:6px 0 4px}.presets button{width:auto;margin:6px 6px 0 0;padding:8px 12px;font-size:13px}.setupcard hr{border:0;border-top:1px solid #3b4149;margin:14px 0}.setupcard h3{margin:6px 0}.hidden{display:none!important}
</style></head><body>
<div class="app">
<header class="top"><div class="topgroup"><button class="circle" id="menubtn" onclick="openPanel()">☰<span id="badge" class="badge hidden"></span></button><b>OBG AI LOCAL</b></div>
<div class="topgroup"><span id="status" class="muted">جاهز</span><div class="seg"><button id="m0" class="on" onclick="setMode(false)">عادي</button><button id="m1" onclick="setMode(true)">مطوّر</button></div></div></header>
<section id="chat" class="chat"><div class="msg assistant"><div class="avatar">OBG</div><div class="body">أهلاً بك 👋 اكتب لي أي شي وأرد عليك مباشرة، والموديل يعمل على جوالك بدون إنترنت. فعّل «الويب» من القائمة ☰ إذا تبغاني أبحث في الإنترنت، أو «مطوّر» لتنفيذ الأوامر داخل Termux.</div></div></section>
<section id="termwrap" class="termwrap hidden"><div class="termhead"><span>● طرفية Termux المباشرة</span><button class="smallbtn" onclick="clearTerminal()">مسح</button></div><div id="terminal" class="terminal">بانتظار أوامر OBG...</div></section>
<div class="composearea"><form id="form" class="compose"><input type="file" id="image" accept="image/*" hidden><button class="circle" type="button" onclick="document.getElementById('image').click()">＋</button><textarea id="input" rows="1" placeholder="اكتب رسالتك..."></textarea><button class="circle send" id="send" type="submit">↑</button></form><div class="hint" id="hint"></div></div>
</div>
<div id="back" class="back hidden" onclick="closePanel()"></div>
<aside id="panel" class="panel">
<div class="ph"><b>لوحة التحكم</b><button class="smallbtn" onclick="closePanel()">✕</button></div>
<div class="ps"><h4>الأدوات والإضافات</h4>
<label class="sw"><span>🌐 الويب: بحث وفتح مواقع وصور</span><input type="checkbox" id="swWeb" onchange="web=this.checked;renderCaps()"></label>
<label class="sw"><span>⚙️ وضع المطوّر: أوامر وملفات في Termux</span><input type="checkbox" id="swDev" onchange="setMode(this.checked)"></label>
<label class="sw"><span>⏩ تنفيذ الخطط تلقائياً بدون سؤالي</span><input type="checkbox" id="swAuto" onchange="auto=this.checked;renderCaps()"></label>
<div id="caps" class="chips"></div></div>
<div class="ps"><h4>يعمل الآن</h4><div id="active"></div></div>
<div class="ps"><h4>عمليات الخلفية</h4><div id="sess"></div><pre id="logbox" class="logbox hidden"></pre></div>
<div class="ps"><button class="wide" onclick="newChat();closePanel()">＋ محادثة جديدة</button><button class="wide" onclick="openCfg()">🔑 إعدادات API (المفتاح والموديل)</button><button class="wide" onclick="document.getElementById('setup').classList.remove('hidden');closePanel()">تعديل وصف البيئة</button><div class="muted" id="info"></div></div>
</aside>
<div id="cfg" class="setup hidden"><div class="setupcard" style="max-height:92vh;overflow:auto"><h2>إعدادات الموديل</h2><p>أدخل رابط API والمفتاح واسم الموديل من أي مزود يدعم صيغة chat/completions.</p>
<div class="presets"><span class="muted">قوالب للرابط:</span><br><button class="skip" onclick="preset('openrouter')">OpenRouter</button><button class="skip" onclick="preset('nvidia')">NVIDIA</button><button class="skip" onclick="preset('groq')">Groq</button><button class="skip" onclick="preset('dolphin')">Dolphin</button><button class="skip" onclick="preset('ollama')">Ollama</button></div>
<label class="lbl">رابط API (ينتهي غالباً بـ /chat/completions)</label><input id="cfgurl" dir="ltr" placeholder="https://.../v1/chat/completions">
<label class="lbl">المفتاح <span id="cfgmask" class="muted"></span></label><input id="cfgkey" type="password" autocomplete="off" placeholder="اتركه فارغاً للإبقاء على الحالي">
<label class="lbl">اسم الموديل</label><input id="cfgmodel" dir="ltr" list="mlist" placeholder="اكتبه أو اضغط جلب الموديلات"><datalist id="mlist"></datalist>
<button class="skip" onclick="fetchModels()">📋 جلب الموديلات المنزّلة</button><button class="skip" onclick="pullModel()">⬇️ تنزيل الموديل المكتوب أعلاه (Ollama)</button>
<button onclick="saveCfg()">حفظ</button><button class="skip" onclick="testCfg()">حفظ + اختبار الاتصال</button>
<div id="cfgstatus" class="muted"></div><hr>
<h3>التحديث من GitHub</h3><div class="muted" id="verinfo"></div>
<label class="lbl">رابط ملف التحديث (raw)</label><input id="cfgupd" dir="ltr">
<button class="skip" onclick="checkUpdate()">🔎 تحقق من التحديث</button><button class="skip" onclick="doUpdate()">⬇️ حدّث الآن وأعد التشغيل</button>
<button class="skip" onclick="closeCfg()">إغلاق</button></div></div>
<div id="setup" class="setup hidden"><div class="setupcard"><h2>تهيئة بيئة العمل</h2><p>اكتب تفاصيل بيئتك (الجهاز، الأدوات، مجلد العمل) ليختار OBG الأوامر المناسبة. سيجري فحصاً تلقائياً أيضاً.</p><textarea id="description" placeholder="اكتب بيئة عملي هنا..."></textarea><button onclick="saveSetup()">حفظ وفحص البيئة</button><button class="skip" onclick="saveSetup(true)">تخطي</button><div id="setupstatus" class="muted"></div></div></div>
<script>
let history=[],developer=false,web=false,auto=false,busy=false,pendingImage='',lastLine=0,job=null,panelOpen=false;
const $=x=>document.getElementById(x),sleep=ms=>new Promise(r=>setTimeout(r,ms));
const JH={'Content-Type':'application/json'};
function el(t,c,x){const e=document.createElement(t);if(c)e.className=c;if(x!==undefined)e.textContent=x;return e}
function linkify(box,text){box.textContent='';const re=/(https?:\/\/[^\s)<>"']+)/g;let last=0,m;while((m=re.exec(text))){box.append(text.slice(last,m.index));const a=el('a','',m[1]);a.href=m[1];a.target='_blank';a.rel='noopener noreferrer';box.append(a);last=m.index+m[1].length}box.append(text.slice(last))}
function scrollDown(){$('chat').scrollTop=$('chat').scrollHeight}
function add(role,text,img){const row=el('div','msg '+role);row.append(el('div','avatar',role==='user'?'أنت':'OBG'));const b=el('div','body');if(role==='assistant')linkify(b,text);else b.textContent=text;if(img){const im=el('img');im.src=img;b.append(im)}row.append(b);$('chat').append(row);scrollDown();return b}
function addProg(){const row=el('div','msg prog');row.append(el('div','avatar','⚙'));const b=el('div','body');row.append(b);$('chat').append(row);return b}
function addPlan(plan){const row=el('div','msg assistant');row.append(el('div','avatar','OBG'));const b=el('div','body plan');b.append(el('div','pt','📋 '+plan.title));const ol=el('ol');plan.steps.forEach(s=>ol.append(el('li','',s)));b.append(ol);b.append(el('div','muted','لن أبدأ التنفيذ إلا بعد موافقتك.'));
const bar=el('div','pbar'),ok=el('button','pok','✅ موافق، ابدأ'),ed=el('button','pedit','✏️ عدّل الخطة'),no=el('button','pno','✖ إلغاء');const lock=()=>{ok.disabled=true;no.disabled=true};
ok.onclick=()=>{if(busy)return;lock();add('user','✅ موافق، ابدأ');send('موافق، ابدأ التنفيذ حسب الخطة وأكمل حتى النهاية.','',true)};
ed.onclick=()=>{$('input').value='عدّل الخطة: ';$('input').focus()};
no.onclick=()=>{lock();add('assistant','تم إلغاء الخطة.')};
bar.append(ok,ed,no);b.append(bar);row.append(b);$('chat').append(row);scrollDown()}
function renderCaps(){const c=$('caps');c.textContent='';[['بحث ويب',web],['فتح صفحات',web],['رؤية صور',web],['أوامر Termux',developer],['ملفات ومشاريع',developer],['خطط بموافقتي',developer&&!auto]].forEach(x=>c.append(el('span','chip'+(x[1]?' on':''),x[0])))}
function setMode(d,silent){developer=!!d;$('m0').classList.toggle('on',!developer);$('m1').classList.toggle('on',developer);$('swDev').checked=developer;$('termwrap').classList.toggle('hidden',!developer);
$('hint').textContent=developer?'وضع المطوّر: للمهام الثقيلة يعرض خطة وينتظر موافقتك ثم ينفّذ ويكمل. زر ■ للإيقاف.':'الوضع العادي: محادثة طبيعية مع الموديل المحلي (فعّل الويب من ☰ للبحث).';renderCaps();if(!silent)add('assistant',developer?'تم تفعيل وضع المطوّر: تنفيذ أوامر وإنشاء ملفات داخل Termux.':'رجعت للوضع العادي: محادثة وبحث وفتح مواقع.')}
function newChat(){history=[];$('chat').textContent='';add('assistant','محادثة جديدة. اكتب المطلوب.')}
function appendTerminal(lines){for(const x of lines){lastLine=Math.max(lastLine,x.id);$('terminal').textContent+='\n['+x.time+'] '+x.text}let t=$('terminal').textContent;if(t.length>30000)$('terminal').textContent=t.slice(-20000);$('terminal').scrollTop=$('terminal').scrollHeight}
async function pollTerminal(){if(!developer)return;try{let r=await fetch('/api/terminal?after='+lastLine);let d=await r.json();appendTerminal(d.lines||[])}catch(e){}}
function clearTerminal(){$('terminal').textContent=''}
function fmt(s){return s<60?s+'ث':Math.floor(s/60)+'د'}
function renderPanel(d){const a=$('active');a.textContent='';if(!d.active.length)a.append(el('div','muted','لا شيء يعمل الآن.'));d.active.forEach(j=>{const it=el('div','item');it.append(el('b','',j.task||'مهمة'));it.append(el('small','',(j.mode==='dev'?'مطوّر':'عادي')+' · '+(j.status==='queued'?'بالانتظار':'خطوة '+j.step+(j.current?' · '+j.current:''))+' · '+fmt(j.age)));const row=el('div','row');const b=el('button','red','إيقاف');b.onclick=async()=>{await fetch('/api/stop',{method:'POST',headers:JH,body:JSON.stringify({job_id:j.id})});refreshPanel()};row.append(b);it.append(row);a.append(it)});
const s=$('sess');s.textContent='';if(!d.sessions.length)s.append(el('div','muted','لا توجد عمليات خلفية.'));d.sessions.forEach(x=>{const it=el('div','item');it.append(el('b','',x.id+' · '+(x.running?'تعمل':'متوقفة')));it.append(el('small','',x.command+' · '+fmt(x.age)));const row=el('div','row');const l=el('button','','السجل');l.onclick=async()=>{let r=await fetch('/api/session/'+x.id);let q=await r.json();$('logbox').textContent=q.log;$('logbox').classList.remove('hidden')};row.append(l);if(x.running){const st=el('button','red','إيقاف');st.onclick=async()=>{await fetch('/api/session/'+x.id+'/stop',{method:'POST'});refreshPanel()};row.append(st)}it.append(row);s.append(it)});
$('info').textContent='النموذج: '+d.model+' · API: '+(d.api?'مضبوط':'غير مضبوط')}
async function refreshPanel(){try{let r=await fetch('/api/status');let d=await r.json();const n=d.active.length+d.sessions.filter(x=>x.running).length;$('badge').textContent=n;$('badge').classList.toggle('hidden',!n);if(panelOpen)renderPanel(d)}catch(e){}}
function openPanel(){panelOpen=true;$('panel').classList.add('open');$('back').classList.remove('hidden');refreshPanel()}
function closePanel(){panelOpen=false;$('panel').classList.remove('open');$('back').classList.add('hidden')}
async function saveSetup(skip){let description=skip?'':$('description').value.trim();$('setupstatus').textContent='يجري الفحص...';try{let r=await fetch('/api/setup',{method:'POST',headers:JH,body:JSON.stringify({description})});let d=await r.json();$('setup').classList.add('hidden');if(d.detected)add('assistant','تم الحفظ. تقرير الفحص:\n'+d.detected.slice(0,1200))}catch(e){$('setupstatus').textContent='تعذر الحفظ: '+e.message}}
$('image').addEventListener('change',e=>{let f=e.target.files&&e.target.files[0];if(!f)return;if(f.size>7*1024*1024){alert('الصورة أكبر من 7MB');return}let rd=new FileReader();rd.onload=()=>pendingImage=rd.result;rd.readAsDataURL(f)});
function setBusy(b){busy=b;$('send').textContent=b?'■':'↑';$('send').classList.toggle('stop',b);$('status').textContent=b?'يعمل...':'جاهز'}
async function waitJob(id){let next=0,prog=null,fails=0;while(true){try{let r=await fetch('/api/job/'+id+'?after='+next);let d=await r.json();fails=0;if(d.events&&d.events.length){if(!prog)prog=addProg();prog.textContent+=d.events.join('\n')+'\n';prog.scrollTop=prog.scrollHeight;scrollDown()}next=d.next||next;$('status').textContent=d.status==='queued'?'بالانتظار...':'يعمل...';if(d.status==='done')return d}catch(e){if(++fails>120)return{error:'انقطع الاتصال بالخادم.'}}await sleep(1000)}}
async function send(text,img,approved){if(busy)return;history.forEach(h=>{h.img=''});history.push({role:'user',content:text,img:img||''});setBusy(true);
try{let r=await fetch('/api/chat',{method:'POST',headers:JH,body:JSON.stringify({history,developer,web,auto,approved:!!approved})});let d=await r.json();if(!r.ok)throw Error(d.error||'فشل الطلب');job=d.job_id;let res=await waitJob(job);if(res.error)throw Error(res.error);let reply=res.reply||'لم يصل رد.';history.push({role:'assistant',content:reply});if(res.plan)addPlan(res.plan);else add('assistant',reply)}catch(err){add('assistant','حدث خطأ: '+err.message)}finally{job=null;setBusy(false);$('input').focus();refreshPanel()}}
$('form').addEventListener('submit',e=>{e.preventDefault();if(busy){if(job)fetch('/api/stop',{method:'POST',headers:JH,body:JSON.stringify({job_id:job})});return}let text=$('input').value.trim(),img=pendingImage;if(!text&&!img)return;pendingImage='';$('image').value='';$('input').value='';add('user',text||'حلل الصورة',img);send(text||'حلل الصورة المرفقة.',img,false)});
$('input').addEventListener('keydown',e=>{if(e.key==='Enter'&&!e.shiftKey){e.preventDefault();$('form').requestSubmit()}});
function preset(k){const u={openrouter:'https://openrouter.ai/api/v1/chat/completions',nvidia:'https://integrate.api.nvidia.com/v1/chat/completions',groq:'https://api.groq.com/openai/v1/chat/completions',dolphin:'https://api.dolphinllm.com/v1/chat/completions',ollama:'http://127.0.0.1:11434/v1/chat/completions'};$('cfgurl').value=u[k]||''}
async function openCfg(){closePanel();$('cfgstatus').textContent='';try{let r=await fetch('/api/config');let d=await r.json();$('cfgurl').value=d.api_url||'';$('cfgmodel').value=d.model||'';$('cfgupd').value=d.update_url||'';$('cfgkey').value='';$('cfgmask').textContent='(الحالي: '+d.api_key_masked+')';$('verinfo').textContent='الإصدار الحالي: '+d.version}catch(e){$('cfgstatus').textContent='تعذر قراءة الإعدادات'}$('cfg').classList.remove('hidden')}
function closeCfg(){$('cfg').classList.add('hidden')}
async function saveCfg(){$('cfgstatus').textContent='يحفظ...';try{let r=await fetch('/api/config',{method:'POST',headers:JH,body:JSON.stringify({api_key:$('cfgkey').value.trim(),api_url:$('cfgurl').value.trim(),model:$('cfgmodel').value.trim(),update_url:$('cfgupd').value.trim()})});let d=await r.json();if(!r.ok)throw Error(d.error||'فشل الحفظ');$('cfgkey').value='';$('cfgmask').textContent='(الحالي: '+d.api_key_masked+')';$('cfgstatus').textContent='✅ تم الحفظ.';refreshPanel();return true}catch(e){$('cfgstatus').textContent='❌ '+e.message;return false}}
async function testCfg(){if(!(await saveCfg()))return;$('cfgstatus').textContent='يختبر الاتصال...';try{let r=await fetch('/api/config/test',{method:'POST'});let d=await r.json();$('cfgstatus').textContent=d.ok?'✅ يعمل. رد الموديل: '+d.reply:'❌ '+d.error}catch(e){$('cfgstatus').textContent='❌ '+e.message}}
async function fetchModels(){$('cfgstatus').textContent='يجلب الموديلات...';try{let r=await fetch('/api/config/models',{method:'POST',headers:JH,body:JSON.stringify({api_url:$('cfgurl').value.trim(),api_key:$('cfgkey').value.trim()})});let d=await r.json();if(!d.ok)throw Error(d.error);let dl=$('mlist');dl.textContent='';d.models.forEach(n=>{let o=document.createElement('option');o.value=n;dl.append(o)});$('cfgstatus').textContent='✅ '+d.models.length+' موديل. اضغط على خانة الموديل لتختار (أو اكتب للبحث).'}catch(e){$('cfgstatus').textContent='❌ '+e.message}}
async function pullModel(){let name=$('cfgmodel').value.trim();if(!name){$('cfgstatus').textContent='اكتب اسم الموديل أولاً.';return}$('cfgstatus').textContent='يبدأ التنزيل...';try{let r=await fetch('/api/models/pull',{method:'POST',headers:JH,body:JSON.stringify({name})});let d=await r.json();$('cfgstatus').textContent=r.ok?'⬇️ بدأ التنزيل في الخلفية. تابعه من ☰ ← عمليات الخلفية ← السجل، وبعد ما ينتهي اضغط حفظ.':'❌ '+d.error}catch(e){$('cfgstatus').textContent='❌ '+e.message}}
async function checkUpdate(){$('cfgstatus').textContent='يتحقق...';try{let r=await fetch('/api/update/check');let d=await r.json();$('cfgstatus').textContent=d.error?('❌ '+d.error):(d.available?'🔔 يوجد تحديث: '+d.remote+' (الحالي '+d.local+')':'✅ أنت على آخر إصدار ('+d.local+')')}catch(e){$('cfgstatus').textContent='❌ '+e.message}}
async function doUpdate(){if(busy){$('cfgstatus').textContent='انتظر انتهاء المهمة الحالية أولاً.';return}$('cfgstatus').textContent='يحدّث...';try{let r=await fetch('/api/update',{method:'POST'});let d=await r.json();$('cfgstatus').textContent=(d.ok?'✅ ':'❌ ')+d.message;if(d.restarting){for(let i=0;i<40;i++){await sleep(1000);try{let h=await fetch('/api/health');if(h.ok){location.reload();return}}catch(e){}}}}catch(e){$('cfgstatus').textContent='❌ '+e.message}}
async function init(){setMode(false,true);try{let r=await fetch('/api/health');let d=await r.json();if(!d.api_configured){openCfg()}}catch(e){}refreshPanel()}init();setInterval(pollTerminal,900);setInterval(refreshPanel,3000);
</script></body></html>
"""

def model_looks_corrupt(msg):
    low = str(msg).lower()
    if "memory" in low: return False
    return any(k in low for k in ("unexpected eof", "invalid file", "error loading model", "failed to load", "llama runner process",
                                  "corrupt", "unable to load model", "model failed to load", "http 500"))

def repair_model(exe):
    """يحذف الموديل التالف (مثلاً بعد انقطاع الكهرباء أثناء التنزيل) ويعيد تنزيله وضبطه."""
    terminal_log("🛠️ إصلاح الموديل: حذف النسخة التالفة وإعادة تنزيلها...")
    for n in (tuned_name(MODEL), MODEL):
        sh([exe, "rm", n])
    TUNED.pop(MODEL, None)
    ok = False
    for attempt in range(1, 5):
        sh([exe, "pull", MODEL])
        ok = model_installed()[0]
        if ok: break
        terminal_log("لم يكتمل التنزيل (محاولة %d/4)..." % attempt)
        time.sleep(3)
    if ok:
        ensure_tuned(MODEL)
        terminal_log("✅ تم إصلاح الموديل.")
    else:
        terminal_log("❌ تعذر إصلاح الموديل. تأكد من الإنترنت ثم شغّل: python obg_local.py --repair")
    return ok

def sh(cmd):
    terminal_log("$ " + " ".join(cmd))
    try:
        return subprocess.run(cmd, stdin=subprocess.DEVNULL).returncode
    except Exception as e:
        terminal_log("فشل التنفيذ: %s" % e)
        return 1

def bootstrap(repair=False):
    """تحديث الحزم، تثبيت Ollama، تنزيل الموديل، اختباره. يعيد True إذا كل شي جاهز."""
    if os.environ.get("OBG_SKIP_BOOT") == "1": return True
    if (urllib.parse.urlparse(API_URL).hostname or "") not in ("127.0.0.1", "localhost", "::1"):
        terminal_log("الرابط ليس محلياً؛ تخطي تحضير Ollama.")
        return True
    termux = "com.termux" in os.environ.get("PREFIX", "") or Path("/data/data/com.termux").exists()
    marker = WORK_DIR / ".pkg_updated"
    stale = (not marker.exists()) or (time.time() - marker.stat().st_mtime > 86400)
    if termux and (stale or os.environ.get("OBG_FORCE_UPDATE") == "1"):
        terminal_log("1/6 تحديث حزم Termux (مرة كل 24 ساعة)...")
        sh(["pkg", "update", "-y"])
        sh(["pkg", "upgrade", "-y", "-o", "Dpkg::Options::=--force-confold"])
        try: marker.touch()
        except OSError: pass
    else:
        terminal_log("1/6 تحديث الحزم: تم مؤخراً (تخطي).")
    terminal_log("2/6 فحص الأدوات المطلوبة...")
    if termux:
        for binary, pkg in (("ollama", "ollama"), ("curl", "curl"), ("termux-open-url", "termux-tools")):
            if not shutil.which(binary):
                terminal_log("تثبيت %s..." % pkg)
                sh(["pkg", "install", "-y", pkg])
    exe = find_ollama()
    if not exe and IS_WIN and shutil.which("winget"):
        terminal_log("تثبيت Ollama عبر winget (قد يطلب موافقة ويندوز)...")
        sh(["winget", "install", "-e", "--id", "Ollama.Ollama", "--silent", "--accept-package-agreements", "--accept-source-agreements"])
        exe = find_ollama()
    if not exe:
        terminal_log("❌ Ollama غير موجود. ويندوز: winget install Ollama.Ollama (أو من https://ollama.com/download) ثم أعد فتح الطرفية. Termux: termux-change-repo ثم pkg install ollama. لينكس: https://ollama.com/download")
        return False
    if shutil.which("termux-wake-lock"):
        sh(["termux-wake-lock"])
    terminal_log("3/6 تشغيل خادم Ollama...")
    if not ensure_ollama():
        terminal_log("❌ تعذر تشغيل Ollama. راجع الملف %s" % (WORK_DIR / "ollama.log"))
        return False
    terminal_log("4/6 فحص الموديل «%s»..." % MODEL)
    ok, names = model_installed()
    if ok:
        terminal_log("✅ الموديل منزّل مسبقاً.")
    else:
        terminal_log("الموديل غير منزّل؛ جاري التنزيل (قد يستغرق وقتاً حسب الإنترنت، ويكمل من حيث وقف لو انقطع)...")
        for attempt in range(1, 5):
            sh([exe, "pull", MODEL])
            ok, _ = model_installed()
            if ok: break
            terminal_log("لم يكتمل التنزيل (محاولة %d/4)..." % attempt)
            time.sleep(3)
        if not ok:
            terminal_log("❌ تعذر تنزيل الموديل. تأكد من الإنترنت واسم الموديل: " + MODEL)
            return False
        terminal_log("✅ تم تنزيل الموديل.")
    if repair:
        repair_model(exe)
    ensure_tuned(MODEL)
    terminal_log("5/6 اختبار الموديل (أول مرة قد يبطئ لأنه يتحمّل في الذاكرة)...")
    for attempt in (1, 2):
        try:
            out = model_request([{"role": "user", "content": "قل: جاهز"}], None, 2)
            terminal_log("✅ الموديل يعمل. رده: " + out.strip()[:80])
            break
        except Exception as e:
            msg = str(e)
            terminal_log("⚠️ فشل اختبار الموديل: %s" % msg)
            if attempt == 1 and not repair and model_looks_corrupt(msg):
                terminal_log("يبدو أن ملفات الموديل تالفة (مثلاً بعد انقطاع الكهرباء أثناء التشغيل أو التنزيل).")
                if repair_model(exe): continue
            elif "memory" in msg.lower():
                terminal_log("الذاكرة لا تكفي لهذا الموديل: جرّب موديلاً أصغر أو OBG_NUM_CTX=2048.")
            terminal_log("سأفتح الواجهة على أي حال، وتقدر تغيّر الموديل من ☰.")
            break
    return True

def open_browser(url):
    time.sleep(2)
    for cmd in (["termux-open-url", url], ["xdg-open", url]):
        if shutil.which(cmd[0]):
            try:
                subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
                return
            except Exception:
                pass
    try:
        import webbrowser; webbrowser.open(url)
    except Exception:
        pass

def doctor():
    """تشخيص كامل يطبع كل شي مهم ويحفظه في doctor.txt لإرساله عند وجود مشكلة."""
    lines = []
    def out(x):
        lines.append(str(x))
        try: print(x, flush=True)
        except Exception: pass
    out("== OBG doctor v%s ==" % VERSION)
    out("OS: %s | Python %s | %s" % (platform.platform(), platform.python_version(), "Windows" if IS_WIN else ("Termux" if IS_TERMUX else "Linux")))
    try:
        du = shutil.disk_usage(str(HOME)); out("Disk free: %.1f GB" % (du.free / 1e9))
    except Exception:
        pass
    out("Work dir: %s" % WORK_DIR)
    for p in (CONFIG_PATH, Path(str(CONFIG_PATH) + ".bak")):
        if p.exists():
            try: json.loads(p.read_text(encoding="utf-8")); out("Config %s: valid" % p.name)
            except Exception as e: out("Config %s: CORRUPT (%s)" % (p.name, e))
    out("API url: %s | model: %s" % (API_URL, MODEL))
    exe = find_ollama()
    out("Ollama exe: %s" % (exe or "NOT FOUND"))
    if exe:
        try:
            r = subprocess.run([exe, "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20, stdin=subprocess.DEVNULL)
            out("Ollama version: %s" % (r.stdout + r.stderr).strip()[:120])
        except Exception as e:
            out("Ollama version: error %s" % e)
    alive = ollama_alive()
    out("Ollama server alive: %s (%s)" % (alive, ollama_base()))
    if not alive and exe:
        alive = ensure_ollama(); out("  tried to start it -> %s" % alive)
    if alive:
        ok, names = model_installed()
        out("Installed models: %s" % (", ".join(names) or "none"))
        out("Target model installed: %s" % ok)
        t0 = time.time()
        try:
            r = model_request([{"role": "user", "content": "Say OK"}], None, 1)
            out("Test generation OK in %.1fs: %r" % (time.time() - t0, r[:60]))
        except Exception as e:
            out("Test generation FAILED: %s" % e)
            out("  -> if the message mentions load/EOF/runner: run  python obg_local.py --repair")
    lf = WORK_DIR / "ollama.log"
    if lf.exists():
        try:
            out("--- ollama.log (last lines) ---")
            for ln in lf.read_text(encoding="utf-8", errors="replace").splitlines()[-15:]: out(ln[:200])
        except OSError:
            pass
    s = socket_mod.socket()
    try:
        s.bind((HOST, PORT)); out("Port %s: free" % PORT)
    except OSError:
        out("Port %s: BUSY (another copy is running)" % PORT)
    finally:
        s.close()
    try: (WORK_DIR / "doctor.txt").write_text("\n".join(lines), encoding="utf-8"); out("Saved: %s" % (WORK_DIR / "doctor.txt"))
    except OSError: pass
    return 0

if __name__ == "__main__":
    flags = {a for a in sys.argv[1:] if a.startswith("--")}
    pos = [a for a in sys.argv[1:] if not a.startswith("--")]
    if pos and re.fullmatch(r"[A-Za-z0-9._:/-]{1,100}", pos[0]):
        MODEL = pos[0]
    if "--doctor" in flags:
        sys.exit(doctor())
    _s = socket_mod.socket()
    try:
        _s.bind((HOST, PORT))
    except OSError:
        try:
            print("[OBG] Port %s is busy (another copy is running). Stop it or use: OBG_PORT=%s python %s" % (PORT, PORT + 1, os.path.basename(sys.argv[0])))
        except Exception:
            pass
        sys.exit(1)
    finally:
        _s.close()
    terminal_log("%s %s | الموديل: %s" % (APP_NAME, VERSION, MODEL))
    ready = bootstrap(repair="--repair" in flags)
    url = "http://%s:%s" % (HOST, PORT)
    terminal_log(("6/6 ✅ كل شي جاهز. " if ready else "6/6 ⚠️ شغّلت الواجهة رغم وجود مشكلة. ") + "الموقع: " + url)
    threading.Thread(target=open_browser, args=(url,), daemon=True).start()
    app.run(host=HOST, port=PORT, debug=False, threaded=True, use_reloader=False)
