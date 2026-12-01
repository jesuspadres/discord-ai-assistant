"""Spoken replies with free, offline Piper voices (Mexican Spanish). Output is ready for Discord: 48 kHz stereo int16."""
import functools, io, os, re, wave

import numpy as np

MODELS = os.path.expanduser("~/.cache/discord-music-bot/models")  # same folder as the speech-recognition models
VOICES = {"ald": "vits-piper-es_MX-ald-medium/es_MX-ald-medium.onnx",       # male (fine-tuned from davefx), fast
          "claude": "vits-piper-es_MX-claude-high/es_MX-claude-high.onnx",  # the other Mexican voice, ~1 s per sentence
          "hfc_male": "vits-piper-en_US-hfc_male-medium/en_US-hfc_male-medium.onnx",  # English replies (settings.PIPER_VOICES)
          "hfc_female": "vits-piper-en_US-hfc_female-medium/en_US-hfc_female-medium.onnx",
          "alan": "vits-piper-en_GB-alan-medium/en_GB-alan-medium.onnx"}

# common words decide which voice reads a reply (Spanglish: whichever language has more of them)
EN_WORDS = set("the and you your is are i i'm it it's this that to for with of on in what here there playing song songs "
               "next got let me my now up more added queue done just some all be can will we they why how who when where do does did was were so please play skip good morning hello thanks thank yeah yes".split())
ES_WORDS = set("el la los las de que y en un una es te se con por para pa ya ahí aquí va mi tu lo le del al ese esa "
               "rolas rola canción canciones listo órale compa puse puro pura mas más bien carnal qué cómo quién dónde cuándo porque está pon ponle ponme".split())


def language(text: str) -> str:
    return said_in(text) or "es"  # a tie reads in Spanish


def said_in(text: str) -> str | None:
    """"en" or "es" when one language clearly has more of its common words, else None."""
    words = re.findall(r"[a-záéíóúñü']+", text.lower())
    en, es = sum(w in EN_WORDS for w in words), sum(w in ES_WORDS for w in words)
    return "en" if en > es else "es" if es > en else None


def espeak_data() -> str:
    """Piper's pronunciation data, copied to a short path once: espeak-ng can't open it from a long one (the app run
    from Downloads, which macOS moves to a long random folder; deep Windows folders) and the bot crashed on speaking."""
    import importlib.metadata, shutil
    from piper.phonemize_espeak import ESPEAK_DATA_DIR
    short = os.path.join(os.path.dirname(MODELS), "espeak-ng-data-" + importlib.metadata.version("piper-tts"))
    if not os.path.isfile(os.path.join(short, "phontab")):
        shutil.rmtree(part := short + f".part{os.getpid()}", ignore_errors=True)
        shutil.copytree(ESPEAK_DATA_DIR, part)
        try:
            os.replace(part, short)
        except OSError:  # the other bot process got there first
            shutil.rmtree(part, ignore_errors=True)
    return short


@functools.cache
def voice(name: str):
    from piper import PiperVoice  # imported lazily: only needed once the bot first speaks
    return PiperVoice.load(os.path.join(MODELS, VOICES[name]), espeak_data_dir=espeak_data())


def clean(text: str) -> str:
    """What a person would read aloud: no links, markdown or emojis."""
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)  # [Fandango](https://...) is read as "Fandango"
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"[*_`~|>#]", "", text)
    text = re.sub(r"[^\w\s.,;:¡!¿?'\"()%-]", " ", text)  # \w keeps accented letters; drops emojis and symbols
    return re.sub(r"\s+", " ", text).strip()


def synth(text: str, name: str = "ald", speed: float = 1.25, lang: str | None = None, en: str = "hfc_male") -> bytes:
    """name: the Spanish voice, en: the English one. lang "en" / "es" forces that language; None picks it from the
    words of the reply."""
    if not (text := clean(text)):
        return b""
    buf = io.BytesIO()
    if (lang or language(text)) == "en":
        name = en  # an English reply sounds wrong in a Spanish voice (and vice versa)
    with wave.open(buf, "wb") as w:
        from piper import SynthesisConfig
        voice(name).synthesize_wav(text, w, syn_config=SynthesisConfig(length_scale=1 / speed))
    buf.seek(0)
    with wave.open(buf) as w:
        rate, pcm = w.getframerate(), np.frombuffer(w.readframes(w.getnframes()), np.int16)
    t = np.arange(int(len(pcm) * 48000 / rate)) * rate / 48000  # resample to Discord's 48 kHz
    mono = np.interp(t, np.arange(len(pcm)), pcm).astype(np.int16)
    return np.repeat(mono, 2).tobytes()  # duplicate into L/R


if __name__ == "__main__":  # self-check
    assert clean("See [Fandango](https://f.com/x?a=1) now") == "See Fandango now", clean("See [Fandango](https://f.com/x) now")
    assert clean("**Listo, compa!** 🔥 https://x.com ahí van") == "Listo, compa! ahí van", clean("**Listo, compa!** 🔥 ahí van")
    assert language("Done! I added 12 songs to the queue, enjoy") == "en"
    assert language("¡Listo, compa! Ahí van 14 belicones pa' la banda") == "es"
    assert language("Ya quedó, puse the playlist en la queue") == "es"  # Spanglish, mostly Spanish
    assert said_in("Discord why is Mike so annoying") == "en" and said_in("oye qué onda") == "es"
    assert said_in("Despacito") is None  # a song name alone: no clear language
    import settings
    assert set(VOICES) == set(settings.PIPER_VOICES), "every voice the app offers has a file, and the reverse"
    for name in VOICES:
        lang = settings.PIPER_VOICES[name][0]
        line = "Arre pues, ahí te va, compa." if lang == "es" else "Alright, here it comes, friend."
        normal, fast = (len(synth(line, name, s, lang, name)) / 4 / 48000 for s in (1.0, 1.25))
        assert 0.8 < fast < normal < 5 and fast / normal < 0.88, (name, normal, fast)
        print(f"{name}: {normal:.1f} s at normal speed, {fast:.1f} s at 1.25x OK")
    print("tts OK")
