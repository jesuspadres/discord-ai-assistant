"""ElevenLabs voices (text to speech) and transcription (speech to text), used instead of the free offline ones when
chosen in the app. The key lives in the keychain (entry "elevenlabs_key" under bot.KEYRING_SERVICE). Blocking calls:
run them in a thread. Audio in and out matches tts.py / bot_voice.py: 48 kHz stereo int16 out, 16 kHz mono float in."""
import functools, json, urllib.error, urllib.request, uuid

import keyring

API = "https://api.elevenlabs.io/v1"
KEY_NAME = "elevenlabs_key"
SERVICE = "discord-music-bot"  # same keychain entry name as bot.KEYRING_SERVICE
TTS_MODEL = "eleven_flash_v2_5"  # shortcut: fixed models (fast + multilingual); make them settings if someone needs v3
STT_MODEL = "scribe_v2"


class ElevenLabsError(Exception):
    pass


def _call(path: str, data: bytes | None = None, ctype: str = "application/json", timeout: float = 30) -> bytes:
    key = keyring.get_password(SERVICE, KEY_NAME)
    if not key:
        raise ElevenLabsError("No ElevenLabs key saved. Add it in the app under Keys & accounts.")
    req = urllib.request.Request(API + path, data=data, method="POST" if data is not None else "GET",
                                 headers={"xi-api-key": key, "Content-Type": ctype})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    except urllib.error.HTTPError as e:  # ElevenLabs explains errors in a JSON "detail"
        try:
            detail = json.load(e).get("detail")
            msg = detail.get("message") if isinstance(detail, dict) else detail
        except ValueError:
            msg = None
        raise ElevenLabsError(f"ElevenLabs said: {msg or f'HTTP {e.code}'}") from None


@functools.cache
def _default_voice() -> str:
    voices = json.loads(_call("/voices")).get("voices") or []
    if not voices:
        raise ElevenLabsError("Your ElevenLabs account has no voices; add one or paste a voice ID in the app.")
    return voices[0]["voice_id"]


def _card(v: dict, mine: bool) -> dict:
    """What the app's voice picker shows. Account voices keep details under "labels"; library voices at the top."""
    info = v.get("labels") or {} if mine else v
    langs = {x.get("language") for x in v.get("verified_languages") or []} | {info.get("language")}
    return {"id": v["voice_id"], "name": v["name"].split(" - ")[0].strip(), "about": v["name"].partition(" - ")[2].strip(),
            "accent": (info.get("accent") or "").replace("_", " "), "gender": info.get("gender") or "",
            "preview": v.get("preview_url") or "", "langs": sorted(x for x in langs if x in ("en", "es")),
            **({} if mine else {"owner": v.get("public_owner_id"), "added": bool(v.get("is_added_by_user"))})}


def voices() -> list[dict]:
    """The account's voices."""
    return [_card(v, True) for v in json.loads(_call("/voices")).get("voices") or []]


def library(group: str) -> list[dict]:
    """Voices from the ElevenLabs voice library: "es" = native Spanish speakers, "bilingual" = verified in English
    and Spanish. Browsing is free; using one adds it to the account (add_voice)."""
    found = json.loads(_call("/shared-voices?language=es&sort=trending&page_size=100")).get("voices") or []
    cards = [_card(v, False) for v in found]
    return [c for c in cards if (c["langs"] == ["en", "es"]) == (group == "bilingual")][:40]


def add_voice(owner: str, voice_id: str, name: str) -> str:
    """Adds a library voice to the account (uses one of the plan's voice slots); returns the ID to speak with."""
    out = json.loads(_call(f"/voices/add/{owner}/{voice_id}", json.dumps({"new_name": name[:60]}).encode()))
    return out.get("voice_id") or voice_id


def synth(text: str, voice_id: str = "", language: str | None = None) -> bytes:
    """Text -> 48 kHz stereo int16 PCM for Discord. language "en" / "es" fixes the accent; without it ElevenLabs
    guesses from the text, and short lines ("One sec, checking.") can come out in the other language's accent."""
    import numpy as np
    voice = voice_id or _default_voice()
    pcm = _call(f"/text-to-speech/{voice}?output_format=pcm_48000",
                json.dumps({"text": text, "model_id": TTS_MODEL, **({"language_code": language} if language else {})}).encode())
    return np.repeat(np.frombuffer(pcm[: len(pcm) // 2 * 2], np.int16), 2).tobytes()  # mono -> L/R


def transcribe(audio, language: str | None = None) -> str:
    """16 kHz mono float32 numpy audio -> text."""
    import numpy as np
    pcm = (np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes()
    fields = {"model_id": STT_MODEL, "file_format": "pcm_s16le_16", "tag_audio_events": "false",
              **({"language_code": language} if language else {})}
    boundary = uuid.uuid4().hex
    body = b"".join(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
                    for k, v in fields.items())
    body += (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="speech.pcm"\r\n'
             f"Content-Type: application/octet-stream\r\n\r\n").encode() + pcm + f"\r\n--{boundary}--\r\n".encode()
    out = json.loads(_call("/speech-to-text", body, f"multipart/form-data; boundary={boundary}", timeout=60))
    return (out.get("text") or "").strip()


if __name__ == "__main__":  # self-check with a fake API: no key, no credits
    import io, numpy as np
    sent = []

    def fake(path, data=None, ctype="application/json", timeout=30):
        sent.append((path, data, ctype))
        if path == "/voices":
            return json.dumps({"voices": [{"voice_id": "abc123", "name": "Ana - Warm, Calm", "preview_url": "https://p/a.mp3",
                                           "labels": {"accent": "american", "gender": "female", "language": "en"}}]}).encode()
        if path.startswith("/shared-voices"):
            return json.dumps({"voices": [
                {"voice_id": "b1", "public_owner_id": "o1", "name": "Luisa", "language": "es", "accent": "latin american",
                 "verified_languages": [{"language": "en"}, {"language": "es"}, {"language": "fr"}]},
                {"voice_id": "m1", "public_owner_id": "o2", "name": "Mari", "language": "es", "accent": "mexican",
                 "is_added_by_user": True, "verified_languages": [{"language": "es"}]}]}).encode()
        if path.startswith("/voices/add/"):
            return json.dumps({"voice_id": "new9"}).encode()
        if path.startswith("/text-to-speech/"):
            return np.array([1, -2, 3], np.int16).tobytes()
        return json.dumps({"text": " play despacito "}).encode()
    real, _call = _call, fake
    assert voices() == [{"id": "abc123", "name": "Ana", "about": "Warm, Calm", "accent": "american", "gender": "female",
                         "preview": "https://p/a.mp3", "langs": ["en"]}], voices()
    assert [v["name"] for v in library("es")] == ["Mari"] and library("es")[0]["added"]
    assert [v["name"] for v in library("bilingual")] == ["Luisa"] and library("bilingual")[0]["owner"] == "o1"
    assert add_voice("o1", "b1", "Luisa") == "new9" and sent[-1][0] == "/voices/add/o1/b1"
    out = np.frombuffer(synth("hola"), np.int16)
    assert list(out) == [1, 1, -2, -2, 3, 3], out  # mono 48 kHz -> stereo for Discord
    assert sent[-1][0] == "/text-to-speech/abc123?output_format=pcm_48000", "no voice ID: the account's first voice"
    assert json.loads(sent[-1][1]) == {"text": "hola", "model_id": TTS_MODEL}
    synth("One sec, checking.", "v1", "en")  # the accent is fixed, not guessed from a short line
    assert json.loads(sent[-1][1]) == {"text": "One sec, checking.", "model_id": TTS_MODEL, "language_code": "en"}
    assert transcribe(np.zeros(1600, np.float32), "en") == "play despacito"
    path, body, ctype = sent[-1]
    assert path == "/speech-to-text" and ctype.startswith("multipart/form-data; boundary=")
    assert b'name="file_format"\r\n\r\npcm_s16le_16' in body and b'name="language_code"\r\n\r\nen' in body
    assert body.count(b"\x00\x00") >= 1600 and b'filename="speech.pcm"' in body  # 0.1 s of 16-bit silence
    _call = real
    keyring.get_password = lambda *a: "k"  # a refused key comes back as a readable error, not a stack trace

    def refuse(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 401, "", {}, io.BytesIO(b'{"detail": {"message": "Invalid API key"}}'))
    urllib.request.urlopen = refuse
    try:
        voices()
        raise AssertionError("should fail")
    except ElevenLabsError as e:
        assert str(e) == "ElevenLabs said: Invalid API key", e
    print("elevenlabs OK")
