"""bot.py plus voice commands: say "hey bot, play <song>". Needs py-cord (.venv-voice), see README."""
import asyncio, functools, gc, glob, io, logging, os, re, threading, time
from collections import deque

import numpy as np
import sherpa_onnx
import discord

import ai
import bot  # the music bot; under .venv-voice its `import discord` is py-cord
from bot import CONFIG, client, say

MODELS = os.path.expanduser("~/.cache/discord-music-bot/models")  # outside OneDrive (~650 MB); not AppData, which Store Python sandboxes
KWS_DIR = f"{MODELS}/sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01"
ASR_DIR = f"{MODELS}/sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8"
NO_COMMAND = 6.0   # give up if nothing is said after the chime
log = logging.getLogger("discord.voice_cmd")


def _model(d: str, pattern: str) -> str:
    return sorted(glob.glob(f"{d}/{pattern}"))[0]


@functools.cache
def kws() -> sherpa_onnx.KeywordSpotter:  # cached; reloaded when wake settings change
    keywords = os.path.join(MODELS, "keywords.txt")
    import sentencepiece  # sherpa_onnx.text2token would also drag in a Chinese pinyin package
    toks = sentencepiece.SentencePieceProcessor(model_file=f"{KWS_DIR}/bpe.model").encode(CONFIG["wake_word"].upper(), out_type=str)
    with open(keywords, "w", encoding="utf-8") as f:
        f.write(" ".join(toks) + " @wake\n")
    return sherpa_onnx.KeywordSpotter(
        tokens=f"{KWS_DIR}/tokens.txt", encoder=_model(KWS_DIR, "encoder*chunk-16-left-64.int8.onnx"),
        decoder=_model(KWS_DIR, "decoder*chunk-16-left-64.onnx"), joiner=_model(KWS_DIR, "joiner*chunk-16-left-64.int8.onnx"),
        keywords_file=keywords, num_threads=1,
        keywords_threshold=CONFIG["wake_threshold"], keywords_score=1.5)  # library default threshold is 0.25


_wake = (CONFIG["wake_word"], CONFIG["wake_threshold"])


def _wake_settings_changed():
    global _wake
    if (CONFIG["wake_word"], CONFIG["wake_threshold"]) != _wake:
        _wake = (CONFIG["wake_word"], CONFIG["wake_threshold"])
        kws.cache_clear()  # rebuilt on the next audio packet (the spotter is small: well under a second)


bot.reload_hooks.append(_wake_settings_changed)


@functools.cache
def asr() -> sherpa_onnx.OfflineRecognizer:
    return sherpa_onnx.OfflineRecognizer.from_transducer(
        encoder=f"{ASR_DIR}/encoder.int8.onnx", decoder=f"{ASR_DIR}/decoder.int8.onnx",
        joiner=f"{ASR_DIR}/joiner.int8.onnx", tokens=f"{ASR_DIR}/tokens.txt",
        model_type="nemo_transducer", num_threads=4)  # same total CPU as 2 threads, finished in 0.2 s instead of 0.6 s


def to_16k(pcm: bytes) -> np.ndarray:
    """Discord's 48 kHz stereo int16 -> 16 kHz mono float32 (averaging 3 samples = cheap anti-alias)."""
    x = np.frombuffer(pcm, np.int16).reshape(-1, 2).mean(axis=1)
    return (x[: len(x) // 3 * 3].reshape(-1, 3).mean(axis=1) / 32768).astype(np.float32)


def transcribe(audio: np.ndarray) -> str:
    s = asr().create_stream()
    s.accept_waveform(16000, np.concatenate([audio, np.zeros(4800, np.float32)]))  # tail pad helps the last word
    asr().decode_stream(s)
    return s.result.text.strip()


def _chime() -> bytes:
    t = np.arange(int(48000 * 0.11)) / 48000
    fade = np.minimum(1, np.minimum(t, t[-1] - t) / 0.01)  # 10 ms fades: no clicks, full volume almost at once
    tone = lambda hz: np.sin(2 * np.pi * hz * t) * fade
    mono = (np.concatenate([tone(660), tone(990)]) * 0.75 * 32767).astype(np.int16)
    return np.repeat(mono, 2).tobytes()  # duplicate into L/R


CHIME = _chime()
PAUSE = np.zeros(9600, np.float32)  # 0.6 s of silence at 16 kHz
FRAME = 3840  # 20 ms of 48 kHz stereo int16


Interruptible = bot.Interruptible  # songs are wrapped in bot.py, so the chime can play over them

# py-cord's VoiceClient.stop() ends voice *receiving* too, so every skip/stop silently turned .listen off.
# Stopping a song now only stops the song; leaving the channel still ends listening.
_vc_stop, _vc_disconnect = discord.voice.VoiceClient.stop, discord.voice.VoiceClient.disconnect


def _stop_song_only(self):
    reader, self._reader = self._reader, discord.utils.MISSING
    try:
        _vc_stop(self)
    finally:
        self._reader = reader


async def _disconnect(self, *a, **k):
    if self.is_recording():
        self.stop_recording()
    return await _vc_disconnect(self, *a, **k)


discord.voice.VoiceClient.stop, discord.voice.VoiceClient.disconnect = _stop_song_only, _disconnect


class Ears(discord.sinks.Sink):
    """Feeds everyone's audio to the wake-word spotter; after a hit, records only that person's command."""

    def __init__(self, channel: discord.abc.Messageable):
        super().__init__()
        self.channel = channel
        self.streams = {}      # user id -> wake-word stream
        self.recent = {}       # user id -> last ~1 s of audio (the spotter fires ~0.5 s late, so "play" would be cut)
        self.speaker = None    # member who said the wake word
        self.command = []
        self.last = 0.0
        self.taps = {}         # user id -> audio being recorded for song identification (the AI's identify_song)
        self.heard = {}        # user id -> (user, time of their last packet), to notice when they go quiet
        self.flushed = set()   # users whose pause was already flushed
        self.lock = threading.Lock()  # spotter streams are fed from py-cord's thread and the flush timer
        self.task = None       # the listening window in progress (wake word, Talk or answering a question)

    def write(self, data, user):  # runs on py-cord's receive thread, once per 20 ms packet
        # without the members intent, `user` can be a bare discord.Object (id only)
        if user is None or not data.pcm or getattr(user, "bot", False):
            return
        audio = to_16k(data.pcm)
        if (tap := self.taps.get(user.id)) is not None:
            tap.append(audio)
            return  # someone playing a song at their mic shouldn't trigger the wake word meanwhile
        if self.speaker is not None:  # locked to whoever said the wake word
            if user.id == self.speaker.id:
                self.command.append(audio)
                self.last = time.monotonic()
            return
        self.heard[user.id] = (user, time.monotonic())
        self.flushed.discard(user.id)
        self.spot(user, audio)

    def spot(self, user, audio, pause: bool = False):
        """Feed the wake-word spotter; on a hit, lock onto this person and chime."""
        with self.lock:
            if self.speaker is not None:
                return
            spotter = kws()
            if spotter is not getattr(self, "spotter", None):  # wake word changed in the app: old streams don't fit
                self.spotter, self.streams = spotter, {}
            if user.id not in self.streams:
                log.info(f"[voice] hearing user {user.id}")
            s = self.streams.get(user.id) or self.streams.setdefault(user.id, spotter.create_stream())
            s.accept_waveform(16000, audio)
            recent = self.recent.setdefault(user.id, deque(maxlen=50))  # 50 x 20 ms
            if not pause:
                recent.append(audio)
            while spotter.is_ready(s):
                spotter.decode_stream(s)
                if spotter.get_result(s):
                    self.speaker, self.command, self.last = user, list(recent), time.monotonic()
                    self.task = asyncio.run_coroutine_threadsafe(self.handle(user), client.loop)
                    return

    async def flush_pauses(self, vc):
        """The spotter decides ~0.5 s after a word, but Discord sends nothing while you're quiet, so after
        "hey bot" + pause it would wait for your next words. Feeding it that pause as silence makes it decide now."""
        while vc.is_recording():
            await asyncio.sleep(0.05)
            now = time.monotonic()
            for uid, (user, t) in list(self.heard.items()):
                if now - t > 0.12 and uid not in self.flushed:
                    self.flushed.add(uid)
                    self.spot(user, PAUSE, pause=True)

    def chime(self) -> tuple:
        """Play the chime and hold the music while someone talks. Returns (song, was_paused) to undo later."""
        vc = self.vc
        cur = getattr(vc.source, "original", vc.source)  # bot.py wraps songs in a volume control
        if isinstance(cur, Interruptible) and (vc.is_playing() or vc.is_paused()):
            was_paused = vc.is_paused()
            cur.hold, cur.inject = True, cur.inject + CHIME
            if was_paused:
                vc.resume()  # a paused song isn't read, so its chime would never play; held = still silent
            return cur, was_paused
        if not vc.is_playing() and not vc.is_paused():
            vc.play(discord.PCMAudio(io.BytesIO(CHIME)))
        return None, False  # else the bot is mid-sentence (plain audio): that's audible enough

    async def handle(self, user):
        vc, song, was_paused, text, member = self.vc, None, False, "", user
        try:  # everything inside: whatever happens, the speaker lock below is released
            song, was_paused = self.chime()
            log.info(f"[voice] listening to user {user.id}")
            member = vc.guild.get_member(user.id) or await vc.guild.fetch_member(user.id)  # need .voice for the commands
            started = time.monotonic()
            while True:
                await asyncio.sleep(0.2)
                now = time.monotonic()
                if (self.command and now - self.last > CONFIG["end_silence"]) or (not self.command and now - started > NO_COMMAND):
                    break
            audio = np.concatenate(self.command) if self.command else None
            text = await asyncio.to_thread(transcribe, audio) if audio is not None else ""
        except Exception:
            log.exception("[voice] listening failed")
        finally:
            if song:
                song.hold = False
                if was_paused and vc.is_playing():
                    vc.pause()  # it was paused before the chime: stay paused (unless the command says resume)
            self.speaker, self.command, self.streams, self.recent = None, [], {}, {}  # fresh start for everyone
        if not text:
            return
        log.info(f"[voice] {member} said {bot.settings.private(text)}")
        await run_voice_command(text, member, self.channel)

    def open_window(self, member) -> bool:
        """Listen to this person's next sentence. False if someone else is mid-sentence with the bot."""
        with self.lock:
            busy = self.speaker is not None and self.task is not None and not self.task.done()
            if busy and self.speaker.id != member.id:
                return False
            self.speaker, self.command, self.last = member, [], time.monotonic()
            if busy:  # same person again (tapped Talk twice): restart their window with a fresh chime
                cur = getattr(self.vc.source, "original", self.vc.source)
                if isinstance(cur, Interruptible):
                    cur.inject += CHIME
                return True
        self.task = asyncio.run_coroutine_threadsafe(self.handle(member), client.loop)
        return True

    def cleanup(self):  # base class would try to save the audio to files
        pass


class VoiceCtx:
    """Just enough of commands.Context for the music commands in bot.py."""

    def __init__(self, member: discord.Member, channel):
        self.author, self.guild, self.channel = member, member.guild, channel
        self.voice_client = member.guild.voice_client

    def send(self, *a, **k):
        return self.channel.send(*a, **k)

    def typing(self):
        return self.channel.typing()


# first word(s) of what you say -> bot.py command; English and Spanish
VERBS = {
    "play": "play", "pon": "play", "ponme": "play", "toca": "play", "reproduce": "play",
    "add": "add", "agrega": "add", "agregala": "add", "añade": "add",
    "skip": "skip", "next": "skip", "siguiente": "skip", "salta": "skip",
    "pause": "pause", "pausa": "pause", "resume": "resume", "continue": "resume", "sigue": "resume",
    "continua": "resume", "stop": "stop", "para": "stop", "detente": "stop",
    "leave": "leave", "vete": "leave", "salte": "leave",
    "shuffle": "shuffle", "revuelve": "shuffle", "mezcla": "shuffle", "queue": "queue", "cola": "queue",
}


def parse(text: str) -> tuple[str | None, str]:
    words = re.sub(r"[^\w\s']", " ", text.lower()).split()
    # first command word in the first few words wins; whatever came before is the wake word
    # as Parakeet misheard it ("hey bud", "but", "hey bad", repeated "hey bot"...)
    for i, w in enumerate(words[:6]):
        for glued in ("bot", "but", "bud"):  # "hey botplay despacito"
            if w.startswith(glued) and w[len(glued):] in VERBS:
                w = w[len(glued):]
        if w in VERBS:
            return VERBS[w], " ".join(words[i + 1:])
    return None, ""


INSTANT = {"skip", "pause", "resume", "stop", "leave", "shuffle", "queue"}  # answered directly even when the AI is on


async def run_voice_command(text: str, member: discord.Member, channel):
    name, arg = parse(text)
    if CONFIG["ai_enabled"] and name not in INSTANT and len(text.split()) >= 2:
        # "pon algo tranquilo" or "make a sad playlist": the AI picks real songs instead of a literal search
        return await ai.handle(text, member, channel, from_voice=True)
    if name is None:
        return  # false trigger or chatter: stay quiet (it's in bot.log)
    ctx = VoiceCtx(member, channel)
    cmd = client.get_command(name).callback
    if name in ("play", "add"):
        if not arg:
            return await say(channel, "Play what?")
        await say(channel, f'🎤 "{arg}"')
        await cmd(ctx, query=arg)
    else:
        await cmd(ctx)


ears: dict[int, "Ears"] = {}  # guild id -> the listening sink


async def record_for_identify(member, seconds: int) -> bytes | None:
    """The AI's identify_song tool: capture `seconds` of one person's mic as a WAV for Shazam."""
    e = ears.get(member.guild.id)
    vc = member.guild.voice_client
    if not e or not vc or not vc.is_recording():
        return None
    e.taps[member.id] = chunks = []
    await asyncio.sleep(seconds)
    del e.taps[member.id]
    return ai.wav_bytes(chunks) if chunks else None


ai.identify_hook = record_for_identify


async def start_listening(vc, channel) -> "Ears":
    await asyncio.to_thread(lambda: (kws(), asr()))  # first time loads ~1 GB of models, a few seconds
    ears[vc.guild.id] = e = Ears(channel)
    vc.start_recording(e)
    asyncio.create_task(e.flush_pauses(vc))
    return e


async def push_to_talk(interaction) -> str:
    """The 🎤 Talk button: skip the wake word, chime, and take this person's next sentence as a command."""
    member, vc = interaction.user, interaction.guild.voice_client
    e = ears.get(member.guild.id) if vc.is_recording() else await start_listening(vc, interaction.channel)
    e.channel = interaction.channel
    if not e.open_window(member):
        return "Someone else is talking to me right now, try again in a few seconds."
    return "🎤 Listening. Say what you want after the chime, no wake word needed."


bot.push_to_talk = push_to_talk


async def listen_for_answer(member, channel):
    """The AI asked something back: chime and take this person's next sentence, no wake word needed."""
    vc, e = member.guild.voice_client, ears.get(member.guild.id)
    if not vc or not e or not vc.is_recording():
        return
    if e.open_window(member):
        log.info(f"[voice] listening for {member}'s answer")


ai.follow_up_hook = listen_for_answer
bot.voice_hint = lambda guild: (f'Say "{CONFIG["wake_word"]}" or tap 🎤 Talk'
                                if guild.voice_client and guild.voice_client.is_recording() else "Tap 🎤 Talk to ask by voice")


@client.command()
async def listen(ctx):
    if not (vc := await bot.connect(ctx)):
        return
    if vc.is_recording():
        return await say(ctx, "Already listening.")
    async with ctx.typing():
        await start_listening(vc, ctx.channel)
    wake, p = CONFIG["wake_word"], CONFIG["prefix"]
    await say(ctx, f'Listening. Say "{wake}", wait for the chime, then e.g. "play Peso Pluma". `{p}unlisten` to stop.')
    await bot.update_panel(ctx.guild)


@client.command()
async def unlisten(ctx):
    if vc := ctx.voice_client:
        stop_listening(vc)
    await say(ctx, "Stopped listening.")
    await bot.update_panel(ctx.guild)


def stop_listening(vc):
    if vc.is_recording():
        vc.stop_recording()
    if not any(v.is_recording() for v in client.voice_clients):  # no other server still listening
        kws.cache_clear()
        asr.cache_clear()  # frees ~700 MB; the next .listen reloads in a few seconds
        gc.collect()


async def listen_toggle(interaction) -> str:
    """The 👂 Listen / 🔇 Stop listening button."""
    vc = interaction.guild.voice_client
    if vc.is_recording():
        stop_listening(vc)
        return "🔇 Stopped listening. Tap 👂 Listen or 🎤 Talk when you need me."
    await start_listening(vc, interaction.channel)
    return f'👂 Listening. Say "{CONFIG["wake_word"]}" and wait for the chime, or tap 🎤 Talk.'


bot.listen_toggle = listen_toggle


# replace the two discord.py-only bits of bot.py
client.remove_command("test")


@client.command()
async def test(ctx):
    if not (vc := await bot.connect(ctx)):
        return
    vc.stop()
    vc.play(discord.FFmpegPCMAudio("sine=frequency=440:duration=5", before_options="-f lavfi"))
    await say(ctx, f"Playing a 5 second beep. Hear it? (DAVE={vc.is_dave_connection()})")


if __name__ == "__main__":
    bot.run()
