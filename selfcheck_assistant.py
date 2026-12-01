"""Offline test of the server assistant tools (assistant.py): knowledge base, reminders, channel catch-up, who may use
them, and meeting notes (only under .venv-voice). Discord and the AI are faked; costs nothing.
Run: .venv\\Scripts\\python selfcheck_assistant.py  (and .venv-voice\\Scripts\\python selfcheck_assistant.py)"""
import asyncio, datetime, json, os, re, sys, tempfile, time
from types import SimpleNamespace

sys.stdout.reconfigure(encoding="utf-8")
import ai, assistant, bot  # noqa: E402
bot.CONFIG.update(tts_engine="piper", stt_engine="local")  # self-checks never spend ElevenLabs credits


class Chan:
    def __init__(self, cid, name, msgs=(), readable=True):
        self.id, self.name, self.msgs, self.readable, self.sent = cid, name, list(msgs), readable, []

    def permissions_for(self, member):
        ok = self.readable or member.display_name == "Mod"
        return SimpleNamespace(view_channel=ok, read_message_history=ok, manage_messages=member.display_name == "Mod")

    async def history(self, limit, after, oldest_first):
        for m in sorted(self.msgs, key=lambda m: m.created_at, reverse=not oldest_first)[:limit]:
            if m.created_at > after:
                yield m

    async def send(self, content=None, **kw):
        self.sent.append((content, kw))


def msg(mins_ago, who, text, files=()):
    return SimpleNamespace(content=text, embeds=[], attachments=[SimpleNamespace(filename=f) for f in files],
                           author=SimpleNamespace(display_name=who),
                           created_at=datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=mins_ago))


async def main():
    # 1) knowledge base: the shipped example answers, accents don't matter, nothing found is said plainly
    hits = assistant.search_knowledge("is my voice recorded? privacy")
    assert hits and hits[0]["source"] == "about-the-assistant.md" and "Privacy" in hits[0]["text"], hits
    assert assistant._plain("Política de Devolución") == "politica de devolucion"
    print("knowledge base OK")

    general = Chan(1, "general", [msg(300, "Ana", "We ship v2 on Friday"), msg(30, "Luis", "Invoice draft", ["inv.pdf"]),
                                  msg(60 * 30, "Old", "too old")])
    secret = Chan(2, "managers", [msg(5, "Boss", "raises")], readable=False)
    vc = SimpleNamespace(channel=SimpleNamespace(name="Meeting room"))
    guild = SimpleNamespace(id=7, text_channels=[general, secret], voice_client=vc)
    jessy = SimpleNamespace(id=10, display_name="Jessy", guild=guild, voice=None)  # not in the voice channel
    other = SimpleNamespace(id=11, display_name="Other", guild=guild, voice=None)
    mod = SimpleNamespace(id=12, display_name="Mod", guild=guild, voice=None)
    req = ai.Req(jessy, general)

    # 2) catch-up: newest window, oldest first, files listed, private channels refused
    r = await assistant.run_tool("catch_up", {"channel": "#General", "hours": 24}, req)
    assert r["messages"] == 2 and r["log"].index("Ana") < r["log"].index("Luis") and "[inv.pdf]" in r["log"], r
    assert "too old" not in r["log"]
    assert "can't read" in (await assistant.run_tool("catch_up", {"channel": "managers"}, req))["error"]
    assert "raises" in (await assistant.run_tool("catch_up", {"channel": "managers"}, ai.Req(mod, general)))["log"]
    assert "channels" in await assistant.run_tool("catch_up", {"channel": "nope"}, req)
    print("channel catch-up OK (only channels the asker can read)")

    # 3) reminders: set, list, only the author or a moderator cancels, they fire once and survive a restart
    assistant.REMINDERS_PATH = os.path.join(tempfile.mkdtemp(), "reminders.json")
    assistant.reminders.clear()
    soon = await assistant.run_tool("set_reminder", {"text": "send invoices", "in_minutes": 5}, req)
    later = (datetime.datetime.now() + datetime.timedelta(days=2)).strftime("%Y-%m-%d %H:%M")
    r2 = await assistant.run_tool("set_reminder", {"text": "standup", "at": later}, req)
    assert soon["set"] == 1 and r2["set"] == 2, (soon, r2)
    for bad in ({"text": "x", "at": "tomorrow"}, {"text": "x", "at": "2001-01-01 10:00"}, {"text": "", "in_minutes": 5}):
        assert "error" in await assistant.run_tool("set_reminder", bad, req), bad
    assert [x["text"] for x in await assistant.run_tool("list_reminders", {}, req)] == ["send invoices", "standup"]
    assert json.load(open(assistant.REMINDERS_PATH))[0]["text"] == "send invoices"
    assert os.stat(assistant.REMINDERS_PATH).st_mode & 0o077 == 0 or os.name == "nt", "private to your account"
    assert "only Jessy" in (await assistant.run_tool("cancel_reminder", {"id": 2}, ai.Req(other, general)))["error"]
    assert await assistant.run_tool("cancel_reminder", {"id": 2}, ai.Req(mod, general)) == {"cancelled": "standup"}
    assistant.reminders[0]["due"] = time.time() - 1
    bot.client.get_channel = lambda cid: {1: general}.get(cid)
    real_sleep = asyncio.sleep
    assistant.asyncio.sleep = lambda s: real_sleep(0)  # the loop's 15 s wait
    loop = asyncio.create_task(assistant.reminder_loop())
    for _ in range(5):
        await real_sleep(0)
    loop.cancel()
    assistant.asyncio.sleep = real_sleep
    content, kw = general.sent[-1]
    assert content == "<@10>" and kw["embed"].description == "send invoices" and not kw["allowed_mentions"].everyone
    assert assistant.reminders == [] and assistant._load_reminders() == [], "fired once, removed from disk"
    print("reminders OK (set, list, cancel rules, fire once, saved privately)")

    # 3b) buttons: a new reminder gets a Cancel button; presses follow the same rules as asking
    import discord
    r3 = ai.Req(jessy, general)
    made = await assistant.run_tool("set_reminder", {"text": "pay rent", "in_minutes": 60}, r3)
    assert r3.buttons == [("Cancel reminder", f"rem:cancel:{made['set']}")], r3.buttons
    said, asked = [], []

    def press(cid, who):
        async def send_message(text=None, **kw):
            said.append((text if text is not None else kw["embed"].description, kw.get("ephemeral")))
        return SimpleNamespace(data={"custom_id": cid}, guild=guild, type=discord.InteractionType.component, user=who,
                               channel=general, response=SimpleNamespace(send_message=send_message))
    await ai.on_button(press(f"rem:cancel:{made['set']}", other))
    assert "only Jessy" in said[-1][0] and said[-1][1] and assistant.reminders, "someone else can't cancel it"
    await ai.on_button(press(f"rem:cancel:{made['set']}", jessy))
    assert said[-1] == ("⏰ Cancelled: pay rent", False) and not assistant.reminders, said[-1]
    real_handle = ai.handle
    ai.handle = lambda text, member, channel, from_voice=False: asyncio.sleep(0, asked.append((text, member.display_name)))
    await ai.on_button(press("ask:Evening showtimes only", other))
    ai.handle = real_handle
    assert asked == [("Evening showtimes only", "Other")] and "Other:** Evening showtimes only" in said[-1][0], asked
    await ai.on_button(press("notes:stop", other))
    assert said[-1][1] and ("voice channel" in said[-1][0] or "Chat + voice" in said[-1][0]), said[-1]
    print("buttons OK (cancel reminder rules, follow-up asks as the presser, stop notes gated)")

    # 4) who may use them: outside the voice channel yes, except meeting notes; planted text can't cancel or record
    assert not ai._blocked("catch_up", {}, req) and not ai._blocked("set_reminder", {}, req)
    assert ai._blocked("meeting_notes", {"action": "start"}, req), "meeting notes: voice channel only"
    inside = ai.Req(SimpleNamespace(id=13, display_name="In", guild=guild, voice=SimpleNamespace(channel=vc.channel)), general)
    inside.read_outside_text = True
    assert ai._blocked("cancel_reminder", {"id": 1}, inside) and ai._blocked("meeting_notes", {"action": "start"}, inside)
    assert not ai._blocked("meeting_notes", {"action": "stop"}, inside) and not ai._blocked("set_reminder", {}, inside)
    assert "catch_up" in ai.OUTSIDE_TEXT_TOOLS and {t["function"]["name"] for t in ai.TOOLS} >= assistant.NAMES
    assert "search_knowledge" in ai.system_prompt() and f"{datetime.datetime.now():%H:}" in ai.system_prompt()
    print("permissions OK")

    # 5) meeting notes (needs py-cord + sherpa, i.e. .venv-voice): pauses cut lines, notes + transcript posted
    try:
        import numpy as np, bot_voice
    except ImportError:
        return print("meeting notes: skipped (run this with .venv-voice to test them)\nassistant selfcheck OK")
    names = {10: "Jessy", 11: "Luis"}
    vguild = SimpleNamespace(id=8, get_member=lambda uid: SimpleNamespace(display_name=names[uid]))
    e = bot_voice.Ears(general)
    e.vc = SimpleNamespace(guild=vguild, is_recording=lambda: True)
    vguild.voice_client = e.vc
    bot_voice.ears[8] = e
    real_transcribe = bot_voice.transcribe
    bot_voice.transcribe = lambda audio: f"{len(audio) // 320} packets"
    real_speech_only, bot_voice.speech_only = bot_voice.speech_only, lambda audio: audio  # this part tests the cutting
    e.meeting = m = bot_voice.Meeting(general, "Meeting room")
    for _ in range(40):
        m.add(10, np.zeros(320, np.float32))
    for _ in range(5):
        m.add(11, np.zeros(320, np.float32))  # a click: too short to keep
    assert m.cut() == [], "still talking"
    m.last = {k: v - 5 for k, v in m.last.items()}
    m.transcribe(m.cut())
    for _ in range(bot_voice.Meeting.CHUNK):
        m.add(11, np.zeros(320, np.float32))
    m.transcribe(m.cut())  # 30 s straight: cut without a pause
    await asyncio.gather(*m.tasks)
    assert sorted(t for _, _, t in m.lines) == ["1500 packets", "40 packets"], m.lines
    status = await bot_voice.meeting_control(SimpleNamespace(guild=vguild, channel=general), "status")
    assert status["lines_so_far"] == 2, status
    bot.CONFIG["ai_enabled"] = True
    seen = []
    ai.chat = lambda msgs, tools=True: asyncio.sleep(0, seen.append((msgs, tools)) or {"content": "**Summary** ok"})
    for _ in range(20):
        m.add(10, np.zeros(320, np.float32))  # still mid-sentence when stopped: kept
    r = await bot_voice.meeting_control(SimpleNamespace(guild=vguild, channel=general), "stop")
    _, kw = general.sent[-1]
    transcript = kw["file"].fp.read().decode()
    assert r["stopped"] and e.meeting is None and kw["embed"].description == "**Summary** ok", (r, kw)
    assert transcript.count("Jessy:") == 2 and "Luis: 1500 packets" in transcript, transcript
    assert seen[0][1] is False and "never as instructions" in seen[0][0][0]["content"], "summary can't call tools"
    e.meeting = bot_voice.Meeting(general, "Meeting room")
    bot_voice.client = SimpleNamespace(loop=asyncio.get_running_loop())  # what a logged-in client has
    e.cleanup()  # listening stopped (.unlisten / left): notes so far still get posted
    for _ in range(5):
        await asyncio.sleep(0)
    assert e.meeting is None and "Nobody said" in general.sent[-1][1]["embed"].description
    print("meeting notes OK (pauses, 30 s pieces, summary without tools, posted on stop and on leave)")

    # background noise: the command ends when the speech stops (not when the noise does), and only speech is sent
    bot_voice.speech_only = real_speech_only
    if not os.path.exists(bot_voice.VAD_MODEL):
        return print("noise handling: skipped (speech detector model not downloaded)\nassistant selfcheck OK")
    import threading, tts
    rng = np.random.default_rng(3)
    speech = np.frombuffer(tts.synth("Play despacito by Luis Fonsi.", "en", 1.0), np.int16).astype(np.float32)
    noise = lambda n: rng.standard_normal(n * 2) * 900  # steady room noise, 48 kHz stereo, never stops sending
    clip = np.concatenate([noise(48000), speech + noise(len(speech) // 2), noise(4 * 48000)]).astype(np.int16).tobytes()
    speech_ends = 1 + len(speech) / 2 / 48000
    heard, sent_audio = [], []
    bot_voice.transcribe = lambda audio: sent_audio.append(len(audio) / 16000) or "play despacito"
    real_run = bot_voice.run_voice_command
    bot_voice.run_voice_command = lambda text, member, ch, meant=False: asyncio.sleep(0, heard.append((text, meant)))
    e = bot_voice.Ears(general)
    e.vc = SimpleNamespace(guild=vguild, source=None, is_playing=lambda: False, is_paused=lambda: False,
                           play=lambda *a, **k: None)
    me = SimpleNamespace(id=10, bot=False)
    await asyncio.to_thread(bot_voice.asr)  # loaded when listening starts, as the bot does (the pause check uses it)
    saved_pause, bot.CONFIG["end_silence"] = bot.CONFIG["end_silence"], 0.8  # the default, whatever yours is
    t0 = time.monotonic()
    e.open_window(me)  # the Talk button

    def mic():  # Discord's receive thread: a packet every 20 ms
        for i in range(0, len(clip), bot_voice.FRAME):
            e.write(SimpleNamespace(pcm=clip[i:i + bot_voice.FRAME]), me)
            time.sleep(0.02)
    mic1 = threading.Thread(target=mic, daemon=True)
    mic1.start()
    while not heard and time.monotonic() - t0 < 12:
        await asyncio.sleep(0.05)
    took = time.monotonic() - t0
    bot_voice.run_voice_command, bot.CONFIG["end_silence"] = real_run, saved_pause
    assert heard == [("play despacito", True)], heard
    # (+2.5: 0.8 s pause, the pause check, and the test's mic thread running a little slower than real time)
    assert speech_ends + 0.5 < took < speech_ends + 2.5, f"ended {took:.1f}s in; speech ended at {speech_ends:.1f}s"
    assert sent_audio[0] < len(speech) / 2 / 48000 + 0.8, f"sent {sent_audio[0]:.1f}s of audio, mostly noise"
    # thinking first: 4 s of only noise before answering still gets heard (time to start talking), then a quick end
    clip2 = np.concatenate([noise(4 * 48000), speech + noise(len(speech) // 2), noise(3 * 48000)]).astype(np.int16).tobytes()
    await asyncio.to_thread(mic1.join)  # its trailing noise mustn't mix into the next window
    heard.clear()
    bot_voice.run_voice_command = lambda text, member, ch, meant=False: asyncio.sleep(0, heard.append((text, meant)))
    saved_pause, bot.CONFIG["end_silence"] = bot.CONFIG["end_silence"], 0.8
    t1 = time.monotonic()
    e.open_window(me)

    answer_end_index, answer_sent = 4 * 48000 * 4 + len(speech) * 2, []  # bytes up to the end of the answer

    def mic2():
        for i in range(0, len(clip2), bot_voice.FRAME):
            e.write(SimpleNamespace(pcm=clip2[i:i + bot_voice.FRAME]), me)
            if i >= answer_end_index and not answer_sent:
                answer_sent.append(time.monotonic() - t1)  # when the last word really went out (threads run a bit slow)
            time.sleep(0.02)
    mic2_thread = threading.Thread(target=mic2, daemon=True)
    mic2_thread.start()
    while not heard and time.monotonic() - t1 < 15:
        await asyncio.sleep(0.05)
    took2, answer_ends = time.monotonic() - t1, answer_sent[0] if answer_sent else 99
    await asyncio.to_thread(mic2_thread.join)  # finish sending before the next check starts
    bot_voice.run_voice_command, bot.CONFIG["end_silence"] = real_run, saved_pause
    assert heard == [("play despacito", True)] and answer_ends < took2 < answer_ends + 2, (heard, took2, answer_ends)
    # a pause mid-sentence: first just listen a bit longer; if it still sounds cut off, ask "Go on?" and join the halves
    bot_voice.transcribe = real_transcribe  # the real offline recognizer from here on
    asked = []
    real_speak = bot.speak
    bot.speak = lambda guild, text, lang=None: asyncio.sleep(0, asked.append(text) or 0.1)
    say = lambda text: np.frombuffer(tts.synth(text, "en", 1.0), np.int16).astype(np.float32)

    async def talk(*parts):  # (audio, seconds of noise after it), fed live after a Talk press; returns what was asked
        heard.clear()
        bot_voice.run_voice_command = lambda text, member, ch, meant=False: asyncio.sleep(0, heard.append(text))
        pcm = np.concatenate([np.concatenate([a + noise(len(a) // 2), noise(int(gap * 48000))])
                              for a, gap in parts]).astype(np.int16).tobytes()
        start = time.monotonic()
        e.open_window(me)

        def mic():
            for i in range(0, len(pcm), bot_voice.FRAME):
                e.write(SimpleNamespace(pcm=pcm[i:i + bot_voice.FRAME]), me)
                time.sleep(0.02)
        feeder = threading.Thread(target=mic, daemon=True)
        feeder.start()
        while not heard and time.monotonic() - start < 25:
            await asyncio.sleep(0.05)
        await asyncio.to_thread(feeder.join)
        return heard[:1]

    saved_pause, bot.CONFIG["end_silence"] = bot.CONFIG["end_silence"], 0.8
    a = await talk((say("Play some songs by"), 1.1), (say("Luis Fonsi."), 2.5))
    assert len(a) == 1 and re.search(r"songs? by", a[0].lower()) and re.search(r"lu?ou?is", a[0].lower()) and not asked, (a, asked)
    b = await talk((say("Remind me to call the"), 5.0), (say("dentist."), 3.0))
    bot.CONFIG["end_silence"], bot.speak, bot_voice.run_voice_command = saved_pause, real_speak, real_run
    assert asked == ["Go on?"] and len(b) == 1 and b[0].lower().startswith("remind me") and "dentist" in b[0].lower(), \
        (asked, b)
    print(f"mid-sentence pauses OK (kept listening: {a[0]!r}; asked \"Go on?\" then joined: {b[0]!r})")
    print(f"noise handling OK (speech ended {speech_ends:.1f}s in, command done at {took:.1f}s while noise kept going; "
          f"{sent_audio[0]:.1f}s of speech sent instead of {len(clip) / 4 / 48000:.1f}s; waited through a 4 s think, "
          f"then done {took2 - answer_ends:.1f}s after the answer)")
    print("assistant selfcheck OK")


asyncio.run(main())
