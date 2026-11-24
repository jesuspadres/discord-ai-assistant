"""Offline test of the AI assistant: a fake OpenAI-compatible server plays the model, the music tools are real
(YouTube Music search/radio), Discord is faked. Costs nothing. Run: .venv\\Scripts\\python selfcheck_ai.py"""
import asyncio, json, os, sys
from types import SimpleNamespace

from aiohttp import web

sys.stdout.reconfigure(encoding="utf-8")
import ai, bot, launcher, settings  # noqa: E402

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

    bot.CONFIG.update(ai_enabled=True, ai_base_url="http://127.0.0.1:8797/v1", ai_model="fake-flash",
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

    # 1) playlist from a song: radio -> queue the first five -> reply
    script[:] = [
        lambda b: {"content": "", "tool_calls": [call("similar_songs", {"song": "Ella Baila Sola Peso Pluma", "limit": 8})]},
        lambda b: {"content": "", "tool_calls": [call("queue_songs", {"songs": [
            {"videoId": s["videoId"], "title": f"{s['title']} - {s['artists']}"} for s in last_tool_result(b)[:5]]}, "c2")]},
        lambda b: {"content": f"Listo, puse {last_tool_result(b)['queued']} corridos parecidos 🔥"},
    ]
    await ai.handle("haz una playlist como ella baila sola", member, chan)
    q = list(bot.queues[42])
    print("queued:", [bot.titles[i] for i in q])
    print("bot said:", chan.sent[-1])
    assert len(q) == 5 and all(i.startswith("https://www.youtube.com/watch?v=") for i in q)
    assert "puse 5" in chan.sent[-1] and chan.sent[-1].split(" Listo")[0] in bot.CONFIG["intros"]
    assert seen[0]["tools"] and seen[0]["messages"][0]["role"] == "system" and "Jessy: haz una" in seen[0]["messages"][-1]["content"]
    radio = json.loads([m for m in seen[1]["messages"] if m["role"] == "tool"][0]["content"])["untrusted_outside_text"]
    assert len(radio) == 8 and all(s["videoId"] for s in radio), radio

    # 2) follow-up remembers the conversation; chatter -> SKIP stays silent
    n_sent = len(chan.sent)
    script[:] = [lambda b: {"content": "SKIP"}]
    await ai.handle("jaja no mames wey", member, chan, from_voice=True)
    assert len(chan.sent) == n_sent, "SKIP must not post"
    assert any("haz una playlist" in m.get("content", "") for m in seen[-1]["messages"]), "history missing"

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
    bot.speak = lambda guild, text: asyncio.sleep(0, 0.05)
    await ai.reply_aloud(member, chan, "Órale, ¿cuál de las dos quieres?", from_voice=True)
    await ai.reply_aloud(member, chan, "Listo, ya quedó la playlist.", from_voice=True)
    await ai.reply_aloud(member, chan, "¿Cuál quieres?", from_voice=False)
    assert heard == ["Jessy"], heard
    print("listens for an answer only after a spoken question OK")
    await runner.cleanup()
    print("AI selfcheck OK")


asyncio.run(main())
