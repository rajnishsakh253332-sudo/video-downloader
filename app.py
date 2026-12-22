import os, re, time, json, uuid, shutil, hashlib, threading, logging, base64, tempfile, urllib.request, urllib.error
from functools import wraps
from collections import defaultdict
from flask import Flask, request, jsonify, send_file, render_template, Response, stream_with_context
import yt_dlp

# .env loader (simple, no dependency)
_envp = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
if os.path.exists(_envp):
    for _line in open(_envp):
        _line = _line.strip()
        if _line and not _line.startswith("#") and "=" in _line:
            _k, _v = _line.split("=", 1)
            os.environ.setdefault(_k.strip(), _v.strip())

app = Flask(__name__)
DOWNLOAD_DIR = os.environ.get("DOWNLOAD_DIR", "downloads")
CACHE_DIR = os.environ.get("CACHE_DIR", "cache")
AUTH_PASSWORD = os.environ.get("AUTH_PASSWORD", "")
MAX_FILE_SIZE_MB = int(os.environ.get("MAX_FILE_SIZE_MB", "1024"))
FILE_TTL_SECONDS = int(os.environ.get("FILE_TTL_SECONDS", "1800"))
RATE_LIMIT_PER_MIN = int(os.environ.get("RATE_LIMIT_PER_MIN", "30"))
INFO_CACHE_TTL = int(os.environ.get("INFO_CACHE_TTL", "3600"))
os.makedirs(DOWNLOAD_DIR, exist_ok=True); os.makedirs(CACHE_DIR, exist_ok=True)
logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
log = logging.getLogger(__name__)
progress_store = {}; lock = threading.Lock()
rate_limit_store = defaultdict(list); rate_lock = threading.Lock()

DESKTOP_UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36'

# --- YouTube bot-block hardening (2026-12-20) ---
# Railway datacenter IP ko YouTube kabhi-kabhi "Sign in to confirm you're not
# a bot" bolta hai. Fix: (1) kai player clients ek-ek karke try, (2) optional
# apni YouTube cookies (YT_COOKIES env: Netscape format ya uska base64),
# (3) optional PO token (YT_PO_TOKEN env). Cookies kabhi code me hardcode nahi.
YT_CLIENTS = ["tv_embedded", "tv", "mweb", "web_safari", "ios", "android_vr", "android", "web"]
_cookie_file = None
def _env_off(name):
    v = os.environ.get(name, "").strip()
    return "" if v.lower() in ("", "none", "off", "disabled", "false", "0") else v


def youtube_cookie_file():
    global _cookie_file
    if _cookie_file is not None: return _cookie_file or None
    path = os.environ.get("YT_COOKIES_FILE", "")
    if path and os.path.exists(path):
        _cookie_file = path; return path
    raw = (os.environ.get("YT_COOKIES", "") or os.environ.get("YOUTUBE_COOKIES_B64", "")).strip()
    if raw:
        try:
            text = raw if raw.startswith("#") or "\t" in raw else base64.b64decode(raw).decode()
            fd, tmp = tempfile.mkstemp(prefix="yt-cookies-", suffix=".txt")
            with os.fdopen(fd, "w") as f: f.write(text)
            os.chmod(tmp, 0o600); _cookie_file = tmp; return tmp
        except Exception as e:
            log.warning("YT_COOKIES parse fail: %s", e)
    _cookie_file = ""; return None

def youtube_extractor_args(client=None):
    args = {"player_skip": ["webpage"]}
    if client: args["player_client"] = [client]
    po = os.environ.get("YT_PO_TOKEN", "").strip()
    if po: args["po_token"] = [f"web+{po}"]
    ea = {"youtube": args}
    bg = _env_off("BGUTIL_BASE_URL")
    if bg: ea["youtubepot-bgutilhttp"] = {"base_url": [bg]}
    return ea

_impersonate_target = None
def impersonate_target():
    """curl_cffi se asli Chrome jaisi TLS pehchan (Rajnish round-2 code).
    yt-dlp ko string nahi, ImpersonateTarget object chahiye. curl_cffi ya
    support na ho to None — kuch break nahi hota."""
    global _impersonate_target
    if _impersonate_target is not None: return _impersonate_target or None
    try:
        import curl_cffi  # noqa: F401  (yt-dlp ka impersonate isi par chalta hai)
        from yt_dlp.networking.impersonate import ImpersonateTarget
        name = os.environ.get("YT_IMPERSONATE", "chrome").strip() or "chrome"
        _impersonate_target = ImpersonateTarget.from_str(name)
    except Exception as e:
        log.warning("impersonate unavailable: %s", str(e)[:120])
        _impersonate_target = ""
    return _impersonate_target or None

def apply_youtube_opts(opts, client=None):
    """Rajnish ke bot-block fixes: clients, cookies, PO token, proxy, IPv4."""
    opts["extractor_args"] = youtube_extractor_args(client)
    opts["force_ipv4"] = True
    cf = youtube_cookie_file()
    if cf: opts["cookiefile"] = cf
    # Residential/WARP proxy: http://user:pass@host:port ya socks5://127.0.0.1:40000
    # Credentials sirf env me, code/GitHub me kabhi nahi.
    proxy = _env_off("YT_PROXY")
    if proxy: opts["proxy"] = proxy
    imp = impersonate_target()
    if imp: opts["impersonate"] = imp
    # Dheere request = YouTube ko kam shak (Rajnish: sleep 2/5/1). Lekin
    # info me 9 client retry hain, har attempt par 2s sleep user ko bahut
    # slow lagega; isliye requests ke beech 1s (sleep_interval_requests)
    # aur download fragments par 2-5s rakha hai.
    opts["sleep_interval_requests"] = 1
    opts["sleep_interval"] = 2
    opts["max_sleep_interval"] = 5
    return opts

def yt_video_id(url):
    m = re.search(r"(?:youtu\.be/|youtube\.com/(?:watch\?v=|shorts/|embed/|live/))([A-Za-z0-9_-]{6,})", url)
    return m.group(1) if m else None

def _http_json(req, timeout=12):
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))

def cobalt_fallback_info(url):
    """Optional: apna Cobalt instance (COBALT_API_URL) se direct stream lo."""
    base = _env_off("COBALT_API_URL").rstrip("/")
    if not base: return None
    body = json.dumps({"url": url, "videoQuality": "1080"}).encode()
    headers = {"Accept": "application/json", "Content-Type": "application/json",
               "User-Agent": DESKTOP_UA}
    cobalt_key = os.environ.get("COBALT_API_KEY", "").strip()
    if cobalt_key: headers["Authorization"] = f"Api-Key {cobalt_key}"
    req = urllib.request.Request(base + "/", data=body, method="POST", headers=headers)
    d = _http_json(req, timeout=15)
    if d.get("status") in ("tunnel", "redirect") and d.get("url"):
        return {"is_playlist": False, "title": d.get("filename") or "YouTube video (Cobalt)",
                "thumbnail": None, "duration": None, "uploader": "Cobalt fallback",
                "view_count": None, "url": url, "available_heights": [1080, 720, 480, 360],
                "direct_url": d["url"], "source": "cobalt"}
    raise Exception("Cobalt: " + str(d.get("error") or d.get("status"))[:120])

def invidious_fallback_info(url):
    """Optional: Invidious instance API se stream info lo."""
    base = _env_off("INVIDIOUS_INSTANCE").rstrip("/")
    vid = yt_video_id(url)
    if not base or not vid: return None
    req = urllib.request.Request(f"{base}/api/v1/videos/{vid}",
        headers={"User-Agent": DESKTOP_UA, "Accept": "application/json"})
    d = _http_json(req, timeout=12)
    heights = sorted({int(f["resolution"].rstrip("p")) for f in
                      (d.get("formatStreams") or []) + (d.get("adaptiveFormats") or [])
                      if str(f.get("resolution", "")).rstrip("p").isdigit()}, reverse=True)
    direct = next((f.get("url") for f in (d.get("formatStreams") or []) if f.get("url")), None)
    return {"is_playlist": False, "title": d.get("title"), "thumbnail": None,
            "duration": d.get("lengthSeconds"), "uploader": d.get("author"),
            "view_count": d.get("viewCount"), "url": url,
            "available_heights": heights or [720, 480, 360],
            "direct_url": direct, "source": "invidious"}

def youtube_fallback_info(url):
    for fn in (cobalt_fallback_info, invidious_fallback_info):
        try:
            r = fn(url)
            if r: return r
        except Exception as e:
            log.warning("%s fail: %s", fn.__name__, str(e)[:140])
    return None

def is_bot_block(e):
    s = str(e).lower()
    return any(k in s for k in ("not a bot", "sign in to confirm", "403", "forbidden", "login required"))

def base_opts():
    # Environment fixes (same as Telegram bot): SSL cert check off for this
    # VM's proxy, desktop UA (mobile UA gets blocked by Instagram).
    return {"quiet": True, "no_warnings": True, "nocheckcertificate": True,
            "retries": 5, "fragment_retries": 5, "extractor_retries": 2,
            "socket_timeout": 30, "http_headers": {"User-Agent": DESKTOP_UA}}

# --- Instagram login-block hardening (2026-12-22, Savesta reel case) ---
# Kuch reels bina login ke server ko "empty media response" deti hain.
# Savesta phone par chalta hai isliye block nahi hota; server ke liye
# fix: (1) Chrome impersonate, (2) optional apni Instagram cookies
# (IG_COOKIES env, Netscape ya base64; kabhi code me hardcode nahi),
# (3) alag-alag UA se retry, (4) optional IG_PROXY.
_ig_cookie_file = None
def instagram_cookie_file():
    global _ig_cookie_file
    if _ig_cookie_file is not None: return _ig_cookie_file or None
    raw = (os.environ.get("IG_COOKIES", "") or os.environ.get("INSTAGRAM_COOKIES_B64", "")).strip()
    if raw and raw.lower() not in ("none", "off", "disabled", "false", "0"):
        try:
            text = raw if raw.startswith("#") or "\t" in raw else base64.b64decode(raw).decode()
            fd, tmp = tempfile.mkstemp(prefix="ig-cookies-", suffix=".txt")
            with os.fdopen(fd, "w") as f: f.write(text)
            os.chmod(tmp, 0o600); _ig_cookie_file = tmp; return tmp
        except Exception as e:
            log.warning("IG_COOKIES parse fail: %s", e)
    _ig_cookie_file = ""; return None

IG_UAS = [DESKTOP_UA,
          "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1",
          "Instagram 315.0.0.35.109 Android (33/13; 420dpi; 1080x2400; samsung; SM-G991B; o1s; exynos2100; en_US; 543496889)"]
def is_instagram(url):
    return "instagram.com" in url.lower()
def apply_instagram_opts(opts, ua=None):
    if ua: opts["http_headers"] = {"User-Agent": ua}
    cf = instagram_cookie_file()
    if cf: opts["cookiefile"] = cf
    proxy = _env_off("IG_PROXY") or _env_off("YT_PROXY")
    if proxy: opts["proxy"] = proxy
    imp = impersonate_target()
    if imp and ua == DESKTOP_UA: opts["impersonate"] = imp
    opts["sleep_interval_requests"] = 1
    return opts

def friendly_error(e, url=""):
    s = str(e)
    if "youtube" in url.lower() or "youtu.be" in url.lower():
        if is_bot_block(e):
            return ("YouTube ne server IP ko bot samajhkar rok diya bro. Thodi der baad phir try karo, "
                    "ya apni YouTube cookies YT_COOKIES me daalo (README me steps hain). "
                    "Instagram/Facebook/TikTok abhi bhi chalega. Reason: " + s[:120])
        return "YouTube download fail bro. Reason: " + s[:160]
    if "instagram" in url.lower() and ("empty media" in s.lower() or "login" in s.lower() or "401" in s):
        return ("Instagram ne is reel ko bina login ke server ko dene se mana kar diya bro. "
                "Dusri reels chalengi; is wali ke liye apni Instagram cookies IG_COOKIES me "
                "daalni hongi (README me steps hain) ya phone app se download karo.")
    if "login" in s.lower() or "private" in s.lower():
        return "Ye video private hai ya login mang raha hai bro, isliye download nahi ho sakta."
    return s[:200]

@app.after_request
def add_cors(resp):
    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type, X-Password"
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    return resp

@app.route("/api/<path:_any>", methods=["OPTIONS"])
def cors_preflight(_any): return ("", 204)

def check_rate_limit(ip):
    now = time.time()
    with rate_lock:
        arr = rate_limit_store[ip]
        arr[:] = [t for t in arr if now - t < 60]
        if len(arr) >= RATE_LIMIT_PER_MIN: return False
        arr.append(now); return True

def require_auth(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if not AUTH_PASSWORD: return f(*args, **kwargs)
        pwd = (request.headers.get("X-Password") or request.args.get("password")
               or (request.get_json(silent=True) or {}).get("password"))
        if pwd != AUTH_PASSWORD: return jsonify({"error": "Unauthorized"}), 401
        return f(*args, **kwargs)
    return wrapper

def cleanup_worker():
    while True:
        time.sleep(300); now = time.time()
        for folder in (DOWNLOAD_DIR, CACHE_DIR):
            for fn in os.listdir(folder):
                path = os.path.join(folder, fn)
                try:
                    if os.path.isfile(path) and now - os.path.getmtime(path) > FILE_TTL_SECONDS:
                        os.remove(path)
                except Exception: pass
        with lock:
            for k in list(progress_store.keys()):
                if now - progress_store[k].get("_created", now) > FILE_TTL_SECONDS * 2:
                    del progress_store[k]
threading.Thread(target=cleanup_worker, daemon=True).start()

def cache_key(url): return hashlib.md5(url.encode()).hexdigest()
def get_cached_info(url):
    path = os.path.join(CACHE_DIR, f"{cache_key(url)}.json")
    if os.path.exists(path):
        try:
            data = json.load(open(path))
            if time.time() - data.get("_cached_at", 0) < INFO_CACHE_TTL: return data
        except Exception: pass
    return None
def save_cached_info(url, info):
    info["_cached_at"] = time.time()
    json.dump(info, open(os.path.join(CACHE_DIR, f"{cache_key(url)}.json"), "w"))

def is_youtube(url):
    return 'youtube.com' in url.lower() or 'youtu.be' in url.lower()

def build_ydl_opts(quality, audio_format="mp3", subtitles=False, task_id=None, url="", player_client=None):
    opts = base_opts()
    opts.update({"noplaylist": True, "ignoreerrors": False,
                 "concurrent_fragment_downloads": 8, "http_chunk_size": 10*1024*1024})
    # aria2c googlevideo par aksar 403/throttle deta hai -> YouTube par native downloader
    if shutil.which("aria2c") and not is_youtube(url):
        opts.update({"external_downloader": "aria2c",
                     "external_downloader_args": ["-x","16","-s","16","-k","1M"]})
    if is_youtube(url): apply_youtube_opts(opts, player_client)
    if is_instagram(url): apply_instagram_opts(opts, DESKTOP_UA)
    if task_id:
        def hook(d):
            with lock:
                prev = progress_store.get(task_id, {})
                progress_store[task_id] = {
                    "status": "processing" if d.get("status") == "finished" else d.get("status", "downloading"),
                    "downloaded_bytes": d.get("downloaded_bytes", 0),
                    "total_bytes": d.get("total_bytes") or d.get("total_bytes_estimate", 0),
                    "speed": d.get("speed", 0), "eta": d.get("eta", 0),
                    "_created": prev.get("_created", time.time())}
        opts["progress_hooks"] = [hook]
    if quality == "mp3":
        fmt = audio_format if audio_format in ("mp3","m4a","wav") else "mp3"
        opts.update({"format": "bestaudio[ext=m4a]/bestaudio/best",
                     "postprocessors": [{"key": "FFmpegExtractAudio",
                                         "preferredcodec": fmt, "preferredquality": "192"}]})
    else:
        h = int(quality)  # ValueError if invalid
        opts.update({"format": f"bestvideo[height<={h}][ext=mp4]+bestaudio[ext=m4a]/bestvideo[height<={h}]+bestaudio/best[height<={h}][ext=mp4]/best[height<={h}]/best",
                     "merge_output_format": "mp4"})
    if subtitles:
        opts.update({"writesubtitles": True, "subtitleslangs": ["en","hi"],
                     "writeautomaticsub": True})
    return opts

@app.route("/")
def index(): return render_template("index.html")

@app.route("/api/health")
def health():
    return jsonify({"status": "ok", "aria2c": shutil.which("aria2c") is not None,
                    "ffmpeg": shutil.which("ffmpeg") is not None,
                    "auth_required": bool(AUTH_PASSWORD),
                    "yt_dlp": yt_dlp.version.__version__,
                    "yt_cookies": bool(youtube_cookie_file()),
                    "ig_cookies": bool(instagram_cookie_file()),
                    "bgutil": bool(_env_off("BGUTIL_BASE_URL")),
                    "proxy": bool(_env_off("YT_PROXY")),
                    "cobalt": bool(_env_off("COBALT_API_URL")),
                    "invidious": bool(_env_off("INVIDIOUS_INSTANCE")),
                    "impersonate": bool(impersonate_target())})

@app.route("/api/info", methods=["POST"])
@require_auth
def api_info():
    if not check_rate_limit(request.remote_addr or "unknown"):
        return jsonify({"error": "Too many requests. Wait 60 seconds."}), 429
    url = ((request.get_json() or {}).get("url") or "").strip()
    if not url: return jsonify({"error": "URL required"}), 400
    if not re.match(r"^https?://", url): return jsonify({"error": "Invalid URL format"}), 400
    cached = get_cached_info(url)
    if cached:
        cached.pop("_cached_at", None); return jsonify(cached)
    try:
        info = None; last_err = None
        clients = [None] + YT_CLIENTS if is_youtube(url) else (IG_UAS if is_instagram(url) else [None])
        for client in clients:
            opts = base_opts(); opts["noplaylist"] = False
            if is_youtube(url): apply_youtube_opts(opts, client)
            if is_instagram(url): apply_instagram_opts(opts, client)
            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(url, download=False)
                break
            except Exception as e:
                last_err = e; log.warning("info client=%s fail: %s", client, str(e)[:140])
                if is_instagram(url): continue
                if not is_bot_block(e): break
        if info is None and is_youtube(url):
            fb = youtube_fallback_info(url)
            if fb:
                save_cached_info(url, fb); fb.pop("_cached_at", None); return jsonify(fb)
        if info is None: raise last_err or Exception("Info failed")
        is_playlist = bool(info.get("entries"))
        result = {"is_playlist": is_playlist, "title": info.get("title"),
                  "thumbnail": info.get("thumbnail"), "duration": info.get("duration"),
                  "uploader": info.get("uploader"), "view_count": info.get("view_count"),
                  "url": url}
        if is_playlist:
            entries = [{"title": e.get("title"), "id": e.get("id"),
                        "url": e.get("webpage_url"), "duration": e.get("duration"),
                        "thumbnail": e.get("thumbnail")}
                       for e in (info.get("entries") or [])[:30] if e]
            result["entries"] = entries; result["playlist_count"] = len(entries)
        else:
            result["available_heights"] = sorted(
                {f.get("height") for f in (info.get("formats") or []) if f.get("height")},
                reverse=True)
        save_cached_info(url, result)
        result.pop("_cached_at", None)
        return jsonify(result)
    except Exception as e:
        log.exception("info error")
        return jsonify({"error": friendly_error(e, url)}), 500

@app.route("/api/download", methods=["POST"])
@require_auth
def api_download():
    if not check_rate_limit(request.remote_addr or "unknown"):
        return jsonify({"error": "Too many requests. Wait 60 seconds."}), 429
    data = request.get_json() or {}
    url = (data.get("url") or "").strip(); quality = (data.get("quality") or "").strip()
    audio_format = (data.get("audio_format") or "mp3").strip()
    subtitles = bool(data.get("subtitles", False))
    if not url or not quality: return jsonify({"error": "URL and quality required"}), 400
    task_id = uuid.uuid4().hex[:12]; file_id = uuid.uuid4().hex
    try:
        build_ydl_opts(quality, audio_format, subtitles, task_id=task_id, url=url)
    except ValueError:
        return jsonify({"error": "Invalid quality"}), 400
    with lock: progress_store[task_id] = {"status": "starting", "_created": time.time()}
    def run():
        try:
            # YouTube datacenter IP block kare toh alag player clients try karo
            clients = [None] + YT_CLIENTS if is_youtube(url) else [None]
            info = None; last_err = None
            for client in clients:
                # purani partial files saaf karo taaki galat file na uthe
                for fn in os.listdir(DOWNLOAD_DIR):
                    if fn.startswith(file_id):
                        try: os.remove(os.path.join(DOWNLOAD_DIR, fn))
                        except Exception: pass
                opts = build_ydl_opts(quality, audio_format, subtitles, task_id=task_id, url=url, player_client=client)
                opts["outtmpl"] = os.path.join(DOWNLOAD_DIR, f"{file_id}.%(ext)s")
                try:
                    with yt_dlp.YoutubeDL(opts) as ydl:
                        info = ydl.extract_info(url, download=True)
                    break
                except Exception as e:
                    last_err = e; log.warning("attempt client=%s failed: %s", client, str(e)[:160])
            if info is None:
                raise last_err or Exception("Download failed")
            ext = audio_format if quality == "mp3" else "mp4"
            path = os.path.join(DOWNLOAD_DIR, f"{file_id}.{ext}")
            if not os.path.exists(path):
                for fn in os.listdir(DOWNLOAD_DIR):
                    if fn.startswith(file_id):
                        path = os.path.join(DOWNLOAD_DIR, fn); ext = fn.rsplit(".",1)[-1]; break
            if not os.path.exists(path): raise Exception("Downloaded file not found")
            size = os.path.getsize(path)
            if size > MAX_FILE_SIZE_MB * 1024 * 1024:
                os.remove(path); raise Exception(f"File too large ({size/1024/1024:.0f}MB)")
            with lock:
                prev = progress_store.get(task_id, {})
                progress_store[task_id] = {"status": "finished", "filename": path,
                    "title": info.get("title", "download"), "size": size, "ext": ext,
                    "_created": prev.get("_created", time.time())}
        except Exception as e:
            log.exception("download error")
            with lock:
                prev = progress_store.get(task_id, {})
                progress_store[task_id] = {"status": "error",
                    "error": friendly_error(e, url),
                    "_created": prev.get("_created", time.time())}
    threading.Thread(target=run, daemon=True).start()
    return jsonify({"task_id": task_id})

@app.route("/api/progress/<task_id>")
@require_auth
def api_progress(task_id):
    def event_stream():
        while True:
            with lock: p = progress_store.get(task_id)
            if p is None:
                yield f"data: {json.dumps({'status':'pending'})}\n\n"; time.sleep(0.5); continue
            clean = {k: v for k, v in p.items() if not k.startswith("_") and k != "filename"}
            yield f"data: {json.dumps(clean)}\n\n"
            if p.get("status") in ("finished", "error"): break
            time.sleep(0.5)
    return Response(stream_with_context(event_stream()), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

@app.route("/api/file/<task_id>")
@require_auth
def api_file(task_id):
    with lock: p = progress_store.get(task_id)
    if not p or p.get("status") != "finished":
        st = (p or {}).get("status", "unknown")
        return jsonify({"error": (p or {}).get("error") or f"File abhi ready nahi hai bro (status: {st}). Thoda wait karke phir try karo."}), 404
    path = p["filename"]
    if not os.path.exists(path): return jsonify({"error": "File expired"}), 404
    title = (p.get("title") or "download").replace("/","_").replace("\\","_")[:60]
    ext = p.get("ext", "mp4")
    mimetype = "video/mp4" if ext == "mp4" else f"audio/{'mpeg' if ext=='mp3' else ext}"
    return send_file(path, as_attachment=True, download_name=f"{title}.{ext}",
                     mimetype=mimetype, conditional=True)

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")), threaded=True)
