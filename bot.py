"""Discord music bot: plays YouTube links/searches and Spotify links (matched to YouTube)."""
import asyncio, functools, io, ipaddress, json, logging, os, random, re, socket, subprocess, sys, threading, time
import urllib.parse, urllib.request
from collections import defaultdict, deque

import discord
import numpy as np
import yt_dlp

import settings
from discord.ext import commands

# Discord voice needs libopus. Windows: discord ships it. Mac: discord's lookup misses Homebrew's folder, and the
# downloaded app brings its own (bin/, next to ffmpeg)
for _opus in (os.path.join(os.path.dirname(os.path.abspath(__file__)), "bin", "libopus.dylib"),
              "/opt/homebrew/lib/libopus.dylib", "/usr/local/lib/libopus.dylib"):
    if sys.platform == "darwin" and not discord.opus.is_loaded() and os.path.exists(_opus):
        discord.opus.load_opus(_opus)

# flat extraction = metadata only (fast); the actual download happens in audio_source()
YDL_FLAT = yt_dlp.YoutubeDL({"quiet": True, "extract_flat": "in_playlist", "noplaylist": True,
                             "js_runtimes": {"node": {}}})  # YouTube needs a JS runtime; yt-dlp only auto-detects deno
YDL_LOCK = threading.Lock()  # one YoutubeDL object isn't thread-safe; lookups run in threads (prefetch, .play, app)
SPOTIFY_RE = re.compile(r"open\.spotify\.com/(?:intl-\w+/)?(track|album|playlist)/(\w+)")

queues: dict[int, deque[str]] = defaultdict(deque)  # guild id -> search strings / urls

# Settings live in config.json (see settings.py for the list); the app edits them while the bot runs.
CONFIG: dict = {}
reload_hooks: list = []  # called after CONFIG changes (the voice add-on reloads its wake word)


def load_config():
    CONFIG.update(settings.load())
    if not CONFIG["intros"]:
        CONFIG["intros"] = [""]
    for hook in reload_hooks:
        hook()


load_config()


ACCENT, PAUSED, DONE, ERROR = 0xE91E63, 0xF1B232, 0x2B2D31, 0xED4245  # embed side-bar colors


def say(dest: discord.abc.Messageable, text: str, error: bool = False, view: discord.ui.View | None = None):
    """Every bot message: a small card that starts with one of the intro phrases (bold), maybe with buttons."""
    intro = random.choice(CONFIG["intros"])
    return dest.send(embed=discord.Embed(description=f"**{intro}** {text}" if intro else text,
                                         color=ERROR if error else ACCENT), **({"view": view} if view else {}))


def spotify_queries(kind: str, sid: str) -> list[str]:
    # shortcut: scrapes Spotify's public embed page (no API key); switch to spotipy if Spotify changes it
    req = urllib.request.Request(f"https://open.spotify.com/embed/{kind}/{sid}", headers={"User-Agent": "Mozilla/5.0"})
    html = urllib.request.urlopen(req, timeout=10).read().decode()
    data = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', html).group(1)
    entity = json.loads(data)["props"]["pageProps"]["state"]["data"]["entity"]
    if kind == "track":
        return [f"{entity['name']} {' '.join(a['name'] for a in entity['artists'])} audio"]
    return [f"{t['title']} {t['subtitle']} audio" for t in entity["trackList"]]


def expand(query: str) -> list[str]:
    """Turn user input into a list of things yt-dlp can resolve later."""
    if m := SPOTIFY_RE.search(query):
        return spotify_queries(*m.groups())
    if "list=" in query and "youtube" in query:
        with YDL_LOCK:
            info = YDL_FLAT.extract_info(query, download=False)
        return [e["url"] for e in info.get("entries", []) if e.get("url")]
    return [query]


def resolve(item: str) -> dict:
    """Video page url, title and the details shown on the now-playing card, for a url or search text."""
    with YDL_LOCK:
        info = YDL_FLAT.extract_info(item if "://" in item else f"ytsearch1:{item}", download=False)
    if "entries" in info:  # search result
        info = info["entries"][0]
    return {"url": info.get("webpage_url") or info["url"], "title": info.get("title", item), "id": info.get("id"),
            "duration": info.get("duration"), "channel": info.get("channel") or info.get("uploader"),
            "views": info.get("view_count")}


class Download:
    """A song's compressed audio, kept in memory as yt-dlp downloads it (about 1 MB a minute), so it can be
    played again from any point: that's how seek / rewind work without asking YouTube (and waiting) again."""

    def __init__(self, page_url: str):
        # yt-dlp does the download (YouTube 403s plain ffmpeg requests); errors go to ytdlp.log
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "yt_dlp", "-q", "--js-runtimes", "node", "-f", "bestaudio/best", "-o", "-", page_url],
            stdout=subprocess.PIPE, stderr=open(os.path.join(settings.LOG_DIR, "ytdlp.log"), "a"))
        self.buf, self.done, self.cond = bytearray(), False, threading.Condition()
        threading.Thread(target=self._pull, daemon=True).start()

    def _pull(self):
        try:
            while chunk := self.proc.stdout.read1(65536):
                with self.cond:
                    self.buf += chunk
                    self.cond.notify_all()
        finally:
            with self.cond:
                self.done = True
                self.cond.notify_all()

    def reader(self):
        return _Reader(self)

    def close(self):
        if self.proc.poll() is None:
            self.proc.kill()


class _Reader:
    """Reads a Download from the start, waiting for bytes that haven't arrived yet (what ffmpeg's pipe input wants)."""

    def __init__(self, dl: Download):
        self.dl, self.pos = dl, 0

    def read(self, n: int = 65536) -> bytes:
        d = self.dl
        with d.cond:
            d.cond.wait_for(lambda: len(d.buf) > self.pos or d.done)
            out = bytes(d.buf[self.pos:self.pos + (n if n and n > 0 else 65536)])
        self.pos += len(out)
        return out


def audio_source(page_url: str) -> discord.AudioSource:
    """Blocks until audio actually flows (~8 s: YouTube makes yt-dlp sleep 5 s first), so call it in a thread."""
    return pcm_from(Download(page_url))


def pcm_from(dl: Download, start: float = 0.0) -> discord.AudioSource:
    """Playable audio from a download, starting `start` seconds in (ffmpeg decodes up to there: ~1 s per hour)."""
    src = discord.FFmpegPCMAudio(dl.reader(), pipe=True, options=f"-vn -ss {start:.2f}" if start else "-vn")
    # the player's clock starts at vc.play(); if the first frame is late it "catches up" by bursting
    # frames that Discord drops, which is why songs started a few seconds in. So wait for it here.
    first = [src.read()]
    src.frames = round(start / 0.02)  # one per 20 ms actually played (pauses don't read) -> the card's progress bar
    src.download = dl

    def read():
        src.frames += 1
        return first.pop() if first else discord.FFmpegPCMAudio.read(src)

    src.read = read
    return src


log = logging.getLogger("discord.bot")
FRAME = 3840  # 20 ms of 48 kHz stereo int16


class Interruptible(discord.AudioSource):
    """Wraps what's playing so a chime or a spoken reply can cut in (music pauses for it, then continues),
    and so the voice add-on can hold the music while someone gives a command."""

    def __init__(self, src: discord.AudioSource):
        self.src, self.hold, self.inject = src, False, b""
        self.overlay = None  # a sound mixed *on top* of the music (the thinking tone while the AI works)
        self.fade_left = self.fade_len = 0  # frames of fade-in still to apply when the music starts

    def read(self) -> bytes:
        if self.inject:
            frame, self.inject = self.inject[:FRAME], self.inject[FRAME:]
            frame = frame.ljust(FRAME, b"\0")
        elif self.hold:
            frame = b"\0" * FRAME  # silence, not b"" (that would end the song)
        else:
            src = self.src
            frame = src.read()
            if not frame and src is not self.src:  # a seek swapped the audio mid-read: not the end of the song
                frame = self.src.read()
            if self.fade_left and len(frame) == FRAME:
                gain = 1 - self.fade_left / self.fade_len
                frame = (np.frombuffer(frame, np.int16) * gain).astype(np.int16).tobytes()
                self.fade_left -= 1
        if self.overlay is not None and len(frame) == FRAME:
            mixed = np.frombuffer(frame, np.int16).astype(np.int32) + np.frombuffer(self.overlay.read(), np.int16)
            frame = np.clip(mixed, -32768, 32767).astype(np.int16).tobytes()
        return frame

    def is_opus(self) -> bool:
        return False

    def seek(self, seconds: float):
        """Continue from `seconds` into the song. Blocks ~1 s while ffmpeg gets there, so call it in a thread;
        the old audio keeps playing until the new one is ready."""
        old = self.src
        self.src = pcm_from(old.download, max(0.0, seconds))
        old.cleanup()

    def cleanup(self):
        self.src.cleanup()
        if dl := getattr(self.src, "download", None):
            dl.close()


def _thinking_loop(gain: float) -> bytes:
    """A soft two-note "bloop" every 1.6 s: tells people the bot is working while it's otherwise silent."""
    t = np.arange(int(48000 * 0.35)) / 48000
    note = lambda hz: np.sin(2 * np.pi * hz * t) * np.exp(-t / 0.07)  # quick marimba-like decay
    loop = np.zeros(int(48000 * 1.6))
    for start, hz in ((0.0, 523.25), (0.18, 659.25)):  # C5 then E5
        i = int(48000 * start)
        loop[i:i + len(t)] += note(hz)
    return np.repeat((loop * gain * 32767).astype(np.int16), 2).tobytes()


THINKING = _thinking_loop(0.16)       # alone, in a silent channel
THINKING_OVER = _thinking_loop(0.3)   # mixed over music, so it can still be heard


class Loop(discord.AudioSource):
    def __init__(self, pcm: bytes):
        self.pcm, self.pos = pcm, 0

    def read(self) -> bytes:
        frame = (self.pcm[self.pos:] + self.pcm)[:FRAME]
        self.pos = (self.pos + FRAME) % len(self.pcm)
        return frame


events: dict[int, deque] = defaultdict(lambda: deque(maxlen=8))  # guild id -> recent actions, for the Stream view
screen: dict[int, dict] = {}  # guild id -> what the AI put on the Stream view (video / card), shown until cleared


stage_seen = [0.0]  # when the Stream view last asked for the state (every second while it's open)


def stage_open() -> bool:
    """Whether the Stream view window is open. When it isn't, nothing goes on screen: videos play as sound and
    cards, pictures and links are posted in Discord instead."""
    return time.monotonic() - stage_seen[0] < 8


def info_embed(item: dict, kind: str = "card") -> discord.Embed:
    """A Discord widget for something that would have gone on the Stream view."""
    url = item.get("url") or (f"https://www.youtube.com/watch?v={item['id']}" if item.get("id") else None)
    e = discord.Embed(title=(item.get("title") or url or "")[:256], url=url, color=ACCENT,
                      description=(item.get("text") or "")[:4000] or None)
    if kind == "image" and item.get("image"):
        e.set_image(url=item["image"])
    elif item.get("image"):
        e.set_thumbnail(url=item["image"])
    elif item.get("id"):
        e.set_image(url=f"https://i.ytimg.com/vi/{item['id']}/hqdefault.jpg")
    return e.set_footer(text=f"Asked by {item['by']}") if item.get("by") else e


screen_cards: dict[int, discord.Message] = {}  # guild id -> Discord card of the video on the Stream view


def video_card(shown: dict, done: bool = False) -> discord.Embed:
    e = discord.Embed(title=(shown.get("title") or "Video")[:256], url=f"https://www.youtube.com/watch?v={shown['id']}",
                      color=DONE if done else ACCENT)
    e.set_thumbnail(url=f"https://i.ytimg.com/vi/{shown['id']}/hqdefault.jpg")
    if done:
        return e.set_author(name="✓  Shown on screen")
    e.set_author(name="📺  On screen now", icon_url=client.user.display_avatar.url if client.user else None)
    dur = shown.get("duration")
    e.description = "  •  ".join(x for x in (f"**{shown['channel']}**" if shown.get("channel") else None,
                                            clock(dur) if dur else None) if x)
    if shown.get("paused_music"):
        e.description = (e.description + "\n" if e.description else "") + "🎵 Music paused until the video ends"
    return e.set_footer(text=f"Put on by {shown['by']}" if shown.get("by") else "")


class VideoControls(discord.ui.View):
    def __init__(self, video_id: str):
        super().__init__(timeout=None)
        close = discord.ui.Button(emoji="⏹️", label="Close video", style=discord.ButtonStyle.secondary,
                                  custom_id="bot:close_video")
        close.callback = functools.partial(press, "close_video")
        self.add_item(close)
        self.add_item(discord.ui.Button(label="Watch on YouTube", style=discord.ButtonStyle.link,
                                        url=f"https://www.youtube.com/watch?v={video_id}"))


async def post_video_card(guild: discord.Guild, channel: discord.abc.Messageable):
    """A video went on the Stream view: show it in Discord too, with a Close button."""
    await end_video_card(guild)  # a previous one, if any
    if shown := screen.get(guild.id):
        screen_cards[guild.id] = await channel.send(random.choice(CONFIG["intros"]) or None, embed=video_card(shown),
                                                    view=VideoControls(shown["id"]))


async def end_video_card(guild: discord.Guild, shown: dict | None = None):
    if (msg := screen_cards.pop(guild.id, None)) and shown:
        try:
            await msg.edit(embed=video_card(shown, done=True), view=None)
        except discord.HTTPException:
            pass


def parse_time(text: str) -> float | None:
    """'1:23', '1:02:03', '90', '1m30s', '2 min' -> seconds."""
    t = str(text).strip().lower()
    if m := re.fullmatch(r"(?:(\d+):)?(\d{1,2}):(\d{2})", t):
        return int(m[1] or 0) * 3600 + int(m[2]) * 60 + int(m[3])
    if re.fullmatch(r"\d+(?:\.\d+)?", t):
        return float(t)
    m = re.fullmatch(r"(?:(\d+)\s*h(?:ours?|rs?)?)?\s*(?:(\d+)\s*m(?:in\w*)?)?\s*(?:(\d+)\s*s(?:ec\w*)?)?", t)
    return int(m[1] or 0) * 3600 + int(m[2] or 0) * 60 + int(m[3] or 0) if m and any(m.groups()) else None


def screen_cmd(guild: discord.Guild, **cmd) -> bool:
    """Tell the Stream view to seek / change the volume of what's on screen. False when nothing playable is up."""
    if not (stage_open() and (shown := screen.get(guild.id)) and shown.get("kind") in ("video", "site")):
        return False
    shown["cmd"] = {"n": shown.get("cmd", {}).get("n", 0) + 1, **cmd}  # the page runs each new n once
    return True


async def seek_to(guild: discord.Guild, to: float | None = None, by: float | None = None) -> str:
    """Jump to a time (`to`) or forward/back (`by`, seconds): in the video on the Stream view if one is up, else the song."""
    if screen_cmd(guild, **({"seek": to} if to is not None else {"by": by})):
        return f"⏩ Video to {clock(to)}" if to is not None else \
               f"{'⏩' if by > 0 else '⏪'} Video {'forward' if by > 0 else 'back'} {clock(abs(by))}"
    np, vc = now_playing.get(guild.id), guild.voice_client
    if not np or not vc:
        return "Nothing is playing."
    info, src, _ = np
    if not hasattr(getattr(src, "src", None), "download"):
        return "Can't jump around in this one."
    target = max(0.0, to if to is not None else played_seconds(src) + by)
    if info.get("duration") and target >= info["duration"] - 1:
        skip_when_ready(guild)
        return "That's past the end of the song, so on to the next one."
    await asyncio.to_thread(src.seek, target)
    asyncio.create_task(refresh(guild))
    return f"{'⏪' if to is None and by < 0 else '⏩'} Now at {clock(target)}"


def public_url(url: str) -> bool:
    """Only http(s) addresses on the public internet: the bot must never be pointed at your PC or home network."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return False
    try:
        addrs = {a[4][0] for a in socket.getaddrinfo(parts.hostname, None)}
    except OSError:
        return False
    return all(ipaddress.ip_address(a.split("%")[0]).is_global for a in addrs)


YT_VIDEO_RE = re.compile(r"(?:youtu\.be/|youtube\.com/(?:watch\?(?:.*&)?v=|shorts/|live/))([\w-]{11})")


def video_info(url: str) -> dict:
    """One YouTube video's details, and whether YouTube files it under Music (a song) or not (a video to watch)."""
    with YDL_LOCK:
        i = YDL_FLAT.extract_info(url, download=False)
    if "entries" in i:  # a search: its top result
        i = i["entries"][0]
    return {"id": i["id"], "title": i.get("title"), "channel": i.get("channel") or i.get("uploader"),
            "duration": i.get("duration"), "music": "Music" in (i.get("categories") or [])}


async def show_on_screen(guild: discord.Guild, channel: discord.abc.Messageable, v: dict, by: str,
                         kind: str = "video", pause: bool = True):
    """Put a video (kind "video"), a live website ("site") or a picture ("image") on the Stream view.
    Things with sound pause the music until they're closed or end. Returns where it ended up (for the AI's reply).
    With the Stream view closed: a video plays as sound in the voice channel; the rest is posted in Discord."""
    if not stage_open():
        if kind == "video" and (vc := guild.voice_client):
            url = f"https://www.youtube.com/watch?v={v['id']}"
            queues[guild.id].appendleft(url)
            titles[url], requesters[url] = v.get("title") or url, by
            if vc.is_playing() or vc.is_paused():
                skip_when_ready(guild)
            else:
                asyncio.create_task(play_next(guild, channel))
            return "playing its sound in the voice channel (the Stream view isn't open)"
        await channel.send(embed=info_embed({**v, "by": by}, kind))
        return "posted in Discord (the Stream view isn't open)"
    clear_screen(guild)  # anything already up comes down first (and its Discord card is closed)
    screen[guild.id] = {**v, "kind": kind, "by": by, "pauses": pause}
    if pause and (vc := guild.voice_client) and vc.is_playing():
        vc.pause()
        screen[guild.id]["paused_music"] = True
    note(guild, f"{dict(video='📺', site='🌐', image='🖼️')[kind]} {by} put on: {v.get('title') or v.get('url')}")
    if kind == "video":
        await post_video_card(guild, channel)
    return "on the Stream view"


def show_card(guild: discord.Guild, channel, card: dict) -> dict:
    """An info card from the AI: beside the video / website if one is on (it keeps playing), else full screen.
    With the Stream view closed, it's posted in Discord instead."""
    if not stage_open():
        if channel is not None:
            asyncio.create_task(channel.send(embed=info_embed(card)))
        return card
    if (shown := screen.get(guild.id)) and shown.get("kind") in ("video", "site"):
        shown["side"] = {**card, "at": time.time()}  # the Stream view hides it again after 2 minutes
    else:
        clear_screen(guild)
        screen[guild.id] = card
    return card


def clear_screen(guild: discord.Guild) -> bool:
    """Take whatever the AI put on the Stream view down; music it paused for a video resumes."""
    shown = screen.pop(guild.id, None)
    vc = guild.voice_client
    if shown and shown.get("paused_music") and vc and vc.is_paused():
        vc.resume()
    if shown and shown.get("kind") == "video":
        asyncio.create_task(end_video_card(guild, shown))
    return bool(shown)


def note(guild: discord.Guild, text: str):
    """Log an action ("Jessy skipped") for the Stream view's activity feed."""
    events[guild.id].append({"text": text, "t": time.time()})


busy: dict[int, int] = defaultdict(int)  # guild id -> how many things are working in silence (AI, song loading)
speaking_until: dict[int, float] = {}  # guild id -> when the reply being spoken ends (for the Stream view)
hearing_hook = None  # set by bot_voice: guild id -> is someone talking to the bot right now (after the wake word)


carry: dict[int, bytes] = {}  # guild id -> rest of a spoken reply that a song switch would have cut off


def take_speech(guild_id: int, vc):
    """Before switching what's playing: keep any half-finished spoken reply, so the next song says the rest first."""
    cur = getattr(getattr(vc, "source", None), "original", getattr(vc, "source", None))
    if isinstance(cur, Interruptible) and cur.inject:
        carry[guild_id] = carry.get(guild_id, b"") + cur.inject
        cur.inject = b""


def _is_thinking(vc) -> bool:
    return getattr(getattr(vc, "source", None), "thinking", False)


def thinking(guild: discord.Guild, on: bool):
    """Count a silent job in or out; the thinking sound plays while any is running and nothing else is."""
    busy[guild.id] = max(0, busy[guild.id] + (1 if on else -1))
    vc = guild.voice_client
    if not vc or not vc.is_connected():
        return
    cur = getattr(vc.source, "original", vc.source)  # songs sit inside a volume control
    song = cur if isinstance(cur, Interruptible) and not getattr(cur, "thinking", False) else None
    if busy[guild.id]:
        if song and vc.is_playing():
            song.overlay = song.overlay or Loop(THINKING_OVER)  # music keeps going, the tone plays on top
        elif not vc.is_playing() and not vc.is_paused():
            src = Interruptible(Loop(THINKING))
            src.thinking = True
            vc.play(src)
    else:
        if song:
            song.overlay = None
        if _is_thinking(vc):
            take_speech(guild.id, vc)
            vc.stop()


async def speak(guild: discord.Guild, text: str, lang: str | None = None) -> float:
    """Say a reply out loud in the voice channel (if voice replies are on). Music pauses for it. lang: "en" / "es"
    when the caller knows it (the whole answer then keeps one accent); else the setting, else guessed from the text.
    Returns how many seconds of speech were queued (0 if nothing was said)."""
    vc = guild.voice_client
    if not CONFIG["tts_enabled"] or not vc or not vc.is_connected():
        return 0.0
    try:
        import tts
        pcm = None
        lang = lang or (CONFIG["language"] if CONFIG["language"] != "auto" else tts.language(tts.clean(text)))
        if CONFIG["tts_engine"] == "elevenlabs" and (said := tts.clean(text)):
            try:
                import elevenlabs
                voice = (CONFIG["elevenlabs_voice_es"] if lang == "es" else "") or CONFIG["elevenlabs_voice"]
                pcm = await asyncio.to_thread(elevenlabs.synth, said, voice, lang)
            except Exception as e:  # bad key, out of credits, offline: the free voice still speaks
                log.warning(f"[tts] ElevenLabs failed, using the offline voice: {e}")
        if pcm is None:
            pcm = await asyncio.to_thread(tts.synth, text, CONFIG["tts_voice"], CONFIG["tts_speed"], lang, CONFIG["tts_voice_en"])
    except Exception as e:  # missing voice files, etc.: the text reply was already sent
        log.warning(f"[tts] couldn't speak: {e}")
        return 0.0
    cur = getattr(vc.source, "original", vc.source)  # songs sit inside a volume control
    music = vc.source.volume if isinstance(vc.source, discord.PCMVolumeTransformer) and vc.is_playing() else 1.0
    gain = CONFIG["tts_volume"] / max(music, 0.05)  # speech injected into a song gets the song's volume: undo that
    pcm = np.clip(np.frombuffer(pcm, np.int16) * gain, -32768, 32767).astype(np.int16).tobytes()
    if isinstance(cur, Interruptible) and vc.is_playing():
        cur.inject += pcm  # music (or the thinking sound) pauses for the speech, then continues
    elif isinstance(cur, Interruptible) and vc.is_paused():  # paused music stays paused, but the reply is heard
        cur.hold, cur.inject = True, cur.inject + pcm  # held: the song doesn't move on while the reply plays
        vc.resume()
        asyncio.create_task(_pause_again(vc, cur))
    elif not vc.is_playing() and not vc.is_paused():
        vc.play(discord.PCMAudio(io.BytesIO(pcm)))
    else:
        return 0.0
    secs = len(pcm) / (48000 * 4)
    speaking_until[guild.id] = max(speaking_until.get(guild.id, 0), time.monotonic()) + secs
    return secs


async def _pause_again(vc, song: "Interruptible"):
    """After a reply spoken over paused music: back to paused, right where the song was."""
    while song.inject and getattr(vc.source, "original", vc.source) is song:
        await asyncio.sleep(0.1)
    if getattr(vc.source, "original", vc.source) is song and song.hold:
        if vc.is_playing():
            vc.pause()
        song.hold = False
intents = discord.Intents.default()
intents.message_content = True  # needed to read "." messages; must also be enabled in the Developer Portal
client = commands.Bot(command_prefix=lambda bot, msg: CONFIG["prefix"], intents=intents, help_command=None)


prefetched: dict[int, tuple[str, asyncio.Task]] = {}  # guild id -> (next queue item, task loading it)
loading: set[int] = set()  # guilds fetching a song right now (vc.is_playing() is still False meanwhile)


titles: dict[str, str] = {}  # queue item -> real song title, known ~1 s into a prefetch (the download takes ~9 s)


async def load(item: str) -> tuple[dict, discord.AudioSource]:
    info = await asyncio.to_thread(resolve, item)
    titles[item] = info["title"]
    log.info(f"[player] loading {info['title']!r} ({info['url']})")
    return info, Interruptible(await asyncio.to_thread(audio_source, info["url"]))


def discard(task: asyncio.Task):
    """A prefetched song we won't play (skipped past, shuffled, stopped): kill its yt-dlp/ffmpeg once loaded."""
    task.add_done_callback(lambda t: t.cancelled() or t.exception() or t.result()[1].cleanup())


def prefetch(guild_id: int):
    """Start loading the song at the front of the queue, so YouTube's wait happens during the current song."""
    q, pending = queues[guild_id], prefetched.get(guild_id)
    if pending and (not q or pending[0] != q[0]):
        discard(prefetched.pop(guild_id)[1])
        pending = None
    if q and not pending:
        prefetched[guild_id] = (q[0], asyncio.create_task(load(q[0])))


now_playing: dict[int, tuple[dict, discord.AudioSource, discord.Message]] = {}  # guild id -> current song's card
last_channel: dict[int, discord.abc.Messageable] = {}  # guild id -> text channel songs were started from (for the app)


def played_seconds(src: discord.AudioSource) -> float:
    return getattr(src, "src", src).frames * 0.02  # the voice add-on wraps the source; the count is on the inner one


def clock(s: float) -> str:
    h, m, sec = int(s) // 3600, int(s) % 3600 // 60, int(s) % 60
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


requesters: dict[str, str] = {}  # queue item -> name of who asked for it (shown on the card)
voice_hint = None  # the voice add-on sets this: guild -> footer tip about the wake word / Talk button
push_to_talk = None  # the voice add-on sets this: async (interaction) -> message; enables the 🎤 Talk button
listen_toggle = None  # the voice add-on sets this: async (interaction) -> message; enables the 👂 Listen button


def short(n: int) -> str:
    return next((f"{n / d:.1f}".rstrip("0").rstrip(".") + u for d, u in ((1e9, "B"), (1e6, "M"), (1e3, "K")) if n >= d),
                str(n))


def volume_of(guild: discord.Guild) -> int:
    if stage_open() and (shown := screen.get(guild.id)) and shown.get("pauses"):
        return shown.get("volume", 100)
    player = guild.voice_client and guild.voice_client.source
    return round(player.volume * 100) if isinstance(player, discord.PCMVolumeTransformer) else CONFIG["volume"]


def card(guild: discord.Guild, info: dict, src: discord.AudioSource, done: bool = False) -> discord.Embed:
    thumb = f"https://i.ytimg.com/vi/{info['id']}/hqdefault.jpg" if info["id"] else None
    if done:
        e = discord.Embed(title=info["title"][:256], url=info["url"], color=DONE).set_author(name="✓  Played")
        return e.set_thumbnail(url=thumb) if thumb else e
    vc = guild.voice_client
    paused = bool(vc and vc.is_paused())
    e = discord.Embed(title=info["title"][:256], url=info["url"], color=PAUSED if paused else ACCENT)
    avatar = client.user.display_avatar.url if client.user else None
    e.set_author(name="⏸  Paused" if paused else "▶  Now playing", icon_url=avatar)
    if thumb:
        e.set_thumbnail(url=thumb)
    byline = "  •  ".join(x for x in (f"**{info['channel']}**" if info["channel"] else None,
                                     f"{short(info['views'])} views" if info["views"] else None) if x)
    elapsed, total = played_seconds(src), info["duration"]
    bar = ""
    if total:
        n = min(int(elapsed / total * 16), 15)
        bar = f"`{clock(elapsed)}`  {'━' * n}●{'─' * (15 - n)}  `{clock(total)}`"
    e.description = "\n\n".join(x for x in (byline, bar) if x)
    if q := queues[guild.id]:
        name = titles.get(q[0], q[0])  # real title once the prefetch looked it up, else the search text
        e.add_field(name="Up next", value=name[:90] + (f"  *(+{len(q) - 1} more)*" if len(q) > 1 else ""), inline=False)
    footer = [f"🔊 {volume_of(guild)}%", f"Requested by {info['requested_by']}" if info.get("requested_by") else None]
    return e.set_footer(text="  ·  ".join(f for f in footer if f))


def queue_embed(guild: discord.Guild) -> discord.Embed:
    q, np = list(queues[guild.id]), now_playing.get(guild.id)
    name = lambda it: titles.get(it) or ("*loading the title…*" if it.startswith("http") else it)  # never a raw link
    lines = [f"`{i + 1:>2}`  {name(it)[:70]}" for i, it in enumerate(q[:15])]
    e = discord.Embed(title="📜  Queue", color=ACCENT,
                      description="\n".join(lines) or f"Empty. Add songs with `{CONFIG['prefix']}play` or ask the AI.")
    if np:
        e.add_field(name="▶ Now playing", value=np[0]["title"][:100], inline=False)
    if len(q) > 15:
        e.set_footer(text=f"…and {len(q) - 15} more ({len(q)} songs)")
    return e


def repeat_current(guild: discord.Guild, times: int = 1) -> str | None:
    """Play the current song again after it ends. Returns its title, or None if nothing is playing."""
    if not (np := now_playing.get(guild.id)):
        return None
    info = np[0]
    queues[guild.id].extendleft([info["url"]] * times)
    titles[info["url"]] = info["title"]
    if info.get("requested_by"):
        requesters[info["url"]] = info["requested_by"]
    prefetch(guild.id)
    return info["title"]


async def refresh(guild: discord.Guild):
    if np := now_playing.get(guild.id):
        try:
            await np[2].edit(embed=card(guild, np[0], np[1]))
        except discord.HTTPException:
            pass  # card deleted or rate-limited; the next tick tries again


async def tick(guild: discord.Guild, src: discord.AudioSource):
    while True:
        await asyncio.sleep(max(5, CONFIG["card_refresh"]))  # Discord rate-limits edits
        if (now_playing.get(guild.id) or (None, None))[1] is not src:
            return  # song changed
        await refresh(guild)


async def finish(guild: discord.Guild, src: discord.AudioSource):
    """Song ended: shrink its card to a 'Played' entry without buttons."""
    if (np := now_playing.get(guild.id)) and np[1] is src:
        del now_playing[guild.id]
        try:
            await np[2].edit(embed=card(guild, np[0], src, done=True), view=None)
        except discord.HTTPException:
            pass


cancelled: set[int] = set()  # guilds where Stop was pressed while a song was still loading


def stop_music(guild: discord.Guild):
    """Music off and queue cleared; the bot stays in the voice channel."""
    queues[guild.id].clear()
    if guild.id in loading:
        cancelled.add(guild.id)  # the song being fetched right now mustn't start when it arrives
    if vc := guild.voice_client:
        vc.stop()  # -> after() finds an empty queue, so nothing else starts


EMPTY_LEAVE = 30.0  # seconds alone in a voice channel before leaving (a quick drop-out and rejoin doesn't count)
leaving: dict[int, asyncio.Task] = {}  # guild id -> the countdown to leave


def people_in(channel, guild) -> int:
    """People in a voice channel, from Discord's voice states (no members intent needed). Bots don't count; someone
    the bot doesn't know yet does."""
    me = getattr(client.user, "id", None)
    return sum(uid != me and not getattr(guild.get_member(uid), "bot", False) for uid in channel.voice_states)


@client.listen("on_voice_state_update")
async def leave_when_alone(member, before=None, after=None):
    """Someone joined, left or moved: if the bot's voice channel now has nobody in it, leave after EMPTY_LEAVE."""
    guild = member.guild
    vc = guild.voice_client
    if not vc or not getattr(vc, "channel", None):
        return
    if people_in(vc.channel, guild):
        if task := leaving.pop(guild.id, None):
            task.cancel()  # someone's back
    elif guild.id not in leaving:
        leaving[guild.id] = asyncio.create_task(_leave_if_still_alone(guild))


async def _leave_if_still_alone(guild: discord.Guild):
    try:
        await asyncio.sleep(EMPTY_LEAVE)
        vc = guild.voice_client
        if vc and getattr(vc, "channel", None) and not people_in(vc.channel, guild):
            log.info("[player] everyone left the voice channel: leaving")
            note(guild, f"👋 Left {vc.channel.name}: everyone else had left")
            stop_music(guild)
            clear_screen(guild)
            await vc.disconnect()  # also ends listening and posts meeting notes in progress (bot_voice)
    finally:
        if leaving.get(guild.id) is asyncio.current_task():
            leaving.pop(guild.id)


def skip_when_ready(guild: discord.Guild):
    """Skip without a silent gap: the current song keeps playing until the next one has loaded
    (YouTube makes that take ~8-15 s), then it switches straight over."""
    vc, np = guild.voice_client, now_playing.get(guild.id)
    if not vc:
        return
    if not queues[guild.id] or not np or not (vc.is_playing() or vc.is_paused()):
        return vc.stop()  # nothing to wait for
    prefetch(guild.id)  # starts loading the next song, or reuses the preload that's already done
    current = np[1]

    def switch(_):
        if (now := now_playing.get(guild.id)) and now[1] is current and guild.voice_client:
            take_speech(guild.id, guild.voice_client)  # the bot finishes its sentence before the next song
            guild.voice_client.stop()  # still on the song we meant to skip -> after() plays the loaded one

    if pending := prefetched.get(guild.id):
        pending[1].add_done_callback(switch)
    else:
        vc.stop()


def shuffle_queue(guild_id: int) -> int:
    q = queues[guild_id]
    items = list(q)
    random.shuffle(items)
    q.clear()
    q.extend(items)
    return len(items)


async def press(action: str, interaction: discord.Interaction):
    guild, vc = interaction.guild, interaction.guild.voice_client
    if action == "queue":  # just looking: anyone may, and only they see it
        return await interaction.response.send_message(embed=queue_embed(guild), ephemeral=True)
    if action == "help":
        return await interaction.response.send_message(embed=help_embed(), ephemeral=True)
    if action == "more":
        return await interaction.response.send_message(
            embed=discord.Embed(description="Every control. Only you can see this.", color=ACCENT),
            view=Controls(MORE, guild), ephemeral=True)
    voice = getattr(interaction.user, "voice", None)
    if not vc or not voice or voice.channel != vc.channel:  # no remote-controlling from outside the channel
        return await interaction.response.send_message(
            f"{random.choice(CONFIG['intros'])} Join the bot's voice channel to use the buttons.", ephemeral=True)
    if action == "add":
        return await interaction.response.send_modal(song_modal())
    who = getattr(interaction.user, "display_name", "Someone")
    words = {"toggle": "paused / resumed", "skip": "skipped", "stop": "stopped the music", "shuffle": "shuffled the queue",
             "repeat": "repeated the song", "vol_up": "turned it up", "vol_down": "turned it down", "leave": "sent me away",
             "rewind": "rewound 15 s", "forward": "skipped ahead 30 s"}
    if action in words:
        note(guild, f"{who} {words[action]}")
    await interaction.response.defer()
    if action == "listen":
        msg = await listen_toggle(interaction)
        await update_panel(guild)
        return await interaction.followup.send(msg, ephemeral=True)
    if action == "leave":
        return await app_action(guild, {"action": "leave"})
    if action == "close_video":
        if clear_screen(guild):
            note(guild, f"{who} closed the video")
        return
    if action == "tts":
        settings.save({"tts_enabled": not CONFIG["tts_enabled"]})
        load_config()  # through the loader, so empty reply phrases stay safe
        await update_panel(guild)
        return await interaction.followup.send(
            "🗣️ I'll say my AI replies out loud." if CONFIG["tts_enabled"] else "🔈 Voice replies off, text only.",
            ephemeral=True)
    if action == "talk":
        msg = await push_to_talk(interaction) if push_to_talk else \
            "Push-to-talk needs the bot started as **Chat + voice** (in the app)."
        return await interaction.followup.send(msg, ephemeral=True)
    if action in ("rewind", "forward"):
        await seek_to(guild, by=-15 if action == "rewind" else 30)
    elif action in ("vol_down", "vol_up"):
        await app_action(guild, {"action": "volume", "value": volume_of(guild) + (20 if action == "vol_up" else -20)})
    elif action == "repeat":
        repeat_current(guild)
    elif action == "toggle":
        vc.resume() if vc.is_paused() else vc.pause()
    elif action == "skip":
        skip_when_ready(guild)  # -> after() -> next song and a new card
    elif action == "shuffle":
        shuffle_queue(guild.id)
        if vc.is_playing() or vc.is_paused():
            prefetch(guild.id)
    elif action == "stop":
        stop_music(guild)
    await refresh(guild)


BUTTONS = {  # action -> (emoji, label, style)
    "toggle": ("⏯️", None, "secondary"), "skip": ("⏭️", None, "secondary"), "shuffle": ("🔀", None, "secondary"),
    "stop": ("⏹️", None, "secondary"), "vol_down": ("🔉", None, "secondary"), "vol_up": ("🔊", None, "secondary"),
    "repeat": ("🔁", None, "secondary"), "queue": ("📜", "Queue", "secondary"), "talk": ("🎤", "Talk", "success"),
    "add": ("➕", "Add song", "primary"), "listen": ("👂", "Listen", "secondary"), "more": (None, "More ▾", "secondary"),
    "leave": ("🚪", "Leave", "secondary"), "help": ("❔", "Help", "secondary"),
    "tts": ("🗣️", "Voice replies: on", "secondary"),
    "rewind": ("⏪", None, "secondary"), "forward": ("⏩", None, "secondary"),
}
CARD = [["toggle", "skip", "stop", "talk", "more"]]  # on each song: one tidy row; everything else is under More
PANEL = [["add", "talk", "listen", "queue", "more"], ["tts"]]  # when nothing is playing
MORE = [["toggle", "skip", "stop", "shuffle", "repeat"], ["rewind", "forward", "vol_down", "vol_up", "queue"],
        ["add", "talk", "listen", "tts", "leave"], ["help"]]


class Controls(discord.ui.View):
    def __init__(self, layout=CARD, guild: discord.Guild | None = None):
        super().__init__(timeout=None)
        listening = bool(guild and guild.voice_client and getattr(guild.voice_client, "is_recording", bool)())
        for row, actions in enumerate(layout):
            for action in actions:
                if action == "talk" and not push_to_talk and layout is CARD:
                    action = "queue"  # Music mode: the card's 4th button shows the queue instead
                elif action in ("talk", "listen") and not push_to_talk:
                    continue  # voice buttons only in Chat + voice mode
                emoji, label, style = BUTTONS[action]
                if action == "listen" and listening:
                    emoji, label = "🔇", "Stop listening"
                if action == "tts" and not CONFIG["tts_enabled"]:
                    emoji, label = "🔈", "Voice replies: off"
                b = discord.ui.Button(emoji=emoji, label=label, style=getattr(discord.ButtonStyle, style), row=row,
                                      custom_id=f"bot:{action}")  # fixed id: still works after a restart (see Buttons)
                # plain callback(interaction): the @discord.ui.button signature differs between discord.py and py-cord
                b.callback = functools.partial(press, action)
                self.add_item(b)


def help_embed() -> discord.Embed:
    p = CONFIG["prefix"]
    cmds = ["join", "play <song or link>", "add <song or link>", "watch <video or link>", "seek <1:23>", "ff [secs]",
            "rewind [secs]", "volume <0-200>", "skip", "pause", "resume", "stop", "leave", "shuffle", "queue",
            "panel"]
    if push_to_talk:
        cmds += ["listen", "unlisten", "notes [stop]"]
    if CONFIG["ai_enabled"]:
        cmds.append("ai <anything>")
    e = discord.Embed(title="❔  Commands", color=ACCENT, description="  ".join(f"`{p}{c}`" for c in cmds))
    e.add_field(name="👋 Start here", inline=False,
                value=f"Join a voice channel, then type `{p}join`: I come into your call and post the controls."
                      + (f" Then `{p}listen` (or 👂) so you can talk to me." if push_to_talk else ""))
    if push_to_talk:
        e.add_field(name="🎙️ Voice", inline=False,
                    value=f'Say "{CONFIG["wake_word"]}" then play / skip / pause / stop…, or tap 🎤 Talk.')
    if CONFIG["ai_enabled"]:
        e.add_field(name="🤖 AI", inline=False, value="@mention me or ask by voice: \"make a playlist like…\", "
                                                       "\"pon música bélica\", \"súbele\", \"guarda esto como gym\"")
        e.add_field(name="🧠 Assistant", inline=False,
                    value="\"what did I miss in #general?\", \"what's our refund policy?\" (from the knowledge base), "
                          "\"remind us Friday 3pm to send invoices\"" + (f", `{p}notes` for meeting notes" if push_to_talk else ""))
    return e


class Buttons(discord.ui.View):
    """Every button, registered at start-up: Discord matches a press by its custom_id, so buttons on cards and panels
    posted before a restart keep working instead of failing with "didn't respond in time"."""

    def __init__(self):
        super().__init__(timeout=None)
        for i, action in enumerate([*BUTTONS, "close_video"]):
            b = discord.ui.Button(label=action, custom_id=f"bot:{action}", row=i // 5)
            b.callback = functools.partial(press, action)
            self.add_item(b)


panel_msgs: dict[int, discord.Message] = {}  # guild id -> the current control panel (only one is kept)


def panel_embed(guild: discord.Guild) -> discord.Embed:
    vc, q = guild.voice_client, queues[guild.id]
    lines = [f"🔈 In **{vc.channel.name}**" if vc else "Not in a voice channel"]
    if voice_hint:
        lines.append(voice_hint(guild))
    lines.append(f"📜 {len(q)} song{'s' * (len(q) != 1)} queued" if q else "📜 Queue is empty, tap ➕ Add song")
    e = discord.Embed(title=f"🎛️  {client.user.display_name if client.user else 'AI Assistant'}",
                      description="\n".join(lines), color=ACCENT)
    return e.set_footer(text="More ▾ shows every control")


async def post_panel(guild: discord.Guild, channel: discord.abc.Messageable):
    """Buttons for when no song card is up (just joined, queue ran out). Replaces the previous panel."""
    if old := panel_msgs.pop(guild.id, None):
        try:
            await old.delete()
        except discord.HTTPException:
            pass
    panel_msgs[guild.id] = await channel.send(random.choice(CONFIG["intros"]) or None, embed=panel_embed(guild),
                                              view=Controls(PANEL, guild))


async def update_panel(guild: discord.Guild):
    if msg := panel_msgs.get(guild.id):
        try:
            await msg.edit(embed=panel_embed(guild), view=Controls(PANEL, guild))
        except discord.HTTPException:
            pass


async def add_from_box(interaction: discord.Interaction, query: str):
    """➕ Add song: same as typing .play <query>."""
    await interaction.response.defer()
    guild, channel = interaction.guild, interaction.channel
    try:
        items = await asyncio.to_thread(expand, query.strip())
    except Exception as e:
        return await say(channel, f"Couldn't read that link: {e}", error=True)
    queues[guild.id].extend(items)
    requesters.update(dict.fromkeys(items, interaction.user.display_name))
    await say(channel, f"Queued {len(items)} track(s)." if len(items) > 1 else f"Queued `{query.strip()}`.")
    vc = guild.voice_client
    if vc and not vc.is_playing() and not vc.is_paused():
        await play_next(guild, channel)
    else:
        prefetch(guild.id)
        await refresh(guild)


def song_modal() -> discord.ui.Modal:
    label, hint = "Song, YouTube link or Spotify link", "Ella Baila Sola Peso Pluma"
    if hasattr(discord.ui, "InputText"):  # py-cord
        class SongBox(discord.ui.Modal):
            def __init__(self):
                super().__init__(title="Add a song")
                self.add_item(discord.ui.InputText(label=label, placeholder=hint, max_length=300))

            async def callback(self, interaction):
                await add_from_box(interaction, self.children[0].value)
    else:  # discord.py
        class SongBox(discord.ui.Modal, title="Add a song"):
            query = discord.ui.TextInput(label=label, placeholder=hint, max_length=300)

            async def on_submit(self, interaction):
                await add_from_box(interaction, self.query.value)
    return SongBox()


async def play_next(guild: discord.Guild, channel: discord.abc.Messageable):
    if guild.id in loading:  # a second .play while the first song is still loading
        return
    loading.add(guild.id)
    cancelled.discard(guild.id)  # a Stop from an earlier load that ended in an error
    silent_load = False
    try:
        while (vc := guild.voice_client) and (q := queues[guild.id]):
            item = q.popleft()
            pending = prefetched.pop(guild.id, None)
            if pending and pending[0] != item:  # queue changed since we prefetched
                discard(pending[1])
                pending = None
            if not (pending and pending[1].done()) and not silent_load:
                silent_load = True
                thinking(guild, True)  # nothing to hear while YouTube makes us wait
            try:
                info, source = await (pending[1] if pending else load(item))
                info = {**info, "requested_by": requesters.get(item)}
                break
            except Exception as e:
                await say(channel, f"Couldn't play `{item}`: {e}", error=True)
        else:  # nothing left to play
            if pending := prefetched.pop(guild.id, None):
                discard(pending[1])
            if vc and vc.is_connected():
                asyncio.create_task(post_panel(guild, channel))  # the song card's buttons are gone; keep some up
            return
    finally:
        loading.discard(guild.id)
        if silent_load:
            thinking(guild, False)
    if guild.id in cancelled or not vc.is_connected():  # Stop or Leave while it was loading
        cancelled.discard(guild.id)
        return source.cleanup()
    if _is_thinking(vc):
        take_speech(guild.id, vc)
        vc.stop()  # the AI may still be busy, but the song takes over from the thinking sound
    while vc.is_playing():  # only the voice add-on's 0.25 s chime can be playing here
        await asyncio.sleep(0.05)

    started, title = time.monotonic(), info["title"]

    async def ended():
        await finish(guild, source)
        await play_next(guild, channel)

    def after(err):
        log.info(f"[player] finished {title!r} after {time.monotonic() - started:.1f}s, error={err!r}")
        asyncio.run_coroutine_threadsafe(ended(), client.loop)

    log.info(f"[player] starting {title!r} in #{vc.channel}")
    note(guild, f"▶ {title}" + (f"  ·  requested by {info['requested_by']}" if info.get("requested_by") else ""))
    last_channel[guild.id] = channel
    source.inject = carry.pop(guild.id, b"")  # finish a cut-off sentence first...
    source.fade_left = source.fade_len = 75 if source.inject else 25  # ...then fade the song in (1.5 s / 0.5 s)
    vc.play(discord.PCMVolumeTransformer(source, volume=CONFIG["volume"] / 100), after=after)
    if (shown := screen.get(guild.id)) and shown.get("pauses"):
        vc.pause()  # never two things with sound at once; it resumes when the video is closed or ends
        shown["paused_music"] = True
    if busy[guild.id]:
        source.overlay = Loop(THINKING_OVER)  # the AI is still working: keep the tone going over the new song
    prefetch(guild.id)
    msg = await channel.send(random.choice(CONFIG["intros"]) or None, embed=card(guild, info, source), view=Controls())
    now_playing[guild.id] = (info, source, msg)
    asyncio.create_task(tick(guild, source))


async def connect(ctx: commands.Context) -> discord.VoiceClient | None:
    if not ctx.author.voice:
        await say(ctx, "Join a voice channel first.")
        return None
    channel = ctx.author.voice.channel
    if vc := ctx.voice_client:
        await vc.move_to(channel)
        return vc
    return await channel.connect()


@client.command()
async def play(ctx: commands.Context, *, query: str):
    """.play <song/link>: plays it now (the current song switches over once it has loaded)."""
    await queue_up(ctx, query, now=True)


@client.command()
async def add(ctx: commands.Context, *, query: str):
    """.add <song/link>: adds it to the end of the queue."""
    await queue_up(ctx, query, now=False)


@client.command(name="seek", aliases=["jump"])
async def seek_cmd(ctx: commands.Context, *, when: str):
    """.seek 1:23: jump to a time, in the song or in the video on the Stream view."""
    if (t := parse_time(when)) is None:
        return await say(ctx, f"Use a time like `{CONFIG['prefix']}seek 1:23`.")
    await say(ctx, await seek_to(ctx.guild, to=t))


@client.command(name="ff", aliases=["forward"])
async def ff_cmd(ctx: commands.Context, *, amount: str = "30"):
    """.ff [seconds]: skip ahead (30 s unless you say), in the song or the video on screen."""
    await say(ctx, await seek_to(ctx.guild, by=parse_time(amount) or 30))


@client.command(name="rewind", aliases=["rw"])
async def rewind_cmd(ctx: commands.Context, *, amount: str = "15"):
    """.rewind [seconds]: go back (15 s unless you say)."""
    await say(ctx, await seek_to(ctx.guild, by=-(parse_time(amount) or 15)))


@client.command(name="volume", aliases=["vol"])
async def volume_cmd(ctx: commands.Context, *, level: str = ""):
    """.volume 80 / +20 / -20: the music's volume (or the video's, while one is on screen)."""
    cur = volume_of(ctx.guild)
    if not (m := re.fullmatch(r"([+-]?)\s*(\d{1,3})\s*%?", level.strip())):
        return await say(ctx, f"🔊 Volume is {cur}%. Change it with `{CONFIG['prefix']}volume 80` or `+20` / `-20`.")
    v = cur + int(m[2]) * (1 if m[1] == "+" else -1) if m[1] else int(m[2])
    err = await app_action(ctx.guild, {"action": "volume", "value": v})
    await say(ctx, err or f"🔊 Volume {volume_of(ctx.guild)}%", error=bool(err))


@client.command()
async def watch(ctx: commands.Context, *, query: str):
    """.watch <link or search>: puts a video (or any website) on the Stream view; the music pauses meanwhile."""
    url = query.strip("<> ")
    if not stage_open():
        if re.match(r"https?://", url) and not YT_VIDEO_RE.search(url):
            return await say(ctx, f"Open the 📺 Stream view in the app to show websites. Here's the link: <{url}>")
        await say(ctx, "📺 The Stream view isn't open, so I'll play its sound. Open it in the app to watch.")
        return await queue_up(ctx, url, now=True)
    if re.match(r"https?://", url) and not YT_VIDEO_RE.search(url):  # TikTok, Twitch, a news site...: open it live
        if not await asyncio.to_thread(public_url, url):
            return await say(ctx, "That link isn't a public website.", error=True)
        await say(ctx, "🌐 It's on the Stream view (live websites show in the Stream view app window).")
        return await show_on_screen(ctx.guild, ctx.channel, {"url": url, "title": urllib.parse.urlsplit(url).hostname},
                                    ctx.author.display_name, kind="site")
    async with ctx.typing():
        try:
            v = await asyncio.to_thread(video_info, query if YT_VIDEO_RE.search(query) else f"ytsearch1:{query}")
        except Exception as e:
            return await say(ctx, f"Couldn't find that video: {e}", error=True)
    await show_on_screen(ctx.guild, ctx.channel, v, ctx.author.display_name)


async def queue_up(ctx: commands.Context, query: str, now: bool):
    if now and stage_open() and YT_VIDEO_RE.search(query) and "list=" not in query:
        # a YouTube link that isn't a song (sports, a podcast, a clip...) goes on the Stream view instead
        try:
            v = await asyncio.to_thread(video_info, query)
        except Exception as e:
            return await say(ctx, f"Couldn't read that link: {e}", error=True)
        if not v["music"]:
            await say(ctx, f"📺 That's a video, not a song, so it's on the Stream view. "
                           f"(`{CONFIG['prefix']}add` it to hear it as a song instead.)")
            return await show_on_screen(ctx.guild, ctx.channel, v, ctx.author.display_name)
    if not (vc := await connect(ctx)):
        return
    async with ctx.typing():
        try:
            items = await asyncio.to_thread(expand, query)
        except Exception as e:
            return await say(ctx, f"Couldn't read that link: {e}", error=True)
    q, busy_playing = queues[ctx.guild.id], vc.is_playing() or vc.is_paused()
    q.extendleft(reversed(items)) if now else q.extend(items)
    requesters.update(dict.fromkeys(items, ctx.author.display_name))
    what = f"{len(items)} tracks" if len(items) > 1 else f"`{query}`"
    note(ctx.guild, f"{ctx.author.display_name} {'played' if now else 'added'} {what.strip('`')}")
    await say(ctx, f"Playing {what} now." if now and busy_playing else f"Added {what} to the queue." if busy_playing
              else f"Playing {what}.")
    if not busy_playing:
        await play_next(ctx.guild, ctx.channel)
    elif now:
        skip_when_ready(ctx.guild)  # current song keeps going until the new one has loaded
    else:
        prefetch(ctx.guild.id)
        await refresh(ctx.guild)


@client.command()
async def test(ctx: commands.Context):
    """Plays a 5s beep with no YouTube involved, to tell download problems from voice problems."""
    if not (vc := await connect(ctx)):
        return
    vc.stop()
    vc.play(discord.FFmpegPCMAudio("sine=frequency=440:duration=5", before_options="-f lavfi"),
            after=lambda e: log.info(f"[test] beep finished, error={e!r}"))
    conn = vc._connection  # private API, debugging only
    status = f"DAVE version={conn.dave_protocol_version} ready={conn.can_encrypt}"
    log.info(f"[test] {status}")
    await say(ctx, f"Playing a 5 second beep. Hear it? ({status})")


@client.command()
async def join(ctx: commands.Context):
    if await connect(ctx):
        await post_panel(ctx.guild, ctx.channel)


@client.command(aliases=["menu", "controls"])
async def panel(ctx: commands.Context):
    await post_panel(ctx.guild, ctx.channel)


@client.command()
async def skip(ctx: commands.Context):
    if ctx.voice_client:
        skip_when_ready(ctx.guild)
    await say(ctx, "Skipping. The next song starts as soon as it's loaded.")


@client.command()
async def pause(ctx: commands.Context):
    if vc := ctx.voice_client:
        vc.pause()
    await say(ctx, "Paused.")
    await refresh(ctx.guild)


@client.command()
async def resume(ctx: commands.Context):
    if vc := ctx.voice_client:
        vc.resume()
    await say(ctx, "Resumed.")
    await refresh(ctx.guild)


@client.command()
async def queue(ctx: commands.Context):
    await ctx.send(embed=queue_embed(ctx.guild))  # the same card as the Queue button: song names, never raw links


@client.command()
async def shuffle(ctx: commands.Context):
    n = shuffle_queue(ctx.guild.id)
    if ctx.voice_client and (ctx.voice_client.is_playing() or ctx.voice_client.is_paused()):
        prefetch(ctx.guild.id)  # the next song changed
    await say(ctx, f"Shuffled {n} song(s)." if n else "Queue is empty, nothing to shuffle.")
    await refresh(ctx.guild)


@client.command()
async def stop(ctx: commands.Context):
    """Stops the music and clears the queue; the bot stays in the voice channel."""
    stop_music(ctx.guild)
    await say(ctx, "Stopped and cleared the queue.")


@client.command()
async def leave(ctx: commands.Context):
    queues[ctx.guild.id].clear()
    if vc := ctx.voice_client:
        await vc.disconnect()
    await say(ctx, "Left the voice channel.")


@client.command()
async def help(ctx: commands.Context):
    await ctx.send(random.choice(CONFIG["intros"]) or None, embed=help_embed())


OPEN_COMMANDS = {"help", "queue", "panel", "ai", "jessyos"}  # look-only, or checks its own (the AI checks each action)


@client.check
async def in_bots_channel(ctx: commands.Context) -> bool:
    """Same rule as the buttons: while the bot is in a voice channel, only people in it can control the music."""
    vc = ctx.voice_client
    if not vc or ctx.command.name in OPEN_COMMANDS or getattr(ctx.author.voice, "channel", None) == vc.channel:
        return True
    raise commands.CheckFailure(f"Join **{vc.channel.name}** to control the music.")


@client.event
async def on_command_error(ctx: commands.Context, error: commands.CommandError):
    p = CONFIG["prefix"]
    if isinstance(error, commands.MissingRequiredArgument):
        usage = {"play": "play <song name or link>", "add": "add <song name or link>",
                 "watch": "watch <YouTube link or search>", "seek": "seek <time, e.g. 1:23>",
                 "ai": "ai <what you want, e.g. make a chill playlist>"}
        await say(ctx, f"Usage: `{p}{usage.get(ctx.command.name, ctx.command.name)}`")
    elif isinstance(error, commands.CheckFailure):
        await say(ctx, str(error))
    elif isinstance(error, commands.CommandNotFound):
        # other unknown ".something" (like "...") stays silent; these two exist only in voice mode
        if ctx.invoked_with in ("listen", "unlisten"):
            await say(ctx, "Voice commands are off. In the app, stop the bot and start it as **Chat + voice**.")
    else:
        await say(ctx, f"Error: {error}", error=True)


def active(guilds) -> list:
    """Servers the app and Stream view show: in a voice channel, with songs queued or loading, or something on
    screen (a video shown while the bot is in no voice channel must still reach the Stream view)."""
    return [g for g in guilds if g.voice_client or queues[g.id] or g.id in loading or screen.get(g.id)]


def guild_state(g: discord.Guild) -> dict:
    vc, q = g.voice_client, queues[g.id]
    playing = None
    if (np := now_playing.get(g.id)) and vc:
        info, src, _ = np
        playing = {**info, "elapsed": played_seconds(src), "paused": vc.is_paused(),
                   "thumb": f"https://i.ytimg.com/vi/{info['id']}/hqdefault.jpg" if info["id"] else None}
    player = vc.source if vc else None
    return {
        "id": str(g.id),  # str: JavaScript can't hold 64-bit ids exactly
        "name": g.name, "channel": vc.channel.name if vc else None,
        "listening": bool(vc and getattr(vc, "is_recording", lambda: False)()),
        "hearing": bool(hearing_hook and hearing_hook(g.id)), "thinking": busy[g.id] > 0,
        "speaking": time.monotonic() < speaking_until.get(g.id, 0),
        "loading": g.id in loading, "playing": playing,
        "volume": round(player.volume * 100) if isinstance(player, discord.PCMVolumeTransformer) else CONFIG["volume"],
        "queue": [{"text": t, "title": titles.get(t), "by": requesters.get(t)} for t in list(q)[:100]],
        "queue_len": len(q), "events": list(events[g.id]), "panel": screen.get(g.id),
    }


async def app_action(g: discord.Guild, a: dict) -> str | None:
    """One button press from the app. Returns an error message, or None when it worked."""
    vc, q, act = g.voice_client, queues[g.id], a.get("action")
    if act == "volume" and stage_open() and (shown := screen.get(g.id)) and shown.get("pauses"):  # a video is on: it's the video's volume
        shown["volume"] = max(0, min(int(a["value"]), 100))
        screen_cmd(g, volume=shown["volume"])
        return None
    if act == "video_progress":  # the Stream view, every second: where the video on screen is (for the app's player)
        if (shown := screen.get(g.id)) and shown.get("kind") == "video" and shown.get("id") == a.get("id"):
            shown["progress"] = {"t": float(a["t"]), "d": float(a["d"]), "paused": bool(a.get("paused"))}
        return None
    if act in ("video_pause", "video_resume"):
        if not screen_cmd(g, play=act == "video_resume"):
            return "No video is on the Stream view."
        if prog := screen[g.id].get("progress"):
            prog["paused"] = act == "video_pause"  # shows right away; the Stream view's next report confirms it
        return None
    if act == "seek":
        await seek_to(g, to=parse_time(a["to"]) if a.get("to") is not None else None,
                      by=float(a.get("by") or 0) if a.get("to") is None else None)
        return None
    if act in ("pause", "resume", "skip", "volume") and not vc:
        return "The bot isn't in a voice channel."
    if act == "pause":
        vc.pause()
    elif act == "resume":
        vc.resume()
    elif act == "skip":
        skip_when_ready(g)
    elif act == "stop":
        stop_music(g)
    elif act == "leave":
        q.clear()
        if vc:
            await vc.disconnect()
    elif act == "shuffle":
        shuffle_queue(g.id)
    elif act == "clear":
        q.clear()
    elif act == "remove":
        del q[int(a["index"])]
    elif act == "move":
        item = q[int(a["index"])]
        del q[int(a["index"])]
        q.insert(max(0, min(int(a["to"]), len(q))), item)
    elif act == "clear_panel":
        clear_screen(g)
    elif act == "volume":
        v = max(0, min(int(a["value"]), 200))
        if isinstance(vc.source, discord.PCMVolumeTransformer):
            vc.source.volume = v / 100
    elif act == "add":
        if not vc or g.id not in last_channel:
            return f"Start the music from Discord first ({CONFIG['prefix']}play <song>); then you can add songs here."
        items = await asyncio.to_thread(expand, a["query"])
        q.extend(items)
        requesters.update(dict.fromkeys(items, "the app"))
        if not vc.is_playing() and not vc.is_paused():
            asyncio.create_task(play_next(g, last_channel[g.id]))
    else:
        return f"Unknown action {act!r}"
    if vc and (vc.is_playing() or vc.is_paused()):
        prefetch(g.id)  # the next song may have changed
    await refresh(g)


async def start_control_api():
    """Local-only HTTP endpoint the app (launcher.py) talks to. Off unless the app started this bot."""
    port, key = os.environ.get("BOT_CONTROL_PORT"), os.environ.get("BOT_CONTROL_KEY")
    if not port or not key or getattr(client, "_control_api", None):
        return  # started from a terminal, or on_ready fired again after a reconnect
    from aiohttp import web  # both discord.py and py-cord depend on aiohttp

    @web.middleware
    async def auth(request, handler):
        if request.headers.get("X-Key") != key:
            return web.json_response({"error": "forbidden"}, status=403)
        return await handler(request)

    async def state(request):
        if request.query.get("stage"):
            stage_seen[0] = time.monotonic()
        return web.json_response({"user": str(client.user), "guilds": [guild_state(g) for g in active(client.guilds)]})

    async def action(request):
        a = await request.json()
        if not (g := client.get_guild(int(a.get("guild", 0)))):
            return web.json_response({"error": "That server isn't connected."}, status=404)
        try:
            err = await app_action(g, a)
        except (IndexError, KeyError, ValueError) as e:
            err = f"Couldn't do that: {e}"
        return web.json_response({"error": err} if err else {"ok": True}, status=400 if err else 200)

    async def reload(_):
        load_config()  # the default volume applies from the next song; the app's slider changes the current one
        return web.json_response({"ok": True})

    async def shutdown(_):
        async def bye():
            for vc in list(client.voice_clients):
                await vc.disconnect(force=True)  # leave the channel properly instead of ghosting
            await client.close()
        asyncio.create_task(bye())
        return web.json_response({"ok": True})

    app = web.Application(middlewares=[auth])
    async def lyrics(request):
        import ai  # lyrics come from YouTube Music, like the AI's music tools
        return web.json_response(await asyncio.to_thread(ai.lyrics, request.query.get("id", "")))

    app.add_routes([web.get("/state", state), web.post("/action", action), web.get("/lyrics", lyrics),
                    web.post("/reload", reload), web.post("/shutdown", shutdown)])
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", int(port)).start()
    client._control_api = runner
    log.info(f"[app] control API on 127.0.0.1:{port}")


async def watch_stage():
    while True:
        await asyncio.sleep(5)
        if not stage_open():
            for gid in [gid for gid, s in screen.items() if s.get("kind") != "card"]:
                if g := client.get_guild(gid):
                    clear_screen(g)


@client.event
async def on_ready():
    if hasattr(client, "tree"):  # discord.py only; py-cord has no command tree
        await client.tree.sync()  # no slash commands left, so this removes the old /music ones
    if not getattr(client, "_buttons", None):
        client._buttons = Buttons()
        client.add_view(client._buttons)
    await start_control_api()
    if not getattr(client, "_stage_watch", None):
        client._stage_watch = asyncio.create_task(watch_stage())
    log.info(f"Logged in as {client.user}")


KEYRING_SERVICE = "discord-music-bot"  # token lives in Windows Credential Manager, not in this (OneDrive-synced) folder


def get_token() -> str:
    import getpass, keyring  # hidden prompt so the token never lands in shell history or chat
    if token := os.environ.get("DISCORD_TOKEN") or keyring.get_password(KEYRING_SERVICE, "token"):
        return token
    if not sys.stdin or not sys.stdin.isatty():  # started from the app: no terminal to type into
        print("No saved bot token. Enter it in the app.")
        sys.exit(2)
    token = getpass.getpass("Paste your Discord bot token: ").strip()
    keyring.set_password(KEYRING_SERVICE, "token", token)
    print("Token saved. You won't be asked again unless Discord rejects it.")
    return token


INSTANCE_LOCK_PORT = 8766  # only one bot may hold this, so the app and a terminal can't both run it


def run():
    """Shared start-up for bot.py and bot_voice.py."""
    import socket, keyring
    lock = socket.socket()
    try:
        lock.bind(("127.0.0.1", INSTANCE_LOCK_PORT))  # held until this process exits
    except OSError:
        print("The bot is already running (from the app or another terminal). Stop that one first.")
        sys.exit(4)
    file_log = logging.FileHandler(os.path.join(settings.LOG_DIR, "bot.log"), mode="w", encoding="utf-8")  # so the log can be read after a run
    file_log.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.getLogger("discord").addHandler(file_log)
    logging.getLogger("discord").setLevel(logging.INFO)
    try:
        client.run(get_token())
    except discord.LoginFailure:
        try:
            keyring.delete_password(KEYRING_SERVICE, "token")
        except keyring.errors.PasswordDeleteError:
            pass  # token came from DISCORD_TOKEN, nothing saved to forget
        print("Discord rejected the saved token (was it reset?). It's been forgotten; enter a new one.")
        sys.exit(3)


if __name__ == "__main__":
    # run the module as "bot", not "__main__", so ai.py's `import bot` shares this same client
    import bot, ai  # noqa: F401  (ai registers .ai and @mentions)
    bot.run()
