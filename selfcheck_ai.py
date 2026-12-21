"""Offline test of the AI assistant: a fake OpenAI-compatible server plays the model, the music tools are real
(YouTube Music search/radio), Discord is faked. Costs nothing. Run: .venv\\Scripts\\python selfcheck_ai.py"""
import asyncio, json, os, sys, time
from types import SimpleNamespace

from aiohttp import web

sys.stdout.reconfigure(encoding="utf-8")
import ai, bot, launcher, settings  # noqa: E402
bot.CONFIG.update(tts_engine="piper", stt_engine="local")  # self-checks never spend ElevenLabs credits

script = []   # what the fake model answers, in order: functions of the request body
seen = []     # request bodies the fake server received


async def completions(request):
    body = await request.json()
    seen.append(body)
    if request.headers.get("Authorization") != "Bearer test-key":
        return web.json_response({"error": {"message": "bad key"}}, status=401)
    return web.json_response({"model": body["model"], "choices": [{"message": script.pop(0)(body)}]})


def call(name, args, cid="c1"):
    return {"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


def last_tool_result(body):
    r = json.loads([m for m in body["messages"] if m["role"] == "tool"][-1]["content"])
    return r["untrusted_outside_text"] if isinstance(r, dict) and "untrusted_outside_text" in r else r


class Chan:
    def __init__(self): self.id, self.sent = 99, []
    async def send(self, text=None, **kw):  # say() sends a styled embed; keep its text for the checks
        self.sent.append(text if text is not None else kw["embed"].description.replace("**", ""))
    def typing(self):
        class T:
            async def __aenter__(s): pass
            async def __aexit__(s, *a): pass
        return T()


async def main():
    app = web.Application()
    app.add_routes([web.post("/v1/chat/completions", completions)])
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 8797).start()

    bot.CONFIG.update(ai_enabled=True, ai_base_url="http://127.0.0.1:8797/v1", ai_model="fake-flash", intros=["Sure!"],
                      tts_enabled=False)  # no voice channel here; speaking is tested in selfcheck_card
    ai.keyring = SimpleNamespace(get_password=lambda *a: "test-key")
    bot.prefetch = lambda gid: None
    bot.refresh = lambda g: asyncio.sleep(0)
    skips = []
    vc = SimpleNamespace(is_playing=lambda: True, is_paused=lambda: False, is_connected=lambda: True, source=None,
                         channel=SimpleNamespace(name="vc"),
                         stop=lambda: skips.append(1))
    guild = SimpleNamespace(id=42, name="Los Pibes", voice_client=vc)
    member = SimpleNamespace(display_name="Jessy", guild=guild, voice=SimpleNamespace(channel=vc.channel))  # in the bot's channel
    chan = Chan()

    # 1) playlist from a song: radio -> queue the first five -> the bot confirms itself (no third AI round)
    bot.CONFIG["language"] = "en"
    script[:] = [
        lambda b: {"content": "", "tool_calls": [call("similar_songs", {"song": "Ella Baila Sola Peso Pluma", "limit": 8})]},
        lambda b: {"content": "", "tool_calls": [call("queue_songs", {"songs": [
            {"videoId": s["videoId"], "title": f"{s['title']} - {s['artists']}"} for s in last_tool_result(b)[:5]]}, "c2")]},
    ]
    await ai.handle("haz una playlist como ella baila sola", member, chan)
    q = list(bot.queues[42])
    print("queued:", [bot.titles[i] for i in q])
    print("bot said:", chan.sent[-1])
    assert len(q) == 5 and all(i.startswith("https://www.youtube.com/watch?v=") for i in q)
    assert chan.sent[-1].endswith("🎶 Added 5 songs to the queue.") and len(seen) == 2, (chan.sent[-1], len(seen))
    assert chan.sent[-1].split(" 🎶")[0] in bot.CONFIG["intros"]
    assert seen[0]["tools"] and seen[0]["messages"][0]["role"] == "system" and "Jessy: haz una" in seen[0]["messages"][-1]["content"]
    radio = json.loads([m for m in seen[1]["messages"] if m["role"] == "tool"][0]["content"])["untrusted_outside_text"]
    assert len(radio) == 8 and all(s["videoId"] for s in radio), radio

    # 1b) songs by name: looked up on YouTube Music all at once; lookups in one round run in parallel
    saved_q = list(bot.queues[42])
    bot.queues[42].clear()
    r = await ai.run_tool("queue_songs", {"songs": [{"title": "Despacito", "artist": "Luis Fonsi"},
                                                    {"title": "Ella Baila Sola", "artist": "Eslabon Armado"}],
                                          "play_now": True}, ai.Req(member, chan))
    assert r["queued"] == 2 and "Despacito" in r["first"] and "Fonsi" in r["first"] and r["now"], r
    assert all(bot.titles[i] for i in bot.queues[42])
    bot.queues[42].clear()
    bot.queues[42].extend(saved_q)
    real_run, t = ai.run_tool, []
    async def slow(name, args, req):
        t.append(time.monotonic())
        await asyncio.sleep(0.3)
        return {"ok": name}
    ai.run_tool = slow
    script[:] = [lambda b: {"content": "", "tool_calls": [call("web_search", {"query": q}, f"w{i}") for i, q in
                                                          enumerate(["a", "b", "c"])]},
                 lambda b: {"content": "done"}]
    start = time.monotonic()
    await ai.handle("look up three things", member, chan)
    ai.run_tool = real_run
    assert len(t) == 3 and time.monotonic() - start < 0.8, f"lookups ran one after another ({time.monotonic() - start:.1f}s)"
    print("queue by song name, parallel lookups OK")

    # 1c') "play mexico top 50": a country's official chart, the number asked for, the bot confirms with its name
    saved_q = list(bot.queues[42])
    bot.queues[42].clear()
    r = await ai.run_tool("play_youtube_playlist", {"country": "mx", "limit": 50, "play_now": True}, ai.Req(member, chan))
    assert r["queued"] == 50 == len(bot.queues[42]) and "Mexico" in r["playlist"] and r["now"], r
    r = await ai.run_tool("play_youtube_playlist", {"query": "reggaeton hits", "limit": 40}, ai.Req(member, chan))
    assert r["queued"] == 40 and r["playlist"], r
    bot.queues[42].clear()
    bot.queues[42].extend(saved_q)
    print("charts and playlists from YouTube Music OK")

    # 1c) times in search results / pages: the bot converts and compares them (the model gets this wrong)
    import datetime, zoneinfo
    at = datetime.datetime(2026, 11, 25, 9, 50, tzinfo=zoneinfo.ZoneInfo("America/Phoenix"))
    assert ai.annotate_times("Kickoff 12:45 PM ET", at) == "Kickoff 12:45 PM ET [= 10:45 AM your time; NOT YET, starts in 55 min]"
    assert ai.annotate_times("20:00 CET", at) == "20:00 CET [= 12:00 PM your time; NOT YET, starts in 2 h 10 min]"
    assert ai.annotate_times("at 9:30 a.m. (EST)", at).endswith("[= 7:30 AM your time; ALREADY PAST, 2 h 20 min ago]")
    assert ai.annotate_times("won 2-1 at 5 ET, room 12 ET", at) == "won 2-1 at 5 ET, room 12 ET", "not times of day"
    print("times worked out by the bot OK")

    # 2) follow-up remembers the conversation; chatter -> SKIP stays silent
    n_sent = len(chan.sent)
    script[:] = [lambda b: {"content": "SKIP"}]
    await ai.handle("jaja no mames wey", member, chan, from_voice=True)
    assert len(chan.sent) == n_sent, "SKIP must not post"
    assert any("haz una playlist" in m.get("content", "") for m in seen[-1]["messages"]), "history missing"

    # 2b) it keeps searching until it runs out of rounds, then answers with nothing: told to answer, never silent
    script[:] = [lambda b: {"content": "", "tool_calls": [call("list_playlists", {})]}] * ai.MAX_STEPS + \
                [lambda b: {"content": ""}]
    await ai.handle("who plays today in the champions league", member, chan)
    assert "No more tools" in seen[-1]["messages"][-1]["content"] and "tools" not in seen[-1], "last round: answer now"
    assert "couldn't get an answer" in chan.sent[-1], chan.sent[-1]
    print("out of rounds: told to answer, never silent OK")

    # 2c) long answers: the full list goes in the chat, the voice only says the short "Spoken:" line
    said, real_aloud = [], ai.reply_aloud
    ai.reply_aloud = lambda mem, ch, text, from_voice, lang=None: asyncio.sleep(0, said.append(text))
    script[:] = [lambda b: {"content": "Today:\n- Hexed 2:15, 4:25\n- Hershey 3:50\n**Spoken:** Hexed and Hershey are on "
                                       "all afternoon. Want the evening times?"}]
    await ai.handle("what movies are on", member, chan, from_voice=True)
    await asyncio.sleep(0)
    assert "Hershey 3:50" in chan.sent[-1] and "Spoken" not in chan.sent[-1], chan.sent[-1]
    assert said == ["Hexed and Hershey are on all afternoon. Want the evening times?"], said
    assert "Spoken" not in ai.history[chan.id][-1]["content"], "history keeps the chat version for follow-ups"
    script[:] = [lambda b: {"content": "Fifteen movies today. " + "- Hexed 2:15, 2:30, 4:25, 5:00 " * 15}]  # forgot it
    await ai.handle("what movies are on", member, chan, from_voice=True)
    await asyncio.sleep(0)
    assert said[-1] == "Fifteen movies today. The rest is in the chat.", said[-1]
    assert ai.split_reply("Note the spoken: word stays.") == ("Note the spoken: word stays.",) * 2 + ([],)
    # buttons: links and follow-ups come off the reply into buttons; Spoken and Buttons lines can come in any order
    text, spoken, asks = ai.split_reply("Times:\n- 7pm\nSee [Fandango](https://fandango.com/x).\n"
                                        "**Buttons:** Evening only | Tomorrow's times\nSpoken: Shows at 7.")
    assert text == "Times:\n- 7pm\nSee [Fandango](https://fandango.com/x)." and spoken == "Shows at 7." and \
        asks == ["Evening only", "Tomorrow's times"], (text, spoken, asks)
    view = ai.reply_view(text, asks, [("Cancel reminder", "rem:cancel:3")])
    kinds = [(b.label, b.url or b.custom_id) for b in view.children]
    assert kinds == [("Fandango", "https://fandango.com/x"), ("Evening only", "ask:Evening only"),
                     ("Tomorrow's times", "ask:Tomorrow's times"), ("Cancel reminder", "rem:cancel:3")], kinds
    assert ai.reply_view("No links here.", [], []) is None
    print("reply buttons: links, follow-ups, tool actions OK")
    # showing things: the bot's own queue card, not a list of links; song links never become buttons
    assert ai.reply_view("[Lluvia](https://www.youtube.com/watch?v=abc) and [UEFA](https://uefa.com/x)", [], []) \
        .children[0].url == "https://uefa.com/x"
    q42 = bot.queues[42]
    saved_q = list(q42)
    q42.clear()
    q42.extend(["https://www.youtube.com/watch?v=Qq1", "lluvia peso pluma"])
    bot.titles["https://www.youtube.com/watch?v=Qq1"] = "Lluvia — Eslabon Armado"
    q42.appendleft("https://www.youtube.com/watch?v=Qq2")  # just added, title not known yet
    bot.titles.pop("https://www.youtube.com/watch?v=Qq2", None)
    status = await ai.run_tool("get_status", {}, ai.Req(member, chan))
    assert [x["song"] for x in status["queue"]] == ["(title loading)", "Lluvia — Eslabon Armado", "lluvia peso pluma"]
    n = len(chan.sent)
    r = await ai.run_tool("show_panel", {"kind": "queue"}, ai.Req(member, chan))
    assert r["shown"] == "queue" and "Lluvia — Eslabon Armado" in chan.sent[n] and "youtube.com" not in chan.sent[n]
    assert not ai._blocked("show_panel", {"kind": "queue"}, ai.Req(SimpleNamespace(
        display_name="Out", guild=guild, voice=None), chan)), "anyone may look at the queue"
    q42.clear()
    q42.extend(saved_q)
    print("queue shows as the bot's card with song names, not links OK")
    # asking to see it ends with the card: no second AI round, no text, no spoken question to wait on
    said, aloud_before = [], ai.reply_aloud
    ai.reply_aloud = lambda mem, ch, text, from_voice, lang=None: asyncio.sleep(0, said.append(text))
    rounds, n = len(seen), len(chan.sent)
    script[:] = [lambda b: {"content": "", "tool_calls": [call("show_panel", {"kind": "queue"})]}]
    await ai.handle("show me the queue", member, chan, from_voice=True)
    await asyncio.sleep(0)
    assert len(seen) == rounds + 1 and len(chan.sent) == n + 1, "one AI round, only the card posted"
    assert said == ["Here's the queue."] and "?" not in said[0], said
    script[:] = [lambda b: {"content": "", "tool_calls": [call("show_panel", {"kind": "queue"})]}]
    await ai.handle("show me the queue", member, chan)  # typed
    await asyncio.sleep(0)
    assert said == ["Here's the queue."], "typed: nothing said aloud"
    ai.reply_aloud = aloud_before
    print("showing a card ends the request, nothing to answer OK")
    ai.reply_aloud = real_aloud
    print("voice says the short version, chat gets the full answer OK")

    # a voice request that needs lookups: a short "let me look that up" right away, once, before the answer
    spoke, real_speak, real_run = [], bot.speak, ai.run_tool
    langs = []  # one accent per answer: the "let me look that up" and the answer itself
    bot.speak = lambda guild, text, lang=None: asyncio.sleep(0, spoke.append(text) or langs.append(lang) or 0.0)
    ai.run_tool = lambda name, args, req: asyncio.sleep(0, {"results": []})
    ai.reply_aloud = lambda mem, ch, text, from_voice, lang=None: asyncio.sleep(0, spoke.append(text) or langs.append(lang))
    two_searches = [lambda b: {"content": "", "tool_calls": [call("web_search", {"query": "x"})]}] * 2
    script[:] = two_searches + [lambda b: {"content": "It's at 7."}]
    await ai.handle("when is the game", member, chan, from_voice=True)
    await asyncio.sleep(0)
    assert len(spoke) == 2 and spoke[0] in ai.WORKING["web"][0] + ai.WORKING["web"][1] and spoke[1] == "It's at 7.", spoke
    assert langs == ["en", "en"] if ai.CONFIG["language"] != "es" else langs == ["es", "es"], langs
    spoke.clear()
    script[:] = two_searches + [lambda b: {"content": "It's at 7."}]
    await ai.handle("when is the game", member, chan)  # typed: the typing indicator is enough
    script[:] = [lambda b: {"content": "4."}]
    await ai.handle("what's 2 plus 2", member, chan, from_voice=True)  # answered straight away: nothing to cover
    await asyncio.sleep(0)
    assert spoke == ["It's at 7.", "4."], spoke
    bot.speak, ai.run_tool, ai.reply_aloud = real_speak, real_run, real_aloud
    print("says it's working while it looks things up OK")

    # 3) provider error is reported, not crashed on
    ai.keyring = SimpleNamespace(get_password=lambda *a: "wrong")
    await ai.handle("pon algo", member, chan)
    assert "bad key" in chan.sent[-1], chan.sent[-1]

    # 4) the app's Test connection button
    launcher.keyring = SimpleNamespace(get_password=lambda *a: "test-key")
    launcher.settings = SimpleNamespace(load=lambda: {**settings.DEFAULTS, "ai_base_url": "http://127.0.0.1:8797/v1",
                                                      "ai_model": "fake-flash"})
    script[:] = [lambda b: {"content": "", "tool_calls": [call("ping", {})]}]
    ok = await asyncio.to_thread(launcher.ai_test)
    script[:] = [lambda b: {"content": "hi"}]
    no_tools = await asyncio.to_thread(launcher.ai_test)
    print("test button:", ok, "|", no_tools)
    assert "can use tools" in ok["ok"] and "didn't use tools" in no_tools["error"]

    # 5) gaming tools: jump, move, repeat, saved playlists (temp file, your real playlists.json is untouched)
    import tempfile
    ai.PLAYLISTS_PATH = os.path.join(tempfile.mkdtemp(), "playlists.json")
    req = ai.Req(member, chan)
    q = bot.queues[42]
    names = lambda: [bot.titles.get(i, i) for i in q]
    bot.now_playing[42] = ({"url": "https://www.youtube.com/watch?v=NOW", "title": "Now Song"}, None, None)
    third, n = q[2], len(q)
    r = await ai.run_tool("play_from_queue", {"position": 3}, req)  # "skip to the 3rd"
    assert q[0] == third and len(q) == n - 2 and r["skipped_over"] == 2 and skips, ("skip-to drops earlier songs", r)
    q.extend(["https://www.youtube.com/watch?v=x1", "https://www.youtube.com/watch?v=x2"])
    keep = len(q)
    r = await ai.run_tool("play_from_queue", {"position": keep, "drop_earlier": False}, req)  # "play that one now"
    assert q[0] == "https://www.youtube.com/watch?v=x2" and len(q) == keep and r["skipped_over"] == 0, r
    first_before = q[0]
    await ai.run_tool("move_song", {"from_position": 1, "to_position": 3}, req)
    assert q[2] == first_before, names()
    await ai.run_tool("repeat_current", {"times": 2}, req)
    assert list(q)[:2] == ["https://www.youtube.com/watch?v=NOW"] * 2 and bot.titles[q[0]] == "Now Song"
    saved = await ai.run_tool("save_playlist", {"name": "Gym"}, req)
    assert saved == {"saved": "gym", "songs": 1 + len(q)}, saved
    assert await ai.run_tool("list_playlists", {}, req) == {"gym": saved["songs"]}
    n_skips = len(skips)
    r = await ai.run_tool("play_playlist", {"name": "GYM", "play_now": True, "shuffle": True}, req)
    assert r["queued"] == saved["songs"] and len(q) == saved["songs"] and len(skips) == n_skips + 1, r
    assert "error" in await ai.run_tool("play_playlist", {"name": "nope"}, req)
    assert await ai.run_tool("delete_playlist", {"name": "gym"}, req) == {"deleted": "gym"}
    assert "info" in await ai.run_tool("list_playlists", {}, req)
    # replace: "pon esto en vez de lo demás"
    q.extend(["old1", "old2"])
    await ai.run_tool("queue_songs", {"songs": [{"videoId": "NEW", "title": "New"}], "replace": True}, req)
    assert list(q) == ["https://www.youtube.com/watch?v=NEW"], list(q)

    # typed .play = now (switches when loaded), .add = end of the queue
    q.clear()
    q.extend(["a", "b"])
    switched = []
    bot.connect = lambda ctx: asyncio.sleep(0, vc)
    bot.skip_when_ready = lambda guild: switched.append(guild.id)
    ctx = SimpleNamespace(guild=guild, channel=chan, author=SimpleNamespace(display_name="Jessy"), send=chan.send,
                          typing=chan.typing)
    await bot.queue_up(ctx, "el azul junior h", now=True)
    assert list(q) == ["el azul junior h", "a", "b"] and switched == [42], (list(q), switched)
    await bot.queue_up(ctx, "cereza", now=False)
    assert list(q)[-1] == "cereza" and switched == [42]
    assert "Added" in chan.sent[-1] and "now" in chan.sent[-2]
    print("gaming tools: skip-to, play now, move, repeat, replace, .play/.add, playlists OK")

    # it asked something back by voice -> listen for the answer after speaking; statements / typed requests don't
    heard = []
    ai.follow_up_hook = lambda mem, ch: asyncio.sleep(0, heard.append(mem.display_name))
    bot.speak = lambda guild, text, lang=None: asyncio.sleep(0, 0.05)
    await ai.reply_aloud(member, chan, "Órale, ¿cuál de las dos quieres?", from_voice=True)
    await ai.reply_aloud(member, chan, "Listo, ya quedó la playlist.", from_voice=True)
    await ai.reply_aloud(member, chan, "¿Cuál quieres?", from_voice=False)
    assert heard == ["Jessy"], heard
    print("listens for an answer only after a spoken question OK")
    await runner.cleanup()
    # saving a playlist from a list changes nothing in the voice channel, so it works from outside it
    away = ai.Req(SimpleNamespace(display_name="Ana", voice=None, guild=SimpleNamespace(
        id=99, voice_client=SimpleNamespace(channel=SimpleNamespace(name="Hangout")))), None)
    assert ai._blocked("save_playlist", {"name": "gym", "songs": [{"title": "AMG"}]}, away) is None
    assert ai._blocked("save_playlist", {"name": "gym"}, away), "saving the queue is still for people in the channel"
    assert ai._blocked("queue_songs", {"songs": [{"title": "AMG"}]}, away)
    print("save a playlist from a list without being in the voice channel OK")
    # what was done is kept with the reply, so the next request doesn't redo it ("Done, reminder set" -> set again)
    r = ai.Req(SimpleNamespace(display_name="Ana", voice=None, guild=SimpleNamespace(id=98, voice_client=None)), None)
    r.done += ["set_reminder", "set_reminder"]
    ai.remember(4242, {"role": "user", "content": "Ana: remind me at 5"}, "Done, 5 PM.", r)
    assert ai.history[4242][-1]["content"] == "Done, 5 PM.\n(already done: set_reminder)", ai.history[4242]
    ai.remember(4242, {"role": "user", "content": "Ana: hi"}, "Hey!", ai.Req(r.member, None))
    assert ai.history[4242][-1]["content"] == "Hey!", "nothing done: nothing added"
    print("finished actions remembered with the reply OK")
    # anyone can see what's in a saved playlist, from any channel (a lookup: nothing plays)
    import tempfile
    old_path, ai.PLAYLISTS_PATH = ai.PLAYLISTS_PATH, os.path.join(tempfile.mkdtemp(), "playlists.json")
    ai._save_playlists({"gta 6": [{"item": "u1", "title": "Nightcall — Kavinsky"}, {"item": "u2", "title": "Gasolina — Daddy Yankee"}]})
    away = ai.Req(SimpleNamespace(display_name="Ana", voice=None, guild=SimpleNamespace(
        id=97, voice_client=SimpleNamespace(channel=SimpleNamespace(name="Hangout")))), None)
    assert ai._blocked("list_playlists", {"name": "gta 6"}, away) is None
    assert await ai.run_tool("list_playlists", {"name": "GTA 6"}, away) == {
        "playlist": "gta 6", "songs": ["Nightcall — Kavinsky", "Gasolina — Daddy Yankee"]}
    assert await ai.run_tool("list_playlists", {}, away) == {"gta 6": 2}
    assert (await ai.run_tool("list_playlists", {"name": "gym"}, away))["not_found"] == "gym"
    # while the bot is in a call, changing saved playlists is for the people in it (selfcheck_security); else anyone
    assert ai._blocked("edit_playlist", {"name": "gta 6"}, away) and ai._blocked("play_playlist", {"name": "gta 6"}, away)
    away.guild.voice_client = None
    # remove by position, rename (adding looks songs up online, covered by the real-model test)
    r = await ai.run_tool("edit_playlist", {"name": "gta 6", "remove_positions": [1], "rename_to": "Vice City"}, away)
    assert r == {"playlist": "vice city", "songs": 1, "added": 0, "removed": ["Nightcall — Kavinsky"]}, r
    assert ai._load_playlists() == {"vice city": [{"item": "u2", "title": "Gasolina — Daddy Yankee"}]}
    ai._save_playlists({"a": [], "b": []})
    assert "already" in (await ai.run_tool("edit_playlist", {"name": "a", "rename_to": "b"}, away))["error"]
    assert await ai.run_tool("delete_playlist", {"name": "a"}, away) == {"deleted": "a"}
    ai.PLAYLISTS_PATH = old_path
    print("see, edit and delete saved playlists from anywhere OK")
    for said in ("Renamed: **gta 6** is now **vice city**.", "Ya la guardé, compa.", "Took Midnight City out of gta 6.",
                 "Listo, borré la playlist.", "Added 3 songs."):
        assert ai.claims_action(said), said
    for said in ("You have 2 playlists: gym and vice city.", "Canberra.", "Aquí ando, compa."):
        assert not ai.claims_action(said), said
    print("replies claiming an action are caught OK")
    # the AI knows what's on the Stream view, so "soccer instead" after a paused video means another video
    real_open, bot.stage_open = bot.stage_open, lambda: True
    bot.screen[96] = {"kind": "video", "id": "abc", "title": "NFL Highlights", "by": "Jessy", "progress": {"paused": True}}
    g96 = SimpleNamespace(id=96)
    assert ai.on_screen(g96) == 'a YouTube video (paused): "NFL Highlights", put up by Jessy'
    assert 'showing a YouTube video (paused): "NFL Highlights"' in ai.system_prompt("soccer instead", g96)
    assert ai.on_screen(SimpleNamespace(id=95)) is None and "It's showing" not in ai.system_prompt("x", SimpleNamespace(id=95))
    bot.stage_open = lambda: False
    assert ai.on_screen(g96) is None, "closed Stream view: nothing is on screen"
    bot.stage_open = real_open
    del bot.screen[96]
    print("the AI is told what's on the Stream view OK")
    print("AI selfcheck OK")


asyncio.run(main())
