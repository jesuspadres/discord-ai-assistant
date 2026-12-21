"""Spoken replies with free, offline Piper voices (Mexican Spanish). Output is ready for Discord: 48 kHz stereo int16."""
import functools, io, os, re, wave

import numpy as np

MODELS = os.path.expanduser("~/.cache/discord-music-bot/models")  # same folder as the speech-recognition models
VOICES = {"ald": "vits-piper-es_MX-ald-medium/es_MX-ald-medium.onnx",       # male (fine-tuned from davefx), fast
          "claude": "vits-piper-es_MX-claude-high/es_MX-claude-high.onnx",  # the other Mexican voice, ~1 s per sentence
          "hfc_male": "vits-piper-en_US-hfc_male-medium/en_US-hfc_male-medium.onnx",  # English replies (settings.PIPER_VOICES)
          "hfc_female": "vits-piper-en_US-hfc_female-medium/en_US-hfc_female-medium.onnx",
          "alan": "vits-piper-en_GB-alan-medium/en_GB-alan-medium.onnx"}

# common words decide the language of a message or reply (Spanglish: whichever has more of them). Words both
# languages use ("me", "no", "a", "top", "ok", "playlist") are in neither.
EN_WORDS = set("""the an and or but you your yours i i'm im it it's its this that these those to for with of on in at from
by about what what's whats here there their they them we us our is are am was were be been being do does did don't
doesn't can can't could will would should may might must have has had not yes yeah yep nope please thanks thank hello
hi good great nice play playing put turn up down louder quieter skip next previous back stop pause resume add queue
song songs music track tracks something some any more less again now then just only also too very really how who when
where why which give show tell find search look watch open close start make let like want need know think go going get
got set remind minute minutes hour hours today tomorrow tonight morning night week first last other another same new
old best latest every each lights light volume episode season movie show subtitles channel game score okay sure done
added""".split())
ES_WORDS = set("""el la los las un una unos unas y o pero tú tu tus yo mi mis te se lo le les nos él ella ellos ellas es
son está están estoy era fue ser estar hay de del al en con por para pa que qué como cómo cuando cuándo donde dónde
quien quién cual cuál porque sí si ya ahí aquí allí este esta esto ese esa eso estos esas muy más mas menos también
otra otro otras otros todo toda todos todas algo nada cosa bien mal bueno buena gracias hola oye órale ándale va vale
listo compa carnal güey wey pon ponle ponme ponte pongan quita quítale súbele subele bájale bajale sube baja salta
siguiente anterior detente pausa sigue agrega añade cola canción canciones cancion rola rolas música musica lista toca
reproduce busca buscar muestra enseña dime dame abre cierra quiero quieres puedes puede necesito sabes recuérdame
recuerdame minutos hora horas hoy mañana noche semana primera primero última último nueva nuevo mejores mejor éxitos
exitos luces luz volumen tele episodio temporada película pelicula subtítulos subtitulos canal partido puse puro pura
dale ahorita""".split())


def language(text: str) -> str:
    return said_in(text) or "es"  # a tie reads in Spanish


def said_in(text: str) -> str | None:
    """"en" or "es" when one language clearly has more of its common words, else None. The first words count more:
    they're the request ("play…", "pon…"); song, artist and show names, often in the other language, come after."""
    text = re.sub(r'"[^"]*"|“[^”]*”', " ", text.lower())  # a quoted name says nothing about the speaker
    words = re.findall(r"[a-záéíóúñü']+", text)
    weight = lambda i: (3, 2)[i] if i < 2 else 1
    en = sum(weight(i) for i, w in enumerate(words) if w in EN_WORDS)
    es = sum(weight(i) for i, w in enumerate(words) if w in ES_WORDS) + 2 * bool(re.search(r"[¿¡]", text))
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
    for text, lang in [("Play mexico top 50", "en"), ("pon el top 50 de mexico", "es"), ("play la bachata by manuel turizo", "en"),
                       ("pon the weeknd", "es"), ("turn on spanish subtitles", "en"), ("ponle subtítulos en inglés", "es"),
                       ("what's this song", "en"), ("¿qué canción es esta?", "es"), ("skip this one", "en"), ("súbele", "es"),
                       ('play "la vida es un carnaval"', "en"), ("pon algo para el gym", "es"), ("play something chill", "en"),
                       ("next episode", "en"), ("siguiente episodio", "es"), ("louder", "en"), ("quítale", "es")]:
        assert said_in(text) == lang, (text, said_in(text))
    assert said_in("Bad Bunny") is None  # names alone: the model decides
    import settings
    assert set(VOICES) == set(settings.PIPER_VOICES), "every voice the app offers has a file, and the reverse"
    for name in VOICES:
        lang = settings.PIPER_VOICES[name][0]
        line = "Arre pues, ahí te va, compa." if lang == "es" else "Alright, here it comes, friend."
        normal, fast = (len(synth(line, name, s, lang, name)) / 4 / 48000 for s in (1.0, 1.25))
        assert 0.8 < fast < normal < 5 and fast / normal < 0.88, (name, normal, fast)
        print(f"{name}: {normal:.1f} s at normal speed, {fast:.1f} s at 1.25x OK")
    print("tts OK")

