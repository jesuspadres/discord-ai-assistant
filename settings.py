"""Bot settings, stored in config.json next to this file. Shared by the bot (bot.py) and the app (launcher.py)."""
import json, os, re

# your settings, playlists, reminders and knowledge files: next to the code, or (the downloaded app, whose own folder
# is read-only) ~/Documents/Discord AI Assistant, which the app passes in ASSISTANT_DATA
DATA = os.environ.get("ASSISTANT_DATA") or os.path.dirname(os.path.abspath(__file__))
os.makedirs(DATA, exist_ok=True)
PATH = os.path.join(DATA, "config.json")
# logs live outside this (OneDrive-synced) folder; ~/.cache because Store Python can't write to its real AppData
LOG_DIR = os.path.join(os.path.expanduser("~"), ".cache", "discord-music-bot", "logs")
os.makedirs(LOG_DIR, mode=0o700, exist_ok=True)  # Mac: only your account can read the logs
LOG_TRANSCRIPTS = os.environ.get("BOT_LOG_TRANSCRIPTS") == "1"  # what people say/ask is only logged when debugging


def private(text) -> str:
    """What someone said or asked, for the log: hidden unless BOT_LOG_TRANSCRIPTS=1."""
    return repr(text) if LOG_TRANSCRIPTS else f"<{len(str(text))} chars>"
DEFAULTS = {
    "prefix": ".",
    # one is picked at random to start every message the bot sends
    "intros": ["On it.", "Sure!", "Got it.", "Done deal."],
    "volume": 100,           # percent, for each new song
    "card_refresh": 10,      # seconds between now-playing card updates in Discord
    "wake_word": "hey bot",  # voice add-on only
    "wake_threshold": 0.15,  # lower = hears the wake word more easily, but more false alarms
    "end_silence": 0.8,      # seconds of quiet that end a voice command, once you've started talking
    "answer_wait": 8.0,      # seconds to start talking after the chime or after the bot asks you something
    "language": "en",        # replies and spoken voice: "auto" (match whoever is talking), "en" or "es"
    "ai_enabled": False,     # AI assistant (.ai, @mentions, voice requests); the API key is in Credential Manager
    "ai_base_url": "https://api.cheaperinference.com/v1",  # any OpenAI-compatible API
    "ai_model": "deepseek-v4.1-flash",
    "tts_enabled": True,     # say AI replies out loud in the voice channel (free, offline Piper voice)
    "tts_voice": "ald",      # free voice for Spanish replies (PIPER_VOICES)
    "tts_voice_en": "hfc_male",  # free voice for English replies
    "tts_speed": 1.25,       # 1.0 = the voice's normal pace
    "tts_volume": 1.0,       # loudness of the spoken replies, independent of the music volume
    "tts_engine": "piper",   # "piper" (free, offline) or "elevenlabs" (key in the keychain)
    "stt_engine": "local",   # speech recognition: "local" (offline) or "elevenlabs"; the wake word is always local
    "elevenlabs_voice": "",  # ElevenLabs voice ID for English replies; empty = the first voice on the account
    "elevenlabs_voice_es": "",  # ElevenLabs voice ID for Spanish replies; empty = the English one
    "jessyos_url": "ws://127.0.0.1:8642",  # the JessyOS hub (the TV launcher) the AI controls: this Mac by default
    "ai_personality": "Friendly, clear and brief: casual when people are hanging out, professional when they talk business.",
}
# the free offline voices (tts.VOICES has their files): id -> (language, how the app shows it)
PIPER_VOICES = {"hfc_male": ("en", "US male"), "hfc_female": ("en", "US female"), "alan": ("en", "Alan · British male"),
                "ald": ("es", "Ald · Mexican male"), "claude": ("es", "Claude · Mexican")}
RANGES = {"volume": (0, 200), "card_refresh": (5, 60), "wake_threshold": (0.05, 0.5), "end_silence": (0.3, 3.0), "answer_wait": (2.0, 20.0),
          "tts_speed": (0.7, 2.0), "tts_volume": (0.2, 2.0)}


def load() -> dict:
    try:
        with open(PATH, encoding="utf-8") as f:
            saved = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        saved = {}
    return {**DEFAULTS, **{k: v for k, v in saved.items() if k in DEFAULTS}}


def validate(new: dict) -> dict:
    """Returns the cleaned settings, or raises ValueError with a message for the person editing them."""
    cfg = load()
    for key, value in new.items():
        if key not in DEFAULTS:
            continue
        if key in RANGES:
            lo, hi = RANGES[key]
            value = float(value) if isinstance(DEFAULTS[key], float) else int(value)
            if not lo <= value <= hi:
                raise ValueError(f"{key.replace('_', ' ').capitalize()} must be between {lo} and {hi}.")
        elif key == "prefix":
            value = str(value).strip()
            if not 1 <= len(value) <= 5 or " " in value:
                raise ValueError("The command prefix must be 1 to 5 characters with no spaces, like . or !")
        elif key == "intros":
            value = [str(v).strip()[:200] for v in value if str(v).strip()][:50]
        elif key in ("ai_enabled", "tts_enabled"):
            value = bool(value)
        elif key == "tts_engine":
            if value not in ("piper", "elevenlabs"):
                raise ValueError("The voice engine must be piper or elevenlabs.")
        elif key == "stt_engine":
            if value not in ("local", "elevenlabs"):
                raise ValueError("Speech recognition must be local or elevenlabs.")
        elif key in ("elevenlabs_voice", "elevenlabs_voice_es"):
            value = str(value).strip()
            if not re.fullmatch(r"[A-Za-z0-9]{0,40}", value):
                raise ValueError("Paste the ElevenLabs voice ID (letters and numbers), or leave it empty.")
        elif key == "language":
            if value not in ("auto", "en", "es"):
                raise ValueError("The language must be auto, en or es.")
        elif key in ("tts_voice", "tts_voice_en"):
            lang = "es" if key == "tts_voice" else "en"
            if PIPER_VOICES.get(value, ("",))[0] != lang:
                raise ValueError(f"Pick one of the {'Spanish' if lang == 'es' else 'English'} voices.")
        elif key == "ai_base_url":
            value = str(value).strip().rstrip("/")
            if not re.fullmatch(r"https://\S+|http://(localhost|127\.0\.0\.1)(:\d+)?(/\S*)?", value):
                raise ValueError("The AI API address must start with https:// (or http://localhost for a local model).")
        elif key == "ai_model":
            value = str(value).strip()
            if not 1 <= len(value) <= 100 or " " in value:
                raise ValueError("Enter the model name exactly as the provider lists it, like deepseek-v4.1-flash.")
        elif key == "jessyos_url":
            value = re.sub(r"^http", "ws", str(value).strip().rstrip("/"))  # the address JessyOS shows works as is
            if not re.fullmatch(r"wss?://[A-Za-z0-9.-]+(:\d{1,5})?", value):
                raise ValueError("The JessyOS address is like ws://127.0.0.1:8642 or https://your-mac.your-tailnet.ts.net")
        elif key == "ai_personality":
            value = str(value).strip()[:500]
        elif key == "wake_word":
            value = " ".join(str(value).lower().split())
            # the wake-word model only knows English letters
            if not re.fullmatch(r"[a-z' ]{2,40}", value) or len(value.split()) > 4:
                raise ValueError("The wake word must be 1 to 4 words using only English letters, like \"hey bot\".")
        cfg[key] = value
    return cfg


def save(new: dict) -> dict:
    cfg = validate(new)
    with open(PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)
    return cfg


if __name__ == "__main__":  # self-check
    assert validate({"volume": "150"})["volume"] == 150
    assert validate({"wake_word": "  Hey   Pancake "})["wake_word"] == "hey pancake"
    assert validate({"intros": [" Arre pues ", "", "x" * 300]})["intros"] == ["Arre pues", "x" * 200]
    assert validate({"language": "es"})["language"] == "es" and load()["language"] in ("auto", "en", "es")
    assert validate({"ai_base_url": "https://api.x.com/v1/"})["ai_base_url"] == "https://api.x.com/v1"
    assert validate({"ai_base_url": "http://localhost:1234/v1"})["ai_base_url"] == "http://localhost:1234/v1"
    for bad in ({"volume": 500}, {"prefix": "a b"}, {"wake_word": "oye güey"}, {"card_refresh": 1},
                {"language": "fr"}, {"tts_voice": "hfc_male"}, {"tts_voice_en": "ald"}, {"tts_engine": "x"}, {"elevenlabs_voice": "../voices"}, {"ai_base_url": "http://evil.example/v1"}, {"ai_base_url": "http://localhost.evil.com/v1"}, {"ai_model": "two words"}):
        try:
            validate(bad)
            raise AssertionError(f"should reject {bad}")
        except ValueError:
            pass
    assert validate({"jessyos_url": "https://tv.tail1.ts.net/"})["jessyos_url"] == "wss://tv.tail1.ts.net"
    assert validate({"jessyos_url": "http://192.168.1.20:8642"})["jessyos_url"] == "ws://192.168.1.20:8642"
    for bad in ("ftp://x", "ws://x/../y", "ws://a b"):
        try:
            validate({"jessyos_url": bad})
            raise AssertionError(f"should reject {bad}")
        except ValueError:
            pass
    assert validate({"tts_voice_en": "alan", "elevenlabs_voice_es": "abc123"})["tts_voice_en"] == "alan"
    print("settings OK")
