"""Offline test of the now-playing card and buttons: real YouTube songs, fake Discord.
Run: .venv\\Scripts\\python selfcheck_card.py   or   .venv-voice\\Scripts\\python selfcheck_card.py voice"""
import asyncio, sys, time
from types import SimpleNamespace

sys.stdout.reconfigure(encoding="utf-8")  # the card text has ▶ and 🔘
if len(sys.argv) > 1:
    import bot_voice  # noqa: F401  wraps songs in Interruptible, like the real voice bot
import bot
import discord

bot.CONFIG["card_refresh"] = 5  # the bot never edits faster than every 5 s
bot.CONFIG["intros"] = ["Sure!"]  # your own config may have none; the checks below look for one
bot.CONFIG.update(tts_engine="piper", stt_engine="local")  # self-checks never spend ElevenLabs credits


class Msg:
    def __init__(self, content, embed, view):
        self.content, self.embed, self.view, self.edits = content, embed, view, 0

    async def delete(self):
        self.deleted = True

    async def edit(self, embed=None, view="keep"):
        self.embed, self.edits = embed, self.edits + 1
        if view != "keep":
            self.view = view


class Chan:
    def __init__(self): self.msgs = []

    async def send(self, content=None, embed=None, view=None):
        self.msgs.append(Msg(content, embed, view))
        return self.msgs[-1]


class VC:
    channel = SimpleNamespace(name="music-vc")

    def __init__(self): self.source = None; self.after = None; self.paused = False; self.task = None

    def is_connected(self): return True
    def is_recording(self): return False
    def is_playing(self): return self.source is not None and not self.paused
    def is_paused(self): return self.source is not None and self.paused
    def pause(self): self.paused = True
    def resume(self): self.paused = False

    def play(self, src, after=None):
        self.gap = time.monotonic() - getattr(self, "stopped_at", time.monotonic())  # silence between songs
        self.played = getattr(self, "played", []) + ["thinking" if getattr(src, "thinking", False) else "song"]
        self.source, self.after = src, after
        self.task = asyncio.create_task(self.pump())

    async def pump(self):  # like the real player: one read per 20 ms unless paused
        while self.source:
            if not self.paused:
                await asyncio.to_thread(self.source.read)  # real player reads on its own thread
            await asyncio.sleep(0.02)

    def stop(self):
        self.stopped_at = time.monotonic()
        src, self.source = self.source, None
        if src:
            src.cleanup()
            if self.after:  # the thinking sound is played without one
                self.after(None)

    async def disconnect(self):
        self.left = True
        self.stop()


class Resp:
    def __init__(self): self.sent = []
    async def defer(self): pass
    async def send_message(self, text=None, ephemeral=False, embed=None, view=None):
        self.sent.append((text or embed, ephemeral, view))

    async def send_modal(self, modal): self.modal = modal


async def main():
    bot.client.loop = asyncio.get_running_loop()
    vc, chan = VC(), Chan()
    guild = SimpleNamespace(id=7, voice_client=vc)
    bot.queues[7].extend(["peso pluma ella baila sola", "bad bunny titi me pregunto", "karol g provenza"])
    bot.requesters["peso pluma ella baila sola"] = "Tester"
    await bot.play_next(guild, chan)
    msg = chan.msgs[-1]
    e = msg.embed
    assert vc.played == ["thinking", "song"], f"thinking sound during the first load, then the song: {vc.played}"
    assert bot.busy[7] == 0
    await bot.speak(guild, "**Arre pues**, ahí te va 🔥")
    assert len(vc.source.original.inject) > 48000, "a spoken reply must cut into the music"
    song = vc.source.original
    bot.thinking(guild, True)  # the AI starts working while music plays
    assert song.overlay is not None and vc.source.original is song, "tone mixed over the music, song keeps playing"
    bot.thinking(guild, False)
    assert song.overlay is None
    print("thinking sound during load and over music, spoken reply over music OK")

    # voice volume is its own setting: music at 50%, voice at 150% -> speech plays at exactly 1.5x
    import tts
    real_synth, saved = tts.synth, (vc.source.volume, bot.CONFIG["tts_volume"])
    tts.synth = lambda *a: (b"\xe8\x03" * 2) * 48000  # constant level 1000
    vc.source.volume, bot.CONFIG["tts_volume"] = 0.5, 1.5
    song.inject = b""
    await bot.speak(guild, "x")
    level = int.from_bytes(song.inject[-2:], "little", signed=True)
    assert level == 3000, f"{level} (1000 x 1.5 voice / 0.5 music volume, so it comes out at 1.5x after the music's 50%)"
    # music paused (someone said "pause"): the reply is still spoken, the song doesn't move on, and stays paused after
    song.inject, song.hold = b"", False
    tts.synth = lambda *a: (b"\xe8\x03" * 2) * 9600  # 0.2 s of speech
    vc.pause()
    secs = await bot.speak(guild, "Champions League: nine games today.")
    assert secs > 0 and not vc.paused and song.hold and song.inject, "paused music must not mute the reply"
    for _ in range(50):
        if vc.paused:
            break
        await asyncio.sleep(0.05)
    assert vc.paused and not song.hold and not song.inject, "back to paused once the reply has been said"
    vc.resume()  # the checks below expect the song playing
    tts.synth, (vc.source.volume, bot.CONFIG["tts_volume"]) = real_synth, saved
    song.inject = b""
    print("reply spoken over paused music, which stays paused OK")
    await bot.refresh(guild)  # the card may have refreshed while the music was at 50% for this check
    e = msg.embed
    print("voice volume independent of music volume OK")
    print("content:", msg.content, "| author:", e.author.name, "| title:", e.title[:40])
    assert msg.content in bot.CONFIG["intros"] and e.author.name == "▶  Now playing" and "youtube.com" in e.url
    labels = [c.label or str(c.emoji) for c in msg.view.children]
    print("buttons:", labels)
    print("card text:", repr(e.description), "| footer:", e.footer.text)
    assert "i.ytimg.com" in e.thumbnail.url and "●" in e.description and "DEL Records" in e.description
    assert "M views" in e.description, e.description
    assert len(labels) == 5 and labels[-1] == "More ▾", labels
    assert ("Talk" in labels) == (bot.push_to_talk is not None) != ("Queue" in labels), "Talk in voice mode, else Queue"
    assert f"🔊 {bot.volume_of(guild)}%" in e.footer.text and "Requested by Tester" in e.footer.text, e.footer.text
    print("fields:", [(f.name, f.value[:40]) for f in e.fields])

    t = time.monotonic()  # let the bar move and the prefetch look up song 2's title (YouTube speed varies)
    while time.monotonic() - t < 30 and (time.monotonic() - t < 11 or "bad bunny titi me pregunto" not in bot.titles):
        await asyncio.sleep(0.5)
    await bot.refresh(guild)
    e = msg.embed
    print("after 13 s:", e.description, "| up next:", [f.value for f in e.fields if f.name == "Up next"])
    assert msg.edits >= 2 and not e.description.startswith("`0:00`")
    assert any("Tit" in f.value for f in e.fields if f.name == "Up next"), "up next should show the real title"

    # new buttons: queue (anyone, private), volume -/+, repeat
    r = Resp()
    await bot.press("queue", SimpleNamespace(guild=guild, user=SimpleNamespace(voice=None), response=r))
    assert r.sent and r.sent[0][1] and "Queue" in r.sent[0][0].title, "queue list must be private"
    me_in = SimpleNamespace(voice=SimpleNamespace(channel=VC.channel))
    vols = []
    real_action = bot.app_action
    bot.app_action = lambda g, a: (vols.append(a["value"]), asyncio.sleep(0))[1]
    await bot.press("vol_up", SimpleNamespace(guild=guild, user=me_in, response=Resp()))
    await bot.press("vol_down", SimpleNamespace(guild=guild, user=me_in, response=Resp()))
    bot.app_action = real_action
    assert vols == [bot.volume_of(guild) + 20, bot.volume_of(guild) - 20], vols
    n = len(bot.queues[7])
    await bot.press("repeat", SimpleNamespace(guild=guild, user=me_in, response=Resp()))
    assert len(bot.queues[7]) == n + 1 and bot.queues[7][0] == bot.now_playing[7][0]["url"]
    bot.queues[7].popleft()  # undo, so the rest of the test continues as before

    me_in = SimpleNamespace(voice=SimpleNamespace(channel=VC.channel))
    outsider = SimpleNamespace(voice=None)
    r = Resp()
    await bot.press("toggle", SimpleNamespace(guild=guild, user=outsider, response=r))
    assert r.sent and r.sent[0][1] and not vc.paused, "outsider must be refused privately"
    await bot.press("toggle", SimpleNamespace(guild=guild, user=me_in, response=Resp()))
    assert vc.paused and msg.embed.author.name == "⏸  Paused" and msg.embed.color.value == bot.PAUSED
    await asyncio.sleep(0.2)  # a frame being read at the moment of pausing may still land
    frozen = bot.card(guild, *bot.now_playing[7][:2]).description
    await asyncio.sleep(1.5)
    assert bot.card(guild, *bot.now_playing[7][:2]).description == frozen, ("bar must stop while paused", frozen, bot.card(guild, *bot.now_playing[7][:2]).description)
    await bot.press("toggle", SimpleNamespace(guild=guild, user=me_in, response=Resp()))
    assert not vc.paused

    vc.source.original.inject = bytes(3840 * 3000)  # the bot is mid-sentence (60 s, longer than any load)
    pending = bot.prefetched.get(7)
    still_loading = pending and not pending[1].done()
    t = time.monotonic()
    await bot.press("skip", SimpleNamespace(guild=guild, user=me_in, response=Resp()))
    if still_loading:
        assert vc.source is not None, "the current song must keep playing while the next one loads"
    while len(chan.msgs) < 2:
        await asyncio.sleep(0.05)
    print(f"skip -> next song after {time.monotonic() - t:.2f}s (next was {'still loading' if still_loading else 'preloaded'}); "
          f"silence between songs: {vc.gap * 1000:.0f} ms:", chan.msgs[-1].embed.title[:40])
    assert vc.gap < 1.0, f"{vc.gap:.1f}s of silence between songs"
    new = vc.source.original
    assert new.inject and new.fade_len == 75, "the new song must finish the sentence, then fade in"
    new.inject = b""
    print("sentence carried over the song switch, then fade-in OK")

    # fade-in ramps the music up
    class Loud(discord.AudioSource):
        def read(self): return (b"\x10\x27" * 1920)  # constant 10000
    f = bot.Interruptible(Loud())
    f.fade_left = f.fade_len = 4
    levels = [abs(int.from_bytes(f.read()[:2], "little", signed=True)) for _ in range(5)]
    assert levels == [0, 2500, 5000, 7500, 10000], levels
    assert msg.embed.author.name == "✓  Played" and msg.view is None, "old card should shrink"
    await bot.press("stop", SimpleNamespace(guild=guild, user=me_in, response=Resp()))
    await asyncio.sleep(0.5)
    assert chan.msgs[1].embed.author.name == "✓  Played" and not bot.queues[7]

    # queue ran out -> control panel with quick buttons (replacing any older panel)
    panel = chan.msgs[-1]
    labels = [c.label or str(c.emoji) for c in panel.view.children]
    print("panel:", panel.embed.title, "|", labels)
    assert panel.embed.title.startswith("🎛️") and labels[0] == "Add song" and "More ▾" in labels
    tts_label = next(l for l in labels if l.startswith("Voice replies"))
    for _ in range(2):  # toggle off and back on (config.json ends up as it was)
        before = bot.CONFIG["tts_enabled"]
        await bot.press("tts", SimpleNamespace(guild=guild, user=me_in, response=Resp(),
                                               followup=SimpleNamespace(send=lambda *a, **k: asyncio.sleep(0))))
        assert bot.CONFIG["tts_enabled"] is (not before)
    assert tts_label == f"Voice replies: {'on' if bot.CONFIG['tts_enabled'] else 'off'}"
    bot.thinking(guild, True)  # e.g. the AI working while nothing plays
    assert getattr(vc.source, "thinking", False), "thinking sound while busy in silence"
    bot.thinking(guild, False)
    assert vc.source is None, "thinking sound stops when the work is done"
    assert ("Talk" in labels and "Listen" in labels) == (bot.push_to_talk is not None)
    await bot.post_panel(guild, chan)
    assert getattr(panel, "deleted", False) and chan.msgs[-1] is not panel, "only one panel at a time"
    r = Resp()
    await bot.press("more", SimpleNamespace(guild=guild, user=SimpleNamespace(voice=None), response=r))
    more = [c.label or str(c.emoji) for c in r.sent[0][2].children]
    assert r.sent[0][1] and {"⏯️", "⏭️", "⏹️", "🔉", "🔊", "Leave", "Help", "Add song"} <= set(more), more
    r = Resp()
    await bot.press("help", SimpleNamespace(guild=guild, user=SimpleNamespace(voice=None), response=r))
    assert r.sent[0][1] and "play <song or link>" in r.sent[0][0].description
    r = Resp()
    await bot.press("add", SimpleNamespace(guild=guild, user=me_in, response=r))
    assert isinstance(r.modal, discord.ui.Modal), "➕ Add song must open the text box"
    vc.source = SimpleNamespace(read=lambda: bytes(3840), cleanup=lambda: None)  # pretend a song is playing
    await bot.add_from_box(SimpleNamespace(guild=guild, channel=chan, response=Resp(),
                                           user=SimpleNamespace(display_name="BoxUser")), "  karol g provenza ")
    assert list(bot.queues[7]) == ["karol g provenza"] and bot.requesters["karol g provenza"] == "BoxUser"
    vc.source = None
    bot.queues[7].clear()
    if pending := bot.prefetched.pop(7, None):  # the box started preloading it; later checks need a cold load
        bot.discard(pending[1])
    print("panel, More, Help, Add song box OK")
    assert not getattr(vc, "left", False), "Stop must keep the bot in the voice channel"

    # Stop while the next song is still loading: it must not start when it arrives
    bot.queues[7].append("karol g provenza")
    loader = asyncio.create_task(bot.play_next(guild, chan))
    await asyncio.sleep(1)  # now inside YouTube's wait
    assert 7 in bot.loading
    bot.stop_music(guild)
    await loader
    assert vc.source is None and not bot.queues[7], "a stopped load must not start playing"
    await bot.app_action(guild, {"action": "leave"})
    assert vc.left, "Leave disconnects"

    # a video on the Stream view gets a Discord card; ⏹ Close video takes it down and resumes the music
    resumed = []
    vc2 = SimpleNamespace(is_paused=lambda: True, resume=lambda: resumed.append(1), channel=VC.channel)
    g2 = SimpleNamespace(id=8, voice_client=vc2)
    bot.screen[8] = {"kind": "video", "id": "saYGiwAv9FU", "title": "FULL EPISODE: Lucha Libre AAA", "by": "Jessy",
                     "channel": "WWE", "duration": 3798, "paused_music": True}
    await bot.post_video_card(g2, chan)
    vcard = chan.msgs[-1]
    labels = [c.label for c in vcard.view.children]
    print("video card:", vcard.embed.author.name, "|", vcard.embed.description.replace("\n", " / "), "|", labels)
    assert vcard.embed.author.name.startswith("📺") and "WWE" in vcard.embed.description and "1:03:18" in vcard.embed.description
    assert labels == ["Close video", "Watch on YouTube"] and vcard.view.children[1].url.endswith("saYGiwAv9FU")
    await bot.press("close_video", SimpleNamespace(guild=g2, user=SimpleNamespace(voice=SimpleNamespace(channel=VC.channel),
                                                                                 display_name="Jessy"), response=Resp()))
    await asyncio.sleep(0.1)
    assert 8 not in bot.screen and resumed, "closed, and the music it paused resumed"
    assert vcard.embed.author.name == "✓  Shown on screen" and vcard.view is None, "the card shrinks when it's done"
    print("video card + Close video OK")

    # .play with a YouTube link: a non-music video goes on the Stream view, a song goes to the voice channel
    bot.stage_seen[0] = time.monotonic() + 3600  # pretend the Stream view window is open for the next checks
    connects = []
    real_connect, bot.connect = bot.connect, lambda ctx: connects.append(1) or asyncio.sleep(0)  # -> None: stop there
    g3 = SimpleNamespace(id=9, voice_client=None)
    ctx = SimpleNamespace(guild=g3, channel=chan, send=chan.send, author=SimpleNamespace(display_name="Jessy"))
    try:
        await bot.queue_up(ctx, "https://www.youtube.com/watch?v=saYGiwAv9FU", now=True)  # AAA episode: Sports
        assert bot.screen[9]["id"] == "saYGiwAv9FU" and not connects, "a sports video goes on the screen"
        assert bot.active([g3, SimpleNamespace(id=99, voice_client=None)]) == [g3], \
            "in no voice channel, but showing a video: the Stream view must still get it"
        await bot.queue_up(ctx, "https://youtu.be/dQw4w9WgXcQ", now=True)  # a music video: a song
        assert connects and bot.screen[9]["id"] == "saYGiwAv9FU", "a music link plays as a song"
    finally:
        bot.connect = real_connect
        bot.clear_screen(g3)
    print(".play routing (video -> Stream view, song -> voice) OK")

    # seeking: times parse, a real song jumps forward and back without asking YouTube again
    assert [bot.parse_time(t) for t in ("1:23", "1:02:03", "90", "1m30s", "2 min", "nope")] == [83, 3723, 90, 90, 120, None]
    info, src = await bot.load("karol g provenza")
    for _ in range(50):
        src.read()
    t0 = time.monotonic()
    await asyncio.to_thread(src.seek, 120)
    jump = time.monotonic() - t0
    frame = src.read()
    assert len(frame) == 3840 and any(frame) and abs(bot.played_seconds(src) - 120) < 0.1, "forward to 2:00"
    await asyncio.to_thread(src.seek, 5)
    assert len(src.read()) == 3840 and abs(bot.played_seconds(src) - 5) < 0.1, "back to 0:05"
    src.cleanup()
    print(f"seek forward/back OK (jump took {jump:.1f}s)")

    # with a video on screen: seek / volume go to the video, info cards go beside it instead of replacing it
    g4 = SimpleNamespace(id=10, voice_client=None)
    bot.screen[10] = {"kind": "video", "id": "saYGiwAv9FU", "title": "AAA", "pauses": True}
    assert (await bot.seek_to(g4, by=30)).startswith("⏩") and bot.screen[10]["cmd"] == {"n": 1, "by": 30}
    assert await bot.app_action(g4, {"action": "volume", "value": 40}) is None
    assert bot.screen[10]["cmd"] == {"n": 2, "volume": 40} and bot.volume_of(g4) == 40
    # the app's player for a video on screen: the Stream view reports where it is; pause / resume go back to it
    assert await bot.app_action(g4, {"action": "video_progress", "id": "saYGiwAv9FU", "t": 12.5, "d": 300}) is None
    assert bot.screen[10]["progress"] == {"t": 12.5, "d": 300.0, "paused": False}
    assert await bot.app_action(g4, {"action": "video_pause"}) is None
    assert bot.screen[10]["cmd"] == {"n": 3, "play": False} and bot.screen[10]["progress"]["paused"]
    await bot.app_action(g4, {"action": "video_progress", "id": "someOtherId", "t": 1, "d": 2})
    assert bot.screen[10]["progress"]["t"] == 12.5, "a report about a video that's no longer up is ignored"
    assert await bot.app_action(g4, {"action": "video_resume"}) is None and bot.screen[10]["cmd"]["play"] is True
    bot.show_card(g4, chan, {"kind": "card", "title": "Who is Pagano", "text": "A luchador."})
    assert bot.screen[10]["kind"] == "video" and bot.screen[10]["side"]["title"] == "Who is Pagano", "beside the video"
    bot.clear_screen(g4)
    bot.show_card(g4, chan, {"kind": "card", "title": "Alone"})
    assert bot.screen[10]["kind"] == "card", "no video: the card takes the screen"
    bot.screen.pop(10)
    print("video seek/volume + side cards OK")

    # Stream view closed: nothing goes on screen; cards and pictures become Discord widgets, seek goes to the song
    bot.stage_seen[0] = 0.0
    sent = len(chan.msgs)
    bot.show_card(g4, chan, {"kind": "card", "title": "Who is Pagano", "text": "A luchador.", "by": "Jessy"})
    await asyncio.sleep(0.05)
    assert 10 not in bot.screen and chan.msgs[-1].embed.title == "Who is Pagano", "card posted in Discord"
    where = await bot.show_on_screen(g4, chan, {"image": "https://example.com/p.jpg", "title": "Pagano"}, "Jessy",
                                     kind="image", pause=False)
    assert "Discord" in where and chan.msgs[-1].embed.image.url == "https://example.com/p.jpg" and 10 not in bot.screen
    where = await bot.show_on_screen(g4, chan, {"id": "saYGiwAv9FU", "title": "AAA"}, "Jessy")  # not in voice: a link
    assert "Discord" in where and chan.msgs[-1].embed.url.endswith("saYGiwAv9FU") and len(chan.msgs) == sent + 3
    bot.screen[10] = {"kind": "video", "id": "saYGiwAv9FU", "title": "AAA", "pauses": True}  # left over from before
    assert not bot.screen_cmd(g4, by=30) and bot.volume_of(g4) != 40, "seek / volume don't go to an unseen video"
    bot.screen.pop(10)
    print("Stream view closed: Discord widgets instead of the screen OK")
    # everyone left the voice channel: the bot leaves after a short grace, not if someone is (or comes) back
    left, real_wait = [], bot.EMPTY_LEAVE
    bot.EMPTY_LEAVE = 0.1
    other_bot = SimpleNamespace(bot=True)
    vchan = SimpleNamespace(name="General", voice_states={})
    g5 = SimpleNamespace(id=11, name="Test", get_member=lambda uid: other_bot if uid == 77 else None,
                         voice_client=SimpleNamespace(channel=vchan, stop=lambda: None,
                                                      disconnect=lambda: asyncio.sleep(0, left.append(1))))
    someone = SimpleNamespace(guild=g5)
    vchan.voice_states = {77: None}  # just another bot: nobody to play for
    await bot.leave_when_alone(someone)
    await asyncio.sleep(0.25)
    assert left == [1], "alone (bots don't count): leaves"
    vchan.voice_states = {5: None}  # a person the bot doesn't know yet (no members intent) counts
    await bot.leave_when_alone(someone)
    await asyncio.sleep(0.25)
    assert left == [1], "someone is there: stays"
    vchan.voice_states = {}
    await bot.leave_when_alone(someone)  # they drop out...
    vchan.voice_states = {5: None}
    await bot.leave_when_alone(someone)  # ...and come right back within the grace time
    await asyncio.sleep(0.25)
    assert left == [1] and 11 not in bot.leaving, "back in time: stays"
    bot.EMPTY_LEAVE = real_wait
    print("leaves an empty voice channel (after a grace time) OK")
    print(discord.__title__, "card + buttons OK")


asyncio.run(main())
