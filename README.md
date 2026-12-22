# ⚡ Pro Video Downloader (Rajnish)

Flask + yt-dlp backend, single-page frontend. Password protected — sirf apne personal use ke liye.

## Local run
```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env   # AUTH_PASSWORD apna rakho
./restart.sh           # gunicorn 127.0.0.1:5050
```

## Free deploy — Render
1. render.com par account banao (GitHub se login).
2. Is project ko GitHub repo me daalo (`.env` mat daalna!).
3. Render → New → Web Service → repo select karo → Runtime: Docker.
4. Environment me `AUTH_PASSWORD` = apna password set karo.
5. Deploy — Render ek public URL dega. Note: free tier kuch der idle rehne par so jata hai, pehla open slow hoga. YouTube wahan bhi block ho sakta hai; Instagram/Facebook/TikTok chalta hai.

## Free deploy — Hugging Face Spaces
1. huggingface.co → New Space → SDK: Docker.
2. Project files upload karo (`.env` nahi).
3. Space Settings → Secrets me `AUTH_PASSWORD` daalo.
4. Space build hokar public URL dega.

## Notes
- Password bina koi API use nahi kar sakta (401).
- YouTube is server se block hai — site Hinglish me saaf batati hai.
- Files 30 minute baad auto-delete hoti hain.
- Gunicorn `-w 1 --threads 8` rakha hai (Dockerfile + run.sh dono me): progress_store in-memory hai, `-w 2` me progress/file request dusre worker par jaakar "task not found" de sakti hai.

## Deploy — Ubuntu / Oracle Cloud VM
```bash
sudo apt update && sudo apt install -y python3 python3-pip python3-venv ffmpeg aria2 git
git clone <repo-url> video-downloader && cd video-downloader
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env   # AUTH_PASSWORD aur MAX_FILE_SIZE_MB=500 set karo
set -a; . ./.env; set +a
.venv/bin/gunicorn -w 1 --threads 8 -b 0.0.0.0:5000 --timeout 600 app:app
```
Note: Oracle VM par port 5000 security list/ingress me kholna padega; lambe samay ke liye systemd service bana lo taaki reboot par khud chale.

## Deploy — Termux (Android phone)
Phone par hi chalega — koi server/hosting nahi chahiye. Termux app (F-Droid wala version) kholo:
```bash
pkg update && pkg install python ffmpeg aria2 git
git clone <repo-url> video-downloader
cd video-downloader
pip install -r requirements.txt
export AUTH_PASSWORD="apna-password-yahan-rakho"
export MAX_FILE_SIZE_MB=500
python app.py
```
Phir usi phone ke browser me kholo: **http://localhost:5000**

Notes:
- `AUTH_PASSWORD` zaroor set karo — bina iske koi bhi (same Wi-Fi par) site use kar sakta hai. `MAX_FILE_SIZE_MB=500` bhi set rakho taaki badi file phone ki storage na bhare.
- Phone on rehna chahiye aur Termux band nahi hona chahiye — server Termux ke andar chalta hai. Termux notification me **Acquire wakelock** tap kar do (ya `termux-wake-lock` chalao) taaki Android background me app ko kill na kare.
- Battery optimization me Termux ko "Unrestricted / Don't optimize" kar do, warna lambe download beech me ruk sakte hain.
- Ye sirf usi phone par `localhost:5000` se khulega — public link nahi banta. Dusre device se chahiye toh same Wi-Fi par phone ka IP use karo (`http://<phone-ip>:5000`), lekin tab password aur bhi zaroori hai.
- Band karne ke liye Termux me `Ctrl+C` dabao; dobara chalane ke liye `cd video-downloader && python app.py` (env dobara set karna hoga, ya `.env` file bana kar wahan likh do).

## YouTube bot-block fix (2026-12-20)
YouTube datacenter (Railway) IP ko kabhi-kabhi "Sign in to confirm you're not a bot" bolkar rok deta hai. App ab info + download dono me kai player clients (tv, ios, mweb, web_safari, android_vr, android, web) ek-ek karke try karta hai, aur yt-dlp hamesha latest install hota hai.

### Apni YouTube cookies daalna (sabse pakka fix)
1. Phone/PC browser me apne YouTube account se login karo.
2. "Get cookies.txt LOCALLY" jaisi extension se youtube.com ki cookies Netscape format me export karo. (Phone par mushkil ho to kisi dost ke PC se 2 minute lagega.)
3. Railway dashboard → apni service → Variables → naya variable `YT_COOKIES` banao aur poora cookies text paste kar do (ya uska base64). Save karte hi redeploy hoga.
4. Health check me `"yt_cookies": true` dikhe to cookies lag gayi.
⚠️ Cookies = tumhara login. Kisi ko mat bhejna, GitHub par kabhi upload mat karna, sirf Railway Variables me daalna. Cookies kuch hafton me expire ho sakti hain, tab dobara export karna padega.

Optional: `YT_PO_TOKEN` variable me PO token bhi de sakte ho agar kabhi mile.

## YouTube bot-block — saare tareeke (2026-12-20, Rajnish ke code se)
Sab env-gated hai: jo variable set nahi, wo feature band, kuch break nahi hota.
Bina kisi config ke chalta hai: player clients retry (tv_embedded, tv, mweb,
web_safari, ios, android_vr, android, web), player_skip webpage, force_ipv4.

| Env var | Kya karta hai | Dusri service chahiye? |
|---|---|---|
| `YT_COOKIES` ya `YOUTUBE_COOKIES_B64` | Apni YouTube cookies (Netscape text ya base64) — sabse pakka fix | Nahi |
| `YT_PO_TOKEN` | PO token seedha | Nahi |
| `BGUTIL_BASE_URL` | bgutil-ytdlp-pot-provider se PO token auto (plugin requirements me hai). Example: `http://bgutil-provider.railway.internal:4416` | Haan — `brainicism/bgutil-ytdlp-pot-provider` image ko dusri Railway/SnapDeploy service bana kar deploy karo, phir uska internal/public URL yahan daalo |
| `YT_PROXY` | YouTube ke liye proxy, example WARP: `socks5://127.0.0.1:40000` | Haan — WARP ke liye warp-cli sidecar chalana padega, default me nahi hai |
| `COBALT_API_URL` | yt-dlp fail ho to apne Cobalt instance se direct stream. Example: `https://your-cobalt.up.railway.app` | Haan — `ghcr.io/imputnet/cobalt` ko dusri service deploy karo. Public api.cobalt.tools dusro ke project ke liye nahi hai |
| `INVIDIOUS_INSTANCE` | yt-dlp fail ho to Invidious API se stream info. Example: `https://inv.example.com` | Instance URL chahiye; public instances datacenter IP bhi block kar sakte hain |

Health check (`/api/health`) me flags dikhte hain: `yt_cookies`, `bgutil`,
`proxy`, `cobalt`, `invidious` (sirf true/false, value kabhi nahi).

## YouTube bot-block — round 2 (2026-12-20, Rajnish ke code se)
- **curl_cffi + impersonate chrome**: `requirements.txt` me `curl_cffi` hai; app
  YouTube opts me yt-dlp ka `ImpersonateTarget("chrome")` lagata hai taaki
  server ki TLS pehchan asli Chrome jaisi lage. `YT_IMPERSONATE` env se
  `firefox`/`safari` bhi chun sakte ho. curl_cffi na mile to feature khud
  band ho jata hai, kuch break nahi hota. Health me `"impersonate": true`.
- **Sleep intervals**: YouTube opts me `sleep_interval_requests=1`,
  `sleep_interval=2`, `max_sleep_interval=5` — dheere request bhejne se
  YouTube ko bot wala shak kam hota hai. (Info me kai client retry hote
  hain, isliye request-sleep 1s rakha hai taaki site bahut slow na lage.)
- **COBALT_API_KEY**: apne Cobalt instance par API key lagi ho to ye env
  set karo; app `Authorization: Api-Key <key>` header bhejega.
- **Residential proxy**: `YT_PROXY=http://user:pass@residential-proxy:port`
  (example format hai, asli user/pass apne proxy provider se milega).
  Credentials sirf Railway/SnapDeploy Variables me rakho, GitHub/code me kabhi nahi.
- **Cloudflare WARP sidecar**: WARP ek free proxy hai; YouTube Cloudflare IP
  ko aam taur par block nahi karta. Railway par WARP sidecar (Docker image,
  jaise `caomingjun/warp` ya warp-cli wala container) dusri service bana kar
  chalao, phir is app me `YT_PROXY=socks5://127.0.0.1:40000` set karo
  (sidecar usi container/network me ho tabhi 127.0.0.1 chalega; alag
  service ho to uska internal host:port use karo). Default me WARP nahi hai.

## Instagram login-block (2026-12-22)
Kuch reels bina login ke server ko "empty media response" deti hain
(Savesta jaise phone apps isliye chal jate hain kyunki wo phone par
download karte hain, server par nahi). Website me ab Chrome impersonate
+ 3 alag UA retry hai. Pakka fix: apni Instagram cookies `IG_COOKIES`
env me daalo (Netscape cookies.txt ya uska base64) — cookies kabhi
chat/GitHub me mat daalo, sirf Railway Variables me. Dusra Instagram
account use karna safe hai.
