"""Desktop app for Discord AI Assistant: start/stop it, edit settings, see and edit what's playing.
Run: .venv\\Scripts\\pythonw.exe launcher.py   (the desktop shortcut does this; no console window)
Mac: double-click "Discord AI Assistant.command" (runs .venv/bin/python launcher.py); set it up once with setup-mac.sh.

The app is a page served on 127.0.0.1 and shown in an Edge (Windows) or Chrome/Edge (Mac) app window. The bot runs as its own process,
so closing the window never stops the music; reopening the app reconnects to the running bot."""
import ctypes, importlib, json, os, re, secrets, signal, socket, subprocess, sys, threading, time
import urllib.error, urllib.parse, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import keyring

HERE = os.path.dirname(os.path.abspath(__file__))
if os.path.isdir(os.path.join(HERE, "bin")):  # the downloaded app brings its own ffmpeg and node (for yt-dlp)
    os.environ["PATH"] = os.path.join(HERE, "bin") + os.pathsep + os.environ.get("PATH", "")
if sys.platform == "darwin":  # opened from the Dock, macOS gives only the system PATH: no Homebrew ffmpeg / node
    os.environ["PATH"] = os.pathsep.join(
        [d for d in ("/opt/homebrew/bin", "/usr/local/bin") if d not in os.environ.get("PATH", "").split(os.pathsep)]
        + [os.environ.get("PATH", "")])
sys.path.insert(0, HERE)
import models, settings  # noqa: E402

PORT = 8765
BOT_LOCK_PORT = 8766  # bot.py holds this while running (see INSTANCE_LOCK_PORT there)
KEYRING_SERVICE = "discord-music-bot"
RUNTIME = os.path.expanduser("~/.cache/discord-music-bot/runtime.json")  # how a reopened app finds the running bot
WINDOWS = os.name == "nt"  # everything else here is treated as a Mac
VENV_PY = r"Scripts\python.exe" if WINDOWS else "bin/python"
MODES = {"music": (os.path.join(".venv", VENV_PY), "bot.py"), "voice": (os.path.join(".venv-voice", VENV_PY), "bot_voice.py")}
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # Windows: don't flash a console window (no such thing on Mac)
EXIT_REASONS = {2: "No bot token saved yet. Paste it under Bot token, then start again.",
                3: "Discord rejected the bot token (was it reset?). Paste the new one under Bot token.",
                4: "The bot is already running somewhere else, probably a terminal. Close that one first (Ctrl+C)."}
PAGE_KEY = secrets.token_urlsafe(24)  # the page gets it; other websites can't, so they can't drive this app
bot: dict = {"pid": None, "proc": None, "mode": None, "port": None, "key": None, "started": None}
last_exit: dict = {"message": None}
last_poll = [time.monotonic()]
bye = [0.0]  # when a window last said it's closing


def alive(pid) -> bool:
    if not pid:
        return False
    if bot["proc"] is not None and bot["proc"].pid == pid:
        return bot["proc"].poll() is None  # our own child (on a Mac this also stops it lingering as a zombie)
    if not WINDOWS:  # started by an earlier app session (reattached from runtime.json)
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    k = ctypes.windll.kernel32
    h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    code = ctypes.c_ulong()
    k.GetExitCodeProcess(h, ctypes.byref(code))
    k.CloseHandle(h)
    return code.value == 259  # STILL_ACTIVE


def bot_call(path, body=None, timeout=2.0):
    req = urllib.request.Request(f"http://127.0.0.1:{bot['port']}{path}", method="GET" if body is None else "POST",
                                 data=None if body is None else json.dumps(body).encode(),
                                 headers={"X-Key": bot["key"], "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:  # the bot explains 400s in a JSON body; anything else is plain text
        try:
            return json.load(e)
        except ValueError:
            return {"error": f"The bot answered HTTP {e.code} to {path}."}


def app_open() -> bool:
    """Another copy of the app is serving its page. (Not a bind test: right after the app closes, macOS keeps the
    port reserved for a while, and reopening it then just showed a dead window.)"""
    try:
        socket.create_connection(("127.0.0.1", PORT), timeout=1).close()
        return True
    except OSError:
        return False


def port_free(port) -> bool:
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def tail(path, lines=60) -> list[str]:
    try:
        with open(path, "rb") as f:
            f.seek(max(0, os.path.getsize(path) - 30000))
            return f.read().decode("utf-8", "replace").splitlines()[-lines:]
    except OSError:
        return []


def check_exit():
    """Notice the bot process ending, and remember why for the page."""
    if bot["pid"] and not alive(bot["pid"]):
        saved_keys.clear()  # the bot forgets a token Discord rejected: check the keychain again
        code = bot["proc"].poll() if bot["proc"] else None
        if code in EXIT_REASONS:
            last_exit["message"] = EXIT_REASONS[code]
        elif code not in (0, None):
            crash = [l for l in tail(os.path.join(settings.LOG_DIR, "console.log"), 8) if l.strip()]
            last_exit["message"] = "The bot stopped unexpectedly: " + (crash[-1] if crash else f"exit code {code}")
        bot.update(pid=None, proc=None, mode=None, port=None, key=None, started=None)
        try:
            os.remove(RUNTIME)
        except OSError:
            pass


def start(mode: str) -> str | None:
    check_exit()
    if bot["pid"]:
        return "The bot is already running."
    if mode not in MODES:
        return "Pick music or music + voice."
    python, script = MODES[mode]
    if fetching["text"]:
        return fetching["text"] + " The bot can start once they're in."
    if not os.path.exists(os.path.join(HERE, python)):
        return f"{python} is missing; see README for setup."
    if not port_free(BOT_LOCK_PORT):
        return EXIT_REASONS[4]
    if not keyring.get_password(KEYRING_SERVICE, "token"):
        return EXIT_REASONS[2]
    with socket.socket() as s:  # any free port for the bot's control channel
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    key = secrets.token_urlsafe(24)
    env = {**os.environ, "BOT_CONTROL_PORT": str(port), "BOT_CONTROL_KEY": key, "PYTHONIOENCODING": "utf-8"}
    proc = subprocess.Popen([os.path.join(HERE, python), script], cwd=HERE, env=env, stdin=subprocess.DEVNULL,
                            stdout=open(os.path.join(settings.LOG_DIR, "console.log"), "w"), stderr=subprocess.STDOUT,
                            creationflags=NO_WINDOW, start_new_session=not WINDOWS)  # Mac: own group, for stop()
    bot.update(pid=proc.pid, proc=proc, mode=mode, port=port, key=key, started=time.time())
    last_exit["message"] = None
    os.makedirs(os.path.dirname(RUNTIME), mode=0o700, exist_ok=True)
    # only your account may read it (it holds the bot's control key); Mac home folders are readable by other users
    with os.fdopen(os.open(RUNTIME, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        json.dump({k: bot[k] for k in ("pid", "mode", "port", "key", "started")}, f)
    if not WINDOWS:
        os.chmod(RUNTIME, 0o600)  # also tightens a file an older version created
    return None


def stop() -> str | None:
    check_exit()
    if not bot["pid"]:
        return None
    try:
        bot_call("/shutdown", {})  # POST; leaves voice channels properly, so no ghost bot in Discord
    except OSError:
        pass
    for _ in range(40):
        if not alive(bot["pid"]):
            break
        time.sleep(0.2)
    else:  # didn't exit in 8 s: end it and its helpers (yt-dlp, ffmpeg)
        if WINDOWS:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(bot["pid"])], capture_output=True, creationflags=NO_WINDOW)
        else:
            try:
                os.killpg(bot["pid"], signal.SIGKILL)  # the bot and its yt-dlp / ffmpeg helpers
            except OSError:
                pass
    check_exit()
    last_exit["message"] = None
    return None


def reattach():
    """App reopened while the bot kept running: pick up where we left off."""
    try:
        with open(RUNTIME) as f:
            saved = json.load(f)
    except (OSError, ValueError):
        return
    if alive(saved.get("pid")):
        bot.update(saved, proc=None)
    else:
        os.remove(RUNTIME)


def ai_test() -> dict:
    """One tiny request with a dummy tool: proves the key, the model name and tool calling all work."""
    cfg, key = settings.load(), keyring.get_password(KEYRING_SERVICE, "ai_key")
    if not key:
        return {"error": "Save an API key first."}
    body = {"model": cfg["ai_model"], "max_tokens": 50, "tool_choice": "required",
            "messages": [{"role": "user", "content": "Call the ping tool."}],
            "tools": [{"type": "function", "function": {"name": "ping", "description": "Say hi",
                                                        "parameters": {"type": "object", "properties": {}}}}]}
    req = urllib.request.Request(cfg["ai_base_url"].rstrip("/") + "/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    t = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.load(r)
    except urllib.error.HTTPError as e:
        try:
            err = json.load(e).get("error")
            msg = err.get("message") if isinstance(err, dict) else err
        except ValueError:
            msg = None
        return {"error": f"{cfg['ai_base_url']} said: {msg or e.reason} (HTTP {e.code})"}
    except OSError as e:
        return {"error": f"Couldn't reach {cfg['ai_base_url']}: {e}"}
    msg = (data.get("choices") or [{}])[0].get("message") or {}
    secs = round(time.monotonic() - t, 1)
    if msg.get("tool_calls"):
        return {"ok": f"Connected to {data.get('model', cfg['ai_model'])} in {secs} s, and it can use tools."}
    return {"error": f"Connected in {secs} s, but {cfg['ai_model']} didn't use tools, so it can't control the bot. "
                     "Try another model."}


saved_keys: dict = {}  # name -> its last 4 characters ("" = none saved). Read once: a macOS prompt would stall polls
KEY_NAMES = ("token", "ai_key", "elevenlabs_key")
YT_LOGIN = os.path.join(os.path.expanduser("~"), ".cache", "discord-music-bot", "signins", "youtube.bin")  # see main.js
signing_in = {"proc": None}


def key_hint(name: str) -> str:
    """The end of a saved key, so the app can show which one is saved without ever showing the key."""
    if name not in saved_keys:
        saved_keys[name] = (keyring.get_password(KEYRING_SERVICE, name) or "")[-4:]
    return saved_keys[name]


def has_key(name: str) -> bool:
    return bool(key_hint(name))


def save_key(name: str, key: str):
    keyring.set_password(KEYRING_SERVICE, name, key)  # never written to disk or sent back
    saved_keys[name] = key[-4:]


KNOWLEDGE_NAME = re.compile(r"\w[\w .-]{0,79}\.(md|txt)")  # one plain file name: no folders, no ".."


def knowledge_dir() -> str:
    return os.path.join(settings.DATA, "knowledge")  # where the bot's search_knowledge reads (assistant.py)


def knowledge_files() -> list[dict]:
    # shortcut: only the folder's top level is listed; files in subfolders are still searched, edit them by hand
    d = knowledge_dir()
    names = sorted(n for n in os.listdir(d) if KNOWLEDGE_NAME.fullmatch(n)) if os.path.isdir(d) else []
    out = []
    for n in names:
        with open(os.path.join(d, n), encoding="utf-8", errors="replace") as f:
            out.append({"name": n, "text": f.read()})
    return out


def wav(pcm48_stereo: bytes) -> bytes:
    """Discord-ready audio (48 kHz stereo int16) as a .wav the app can play."""
    import io, wave
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(2), w.setsampwidth(2), w.setframerate(48000), w.writeframes(pcm48_stereo)
    return buf.getvalue()


def status(stage: bool = False) -> dict:
    check_exit()
    state = None
    if bot["pid"]:
        try:
            state = bot_call("/state?stage=1" if stage else "/state", timeout=1.5)  # the bot notes the Stream view is open
        except OSError:
            state = None  # still logging in to Discord (the control channel opens once it's connected)
    keep = ("[player]", "[voice]", "[app]", "Logged in", "WARNING", "ERROR", "Traceback")
    log = [l for l in tail(os.path.join(settings.LOG_DIR, "bot.log")) if any(k in l for k in keep)
           and " said " not in l][-25:]  # never show what people said in the app, even with transcripts logged
    return {"running": bool(bot["pid"]), "mode": bot["mode"], "started": bot["started"], "state": state,
            "exit": last_exit["message"] or fetching["text"], "has_token": has_key("token"),
            "has_ai_key": has_key("ai_key"), "has_elevenlabs_key": has_key("elevenlabs_key"),
            "keys": {k: key_hint(k) for k in KEY_NAMES}, "youtube_signed_in": os.path.exists(YT_LOGIN),
            "wake_word": settings.load()["wake_word"],
            "signing_in": bool(signing_in["proc"] and signing_in["proc"].poll() is None),
            "voice_available": os.path.exists(os.path.join(HERE, MODES["voice"][0])), "log": log}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # no console to print to under pythonw
        pass

    def reply(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def allowed(self) -> bool:
        # Host check blocks DNS-rebinding pages; the key blocks other sites posting to localhost
        return self.headers.get("Host") in (f"127.0.0.1:{PORT}", f"localhost:{PORT}")

    def handle_one_request(self):
        try:
            super().handle_one_request()
        except Exception as e:  # never leave the window waiting on a request that crashed (no console to see it)
            import traceback
            with open(os.path.join(settings.LOG_DIR, "launcher.log"), "a", encoding="utf-8") as f:
                f.write(f"{time.ctime()} {getattr(self, 'path', '?')}\n{traceback.format_exc()}\n")
            try:
                self.reply(500, {"error": f"The app hit an error: {type(e).__name__}: {e}"})
            except Exception:
                pass

    def stream_video(self, vid: str):
        """A YouTube video whose owner blocks embedding, played through the app instead: yt-dlp fetches it,
        ffmpeg re-wraps it so the browser can play while it downloads. Stops when the window stops watching."""
        flags = NO_WINDOW
        ytdlp = subprocess.Popen([os.path.join(HERE, MODES["music"][0]), "-m", "yt_dlp", "-q", "--js-runtimes", "node",
                                  "-f", "18/best[ext=mp4][acodec!=none][vcodec!=none]", "-o", "-",
                                  f"https://www.youtube.com/watch?v={vid}"],
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=flags)
        ff = subprocess.Popen(["ffmpeg", "-loglevel", "error", "-i", "-", "-c", "copy",
                               "-movflags", "frag_keyframe+empty_moov+default_base_moof", "-f", "mp4", "-"],
                              stdin=ytdlp.stdout, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=flags)
        try:
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            while chunk := ff.stdout.read(65536):
                self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass  # the window closed the video
        finally:
            for proc in (ff, ytdlp):
                proc.kill()

    def do_GET(self):
        importlib.reload(settings)  # the app may run for days; a bot update can add settings it must not drop
        if not self.allowed():
            return self.reply(403, {"error": "forbidden"})
        if self.path == "/":
            with open(os.path.join(HERE, "app.html"), "rb") as f:
                page = f.read().replace(b"{{PAGE_KEY}}", PAGE_KEY.encode())
                # settings go into the page itself, so the form is filled the moment the window opens
                boot = json.dumps({"settings": settings.load(), "defaults": settings.DEFAULTS,
                                   "piper_voices": settings.PIPER_VOICES}).replace("</", r"<\/")  # a phrase can't close the script tag
                return self.reply(200, page.replace(b"{{BOOT}}", boot.encode()), "text/html; charset=utf-8")
        if self.path.startswith("/video?"):  # <video> can't send headers, so the key comes as ?k=
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            vid, k = q.get("id", [""])[0], q.get("k", [""])[0]
            if k != PAGE_KEY or not re.fullmatch(r"[\w-]{11}", vid):
                return self.reply(403, {"error": "forbidden"})
            return self.stream_video(vid)
        if self.path == "/stage":  # the Stream view: a window made for screen sharing
            with open(os.path.join(HERE, "stage.html"), "rb") as f:
                return self.reply(200, f.read().replace(b"{{PAGE_KEY}}", PAGE_KEY.encode()), "text/html; charset=utf-8")
        if self.headers.get("X-Key") != PAGE_KEY:
            return self.reply(403, {"error": "forbidden"})
        if self.path.startswith("/api/lyrics?"):
            video = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("id", [""])[0]
            try:
                return self.reply(200, bot_call(f"/lyrics?id={urllib.parse.quote(video)}", timeout=15) if bot["pid"] else {})
            except OSError:
                return self.reply(200, {})
        if self.path in ("/api/status", "/api/status?stage=1"):
            last_poll[0] = time.monotonic()
            return self.reply(200, status(stage=self.path.endswith("stage=1")))
        if self.path == "/api/settings":
            return self.reply(200, {"settings": settings.load(), "defaults": settings.DEFAULTS, "ranges": settings.RANGES})
        if self.path == "/api/knowledge":
            return self.reply(200, {"files": knowledge_files(), "folder": knowledge_dir()})
        self.reply(404, {"error": "not found"})

    def do_POST(self):
        importlib.reload(settings)  # same: saving with an outdated list would silently drop newer settings
        if not self.allowed() or self.headers.get("X-Key") != PAGE_KEY:
            return self.reply(403, {"error": "forbidden"})
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        except ValueError:
            return self.reply(400, {"error": "Bad request."})
        if self.path == "/api/start":
            err = start(body.get("mode", "music"))
        elif self.path == "/api/stop":
            err = stop()
        elif self.path == "/api/settings":
            try:
                cfg = settings.save(body)
            except (ValueError, TypeError) as e:
                return self.reply(400, {"error": str(e)})
            live = False
            if bot["pid"]:
                try:
                    live = bool(bot_call("/reload", {}).get("ok"))  # POST
                except OSError:
                    pass
            return self.reply(200, {"settings": cfg, "live": live})
        elif self.path == "/api/token":
            token = str(body.get("token", "")).strip()
            if len(token) < 50 or " " in token:
                return self.reply(400, {"error": "That doesn't look like a bot token. Copy it from the Bot page "
                                                 "of the Discord Developer Portal (Reset Token)."})
            save_key("token", token)
            err = None
        elif self.path == "/api/ai_key":
            key = str(body.get("key", "")).strip()
            if len(key) < 10 or " " in key:
                return self.reply(400, {"error": "That doesn't look like an API key."})
            save_key("ai_key", key)
            err = None
        elif self.path == "/api/elevenlabs_key":
            key = str(body.get("key", "")).strip()
            if len(key) < 10 or " " in key:
                return self.reply(400, {"error": "That doesn't look like an ElevenLabs API key."})
            save_key("elevenlabs_key", key)
            err = None
        elif self.path == "/api/elevenlabs_test":
            import elevenlabs
            try:
                vs = elevenlabs.voices()
            except (elevenlabs.ElevenLabsError, OSError) as e:
                return self.reply(400, {"error": str(e)})
            chosen = settings.load()["elevenlabs_voice"]
            name = next((v["name"] for v in vs if v["id"] == chosen), None) if chosen else (vs[0]["name"] if vs else None)
            if chosen and not name:
                return self.reply(400, {"error": f"Connected, but the voice ID {chosen} isn't on your account."})
            return self.reply(200, {"ok": f"Connected: {len(vs)} voices on your account. Speaking as {name}.",
                                    "voices": vs[:50]})
        elif self.path == "/api/forget_key":
            if body.get("name") not in KEY_NAMES:
                return self.reply(400, {"error": "Unknown key."})
            try:
                keyring.delete_password(KEYRING_SERVICE, body["name"])
            except keyring.errors.PasswordDeleteError:
                pass  # already gone
            saved_keys[body["name"]] = ""
            err = None
        elif self.path == "/api/voice_preview":  # a free voice saying a line, played in the app
            import tts
            vid = body.get("voice")
            if vid not in settings.PIPER_VOICES:
                return self.reply(400, {"error": "Unknown voice."})
            lang = settings.PIPER_VOICES[vid][0]
            line = "Hi! This is how I'll sound in your server." if lang == "en" else "¡Hola! Así voy a sonar en tu servidor."
            return self.reply(200, wav(tts.synth(line, vid, settings.load()["tts_speed"], lang, vid)), "audio/wav")
        elif self.path == "/api/eleven_voices":  # "mine", "es" or "bilingual"; browsing costs no credits
            import elevenlabs
            group = body.get("group")
            try:
                vs = elevenlabs.voices() if group == "mine" else elevenlabs.library(group) if group in ("es", "bilingual") else None
            except (elevenlabs.ElevenLabsError, OSError) as e:
                return self.reply(400, {"error": str(e)})
            if vs is None:
                return self.reply(400, {"error": "Unknown voice group."})
            return self.reply(200, {"voices": vs})
        elif self.path == "/api/eleven_use":  # a library voice: add it to the account, then it can be picked
            import elevenlabs
            owner, vid = str(body.get("owner", "")), str(body.get("id", ""))
            if not re.fullmatch(r"[A-Za-z0-9]{1,80}", owner) or not re.fullmatch(r"[A-Za-z0-9]{1,40}", vid):
                return self.reply(400, {"error": "Unknown voice."})
            try:
                return self.reply(200, {"id": elevenlabs.add_voice(owner, vid, str(body.get("name", "Voice")))})
            except (elevenlabs.ElevenLabsError, OSError) as e:
                return self.reply(400, {"error": str(e)})
        elif self.path == "/api/signin":  # YouTube: a Chrome / Edge window to sign in, see stage-shell/main.js
            if not os.path.exists(ELECTRON):
                return self.reply(400, {"error": "Signing in needs the app window (Electron); run the setup again."})
            if not (signing_in["proc"] and signing_in["proc"].poll() is None):
                signing_in["proc"] = subprocess.Popen([ELECTRON, os.path.join(HERE, "stage-shell"), "--signin=youtube"])
            err = None
        elif self.path == "/api/signout":
            try:
                os.remove(YT_LOGIN)  # the Stream view notices and forgets the login
            except FileNotFoundError:
                pass
            err = None
        elif self.path in ("/api/knowledge_save", "/api/knowledge_delete"):
            name, text = str(body.get("name", "")).strip(), str(body.get("text", ""))
            if not KNOWLEDGE_NAME.fullmatch(name):
                return self.reply(400, {"error": "Name the file with letters, numbers, spaces or dashes, ending in .md or .txt."})
            path = os.path.join(knowledge_dir(), name)
            if self.path.endswith("delete"):
                try:
                    os.remove(path)
                except FileNotFoundError:
                    pass
            elif len(text) > 200_000:
                return self.reply(400, {"error": "That's too long for one file (200,000 characters max). Split it up."})
            else:
                os.makedirs(knowledge_dir(), exist_ok=True)
                with open(path, "w", encoding="utf-8") as f:
                    f.write(text)
            return self.reply(200, {"files": knowledge_files()})
        elif self.path == "/api/bye":
            bye[0] = time.monotonic()
            err = None
        elif self.path == "/api/open_stage":
            open_stage()
            err = None
        elif self.path == "/api/ai_test":
            r = ai_test()
            return self.reply(400 if r.get("error") else 200, r)
        elif self.path == "/api/action":
            if not bot["pid"]:
                return self.reply(400, {"error": "The bot is off."})
            try:
                r = bot_call("/action", body, timeout=15)  # "add" may expand a whole playlist
            except OSError:
                return self.reply(503, {"error": "The bot isn't connected to Discord yet."})
            return self.reply(400 if r.get("error") else 200, r)
        else:
            return self.reply(404, {"error": "not found"})
        self.reply(400 if err else 200, {"error": err} if err else {"ok": True})


ELECTRON = os.environ.get("ASSISTANT_ELECTRON") or os.path.join(os.path.expanduser("~"), ".cache", "discord-music-bot", "electron", "node_modules", "electron",
                        "dist", "electron.exe" if WINDOWS else "Electron.app/Contents/MacOS/Electron")
MAC_APP = os.path.expanduser("~/Applications/Discord AI Assistant.app")  # made by make-mac-app.sh
# browsers that can open the app as its own window (--app); Chromium-based, for the flags below
BROWSERS = [r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"] if WINDOWS else \
           ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser"]


def open_stage():
    """The Stream view: in the Electron window when it's installed (it plays every YouTube video), else a browser."""
    if os.path.exists(ELECTRON):
        return subprocess.Popen([ELECTRON, os.path.join(HERE, "stage-shell"), f"http://127.0.0.1:{PORT}/stage"])
    return open_window("/stage", "1600,900", autoplay=True)


def open_window(path: str = "/", size: str = "1200,840", autoplay: bool = False):
    url = f"http://127.0.0.1:{PORT}{path}"
    if path == "/" and not WINDOWS and os.path.isdir(MAC_APP):  # the Mac app: its own name and icon in the Dock
        return subprocess.Popen(["open", MAC_APP])
    if path == "/" and os.path.exists(ELECTRON):  # the app in its own window (same Electron as the Stream view)
        return subprocess.Popen([ELECTRON, os.path.join(HERE, "stage-shell"), url])
    for edge in BROWSERS:
        if os.path.exists(edge):
            # autoplay: videos the AI puts up should start with sound, without someone clicking the window first
            # autoplay also marks the Stream view: keep drawing it while covered, or Discord's share goes black
            # (the browser only honours these when no other window of it is open)
            extra = ["--autoplay-policy=no-user-gesture-required", "--disable-features=CalculateNativeWinOcclusion",
                     "--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding"] if autoplay else []
            return subprocess.Popen([edge, f"--app={url}", f"--window-size={size}", *extra])
    import webbrowser
    webbrowser.open(url)


fetching = {"text": None}  # what the first-start model download is doing, or None


def fetch_models():
    """First start of the downloaded app: get the speech models (setup-mac.sh does this for a copy set up by hand)."""
    try:
        models.download(progress=lambda t: fetching.update(text=t))
        fetching["text"] = None
    except OSError as e:  # no internet, disk full: say so, try again next start
        fetching["text"] = f"Couldn't download the voice models ({e}); check the internet and reopen the app."


def first_start():
    if settings.DATA != HERE and not os.path.isdir(kb := os.path.join(settings.DATA, "knowledge")):
        import shutil
        shutil.copytree(os.path.join(HERE, "knowledge"), kb)  # the example knowledge file, yours to replace
    if models.missing():
        fetching["text"] = "Setting up the voice models…"
        threading.Thread(target=fetch_models, daemon=True).start()


def idle_exit(server):
    """Quit the app once its windows are closed. The bot keeps running; reopening reconnects."""
    while True:
        time.sleep(5)
        if app_closed(now := time.monotonic()):
            why = "a window said it was closing" if bye[0] > last_poll[0] else "no window checked in for 30 min"
            with open(os.path.join(settings.LOG_DIR, "launcher.log"), "a", encoding="utf-8") as f:
                f.write(f"{time.ctime()} app quit: {why} ({now - last_poll[0]:.0f}s since the last check-in)\n")
            server.shutdown()
            return


def app_closed(now: float) -> bool:
    # a window said goodbye and none polled since (a reload polls again within a second or two). Plain silence only
    # counts after 30 min: browsers slow or pause background windows, and quitting under one broke every button
    return (bye[0] > last_poll[0] and now - bye[0] > 10) or now - last_poll[0] > 1800


if __name__ == "__main__":
    serve_only = "--serve-only" in sys.argv  # started by Discord AI Assistant.app, which shows the window itself
    if app_open():  # app already open: just show another window
        if not serve_only:
            open_window()
        sys.exit()
    reattach()
    first_start()
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    threading.Thread(target=idle_exit, args=(server,), daemon=True).start()
    if not serve_only:
        open_window()
    server.serve_forever()
