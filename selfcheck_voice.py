"""Offline test of the voice pipeline: Windows TTS says the command, we feed it in as Discord packets.
Run: .venv-voice\\Scripts\\python selfcheck_voice.py"""
import asyncio, os, subprocess, sys, tempfile, time, wave
from types import SimpleNamespace

import numpy as np

import bot
import bot_voice as bv
bot.CONFIG.update(tts_engine="piper", stt_engine="local")  # self-checks never spend ElevenLabs credits


def tts_48k_stereo(text: str, rate: int = 175) -> bytes:
    path = os.path.join(tempfile.gettempdir(), "selfcheck_voice.wav")
    if sys.platform == "darwin":  # the Mac's own voice; mono -> L/R like Discord sends
        subprocess.run(["say", "-v", "Samantha", "-r", str(rate), "-o", path, "--data-format=LEI16@48000", text], check=True)
        with wave.open(path) as w:
            return np.repeat(np.frombuffer(w.readframes(w.getnframes()), np.int16), 2).tobytes()
    ps = (f"Add-Type -AssemblyName System.Speech; $s=New-Object System.Speech.Synthesis.SpeechSynthesizer; "
          f"$s.SetOutputToWaveFile('{path}', (New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo 48000,16,2)); "
          f"$s.Speak('{text.replace(chr(39), chr(39) * 2)}'); $s.Dispose()")
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True)
    with wave.open(path) as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (48000, 2, 2)
        return w.readframes(w.getnframes())


async def main():
    assert bv.parse("Hey bot, play Peso Pluma.") == ("play", "peso pluma")
    assert bv.parse("Pon Bad Bunny") == ("play", "bad bunny")
    assert bv.parse("siguiente") == ("skip", "")
    assert bv.parse("Hey Botplay Despacito") == ("play", "despacito")
    assert bv.parse("what's up")[0] is None
    # real transcripts from bot.log
    assert bv.parse("Hey bud, stop.") == ("stop", "")
    assert bv.parse("Hey bud, next song.")[0] == "skip"
    assert bv.parse("But. Hey, but. Play Peso Pluma") == ("play", "peso pluma")
    assert bv.parse("But. Hey but se escuchó.")[0] is None
    assert len(bv.to_16k(b"\0" * bv.FRAME)) == 320  # 20 ms at 16 kHz

    # chatter without the wake word must not trigger, even with the more eager threshold
    quiet = bv.Ears(channel=None)
    chatter = tts_48k_stereo("Hey, what's up man, did you see the game last night? That was crazy.")
    for i in range(0, len(chatter) - bv.FRAME + 1, bv.FRAME):
        quiet.write(SimpleNamespace(pcm=chatter[i:i + bv.FRAME]), SimpleNamespace(id=3))
    assert quiet.speaker is None, "false trigger on chatter"

    # say whatever wake word is set in the app
    pcm = tts_48k_stereo(f"{bv.CONFIG['wake_word']}. Play despacito.") + b"\0" * bv.FRAME * 10
    me = SimpleNamespace(id=1)  # bare id, like discord.Object without the members intent
    other = SimpleNamespace(id=2, bot=False)
    ran = []

    async def fake_handle(member):  # stands in for Ears.handle minus Discord
        while time.monotonic() - ears.last < bv.CONFIG["end_silence"]:
            await asyncio.sleep(0.1)
        text = bv.transcribe(np.concatenate(ears.command))
        print("heard after wake word:", repr(text), f"({len(ears.command) * 0.02:.2f}s of audio)")
        ran.append((member.id, bv.parse(text)))

    ears = bv.Ears(channel=None)
    ears.handle = fake_handle
    bv.client.loop = asyncio.get_running_loop()
    for i in range(0, len(pcm) - bv.FRAME + 1, bv.FRAME):
        ears.write(SimpleNamespace(pcm=pcm[i:i + bv.FRAME]), me)
        ears.write(SimpleNamespace(pcm=pcm[i:i + bv.FRAME]), other)  # second speaker: must be ignored after lock
        await asyncio.sleep(0)
    assert ears.speaker is me, f"wake word {bv.CONFIG['wake_word']!r} not detected in Windows TTS speech (may also be hard to hear live)"
    ears.last = time.monotonic()
    await asyncio.sleep(bv.CONFIG["end_silence"] + 0.5)
    while not ran:
        await asyncio.sleep(0.1)
    print("result:", ran)
    assert ran[0][0] == 1 and ran[0][1][0] == "play" and "despacito" in ran[0][1][1], ran

    # wake word, then a pause: Discord sends nothing while you're quiet, so the pause flush must trigger it
    word = np.frombuffer(tts_48k_stereo(bv.CONFIG["wake_word"]), np.int16)
    end = np.flatnonzero(np.abs(word) > 600)[-1] + 1  # cut the TTS file's trailing silence: Discord wouldn't send it
    word = word[:end + (-end) % (bv.FRAME // 2)].tobytes()
    paused = bv.Ears(channel=None)
    paused.handle = lambda user: asyncio.sleep(0)
    for i in range(0, len(word) - bv.FRAME + 1, bv.FRAME):
        paused.write(SimpleNamespace(pcm=word[i:i + bv.FRAME]), me)
    assert paused.speaker is None, "should still be waiting for more audio here"
    t = time.monotonic()
    flusher = asyncio.create_task(paused.flush_pauses(SimpleNamespace(is_recording=lambda: True)))
    while paused.speaker is None and time.monotonic() - t < 2:
        await asyncio.sleep(0.01)
    flusher.cancel()
    print(f"wake word + pause: chime after {(time.monotonic() - t) * 1000:.0f} ms of quiet")
    assert paused.speaker is me and time.monotonic() - t < 0.4, "pause flush didn't trigger the wake word"

    # 🎤 Talk button: no wake word, locks onto whoever pressed it and opens the command window
    talk, handled = bv.Ears(channel=None), []

    async def window(user, meant=False):  # stands in for the real listening window, which stays open a few seconds
        handled.append(user.id)
        await asyncio.sleep(0.4)
    talk.handle = window
    bv.ears[5] = talk
    press = lambda uid: SimpleNamespace(user=SimpleNamespace(id=uid, guild=SimpleNamespace(id=5)), channel="text",
                                        guild=SimpleNamespace(voice_client=SimpleNamespace(is_recording=lambda: True)))
    talk.vc = SimpleNamespace(source=None)
    reply = await bv.push_to_talk(press(9))
    await asyncio.sleep(0.05)
    assert talk.speaker.id == 9 and handled == [9] and "Listening" in reply, (talk.speaker, reply)
    assert "Listening" in await bv.push_to_talk(press(9)), "tapping Talk again yourself must not say 'someone else'"
    assert handled == [9], "...and must not open a second window"
    assert "Someone else" in await bv.push_to_talk(press(10)), "a friend can't take the mic mid-sentence"
    await asyncio.sleep(0.5)  # the window ended without releasing the lock (like a crash would)
    assert "Listening" in await bv.push_to_talk(press(10)), "a stuck lock must not block anyone"
    print("push-to-talk OK (same person twice, someone else, stuck lock)")

    # chime while the music is paused: briefly un-pause (held silent) so the chime plays, then pause again
    state = {"paused": True}
    song = bot.Interruptible(SimpleNamespace(read=lambda: bytes(bv.FRAME), cleanup=lambda: None))
    talk.vc = SimpleNamespace(source=SimpleNamespace(original=song), is_paused=lambda: state["paused"],
                              is_playing=lambda: not state["paused"], resume=lambda: state.update(paused=False))
    got_song, was_paused = talk.chime()
    assert got_song is song and was_paused and not state["paused"] and song.hold and song.inject.endswith(bv.CHIME)
    print("chime plays while paused OK")

    # after the AI asks a question: lock onto that person and take their answer, no wake word
    answer, got = bv.Ears(channel=None), []
    answer.handle = lambda user, meant=False: asyncio.sleep(0, got.append(user.id))
    bv.ears[6] = answer
    member = SimpleNamespace(id=21, guild=SimpleNamespace(id=6, voice_client=SimpleNamespace(is_recording=lambda: True)))
    await bv.listen_for_answer(member, "text")
    await asyncio.sleep(0.05)
    assert answer.speaker is member and got == [21], (answer.speaker, got)
    print("listens for the answer OK")

    # second listen: what the spotter missed, the big recognizer checks (name first, then maybe a command)
    second, cmds, windows = bv.Ears(channel="text"), [], []
    second.vc = SimpleNamespace(guild=SimpleNamespace(get_member=lambda uid: SimpleNamespace(id=uid)))
    second.open_window = lambda m: windows.append(m.id)
    real_run, bv.run_voice_command = bv.run_voice_command, lambda text, m, ch, meant=False: asyncio.sleep(0, cmds.append(text))
    name = bv.CONFIG["wake_word"].split()[-1]
    say16 = lambda t, r=175: bv.to_16k(tts_48k_stereo(t, r))
    await second.second_listen(me, say16(f"{bv.CONFIG['wake_word']}, play despacito", 330))  # said fast
    await second.second_listen(me, say16(bv.CONFIG["wake_word"]))
    await second.second_listen(me, say16(f"I'm on {name} right now"))
    await second.second_listen(me, say16("hey did you see the game last night"))
    bv.run_voice_command = real_run
    assert len(cmds) == 1 and "play" in cmds[0].lower() and windows == [1], (cmds, windows)  # song name may be misheard
    assert bv.after_wake(f"on {name} right now.") is None and bv.after_wake(f"A {name}, skip") == "skip"
    assert bv.after_wake(f"Hey {name}, play X") == "play x" and bv.after_wake(f"{name}.") == ""
    assert bv.after_wake(f"I'm on {name} right now") is None and bv.after_wake("hey did you see it") is None
    print("second listen: fast wake word + command, wake word alone, chatter ignored OK")
    for t in ("skip", f"{name}, skip", f"hey {name} stop the music", "para", "next song", "pausa"):
        assert bv.quick_command(t), t
    for t in ("sí, guárdala para el gym", "save it for next time", "save the queue as gym", "ponle algo tranquilo para trabajar"):
        assert not bv.quick_command(t), t  # ordinary words in a request: the AI gets the whole sentence
    print("quick commands only when said on their own OK")

    chime = np.frombuffer(bv.CHIME, np.int16)[::2] / 32767
    assert 0.7 < np.abs(chime).max() < 0.8 and np.abs(chime[:480]).max() > 0.7, "chime: loud, full volume within 10 ms"
    print("voice selfcheck OK")


asyncio.run(main())
