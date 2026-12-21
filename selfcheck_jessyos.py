"""Offline test of the JessyOS tools: a fake JessyOS hub speaks its WebSocket protocol (hello, pair, chat, key, text),
the keychain is faked. Nothing reaches a real TV. Run: .venv/bin/python selfcheck_jessyos.py"""
import asyncio, contextlib, json, sys
from types import SimpleNamespace

from aiohttp import web

sys.stdout.reconfigure(encoding="utf-8")
import ai, bot, jessyos  # noqa: E402

TOKEN, CODE = "t0k3n", "123456"
got = []  # what the fake hub received from paired clients
keys = {}
jessyos.keyring = SimpleNamespace(get_password=lambda s, n: keys.get(n), set_password=lambda s, n, v: keys.update({n: v}))
bot.CONFIG["jessyos_url"] = "ws://127.0.0.1:8798"


async def hub(request):
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    phone = request.query.get("token") == TOKEN
    await ws.send_json({"t": "hello", "role": "phone" if phone else "guest"})
    if phone:
        await ws.send_json({"t": "layout", "home": []})
        await ws.send_json({"t": "chat", "log": [{"role": "user", "text": "old"}, {"role": "assistant", "text": "old reply"}], "busy": False})
    async for m in ws:
        msg = json.loads(m.data)
        if not phone:
            if msg["t"] == "pair":
                await ws.send_json({"t": "paired", "token": TOKEN} if msg["code"] == CODE else {"t": "pairFail"})
            continue
        got.append(msg)
        if msg["t"] == "whatson" and request.app["screen"]:
            await ws.send_json({"t": "whatson", "text": request.app["screen"]})
        if msg["t"] == "chat":
            log = [{"role": "user", "text": "old"}, {"role": "user", "text": msg["text"]}]
            await ws.send_json({"t": "chat", "log": log, "busy": True})
            await ws.send_json({"t": "chat.delta", "text": "Playing"})
            log += [{"role": "event", "text": "Playing The Office S3E10"}, {"role": "assistant", "text": "Playing it."}]
            await ws.send_json({"t": "chat", "log": log, "busy": False})
    return ws


class Chan:
    def __init__(self): self.sent = []
    async def send(self, text=None, **kw): self.sent.append(kw["embed"].description)


async def main():
    run = lambda name, args: jessyos.run_tool(name, args, None)
    r = await run("jessyos", {"request": "x"})
    assert "jessyos pair" in r["error"], r  # not paired yet

    keys[jessyos.TOKEN] = TOKEN
    assert "can't reach JessyOS at ws://127.0.0.1:8798" in (await run("jessyos", {"request": "x"}))["error"]  # hub down

    app = web.Application()
    app["screen"] = "Jesflix player, full screen: The Office S3E9 (series); subtitles off"
    app.add_routes([web.get("/ws", hub)])
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 8798).start()
    del keys[jessyos.TOKEN]

    # pairing: the bot's owner types the TV's code; anyone else can't start it
    bot.client.owner_id, bot.client.owner_ids = 1, set()  # is_owner without asking Discord
    chan = Chan()
    author = SimpleNamespace(id=1, guild_permissions=SimpleNamespace(manage_guild=False))  # owner, not a server admin
    ctx = SimpleNamespace(author=author, channel=chan, send=chan.send)
    for typed, ok in (("654321", False), (f" {CODE} ", True)):
        msg = SimpleNamespace(author=author, channel=chan, content=typed)
        async def wait_for(event, check, timeout, msg=msg):
            assert check(msg)
            return msg
        bot.client.wait_for = wait_for
        await jessyos.jessyos_command(ctx, "pair")
        assert ("Connected" in chan.sent[-1]) == ok and (keys.get(jessyos.TOKEN) == TOKEN) == ok, chan.sent
    await jessyos.jessyos_command(SimpleNamespace(author=SimpleNamespace(id=2, guild_permissions=SimpleNamespace(manage_guild=True)),
                                                  channel=chan, send=chan.send), "pair")
    assert "Only the bot's owner" in chan.sent[-1]  # a server admin who doesn't own the bot

    # a request: what JessyOS did and said for this one, not the older conversation
    r = await run("jessyos", {"request": "play The Office S3E10"})
    assert r == {"done": ["Playing The Office S3E10"], "tv_says": "Playing it."}, r
    assert got[-1] == {"t": "chat", "text": "play The Office S3E10"}

    # remote: keys in order, unknown ones dropped, then the text
    got.clear()
    r = await run("jessyos_remote", {"keys": ["down", "down", "rm -rf", "ok"], "text": "stranger things", "enter": True})
    await asyncio.sleep(0.2)
    assert r == {"pressed": ["down", "down", "ok"], "typed": "stranger things"}, r
    assert got == [{"t": "key", "k": "down"}, {"t": "key", "k": "down"}, {"t": "key", "k": "ok"},
                   {"t": "text", "s": "stranger things", "enter": True}], got

    # what's on screen, for the AI's prompt: only when paired, and an old JessyOS that never answers is left alone
    assert await jessyos.on_screen() == app["screen"]
    assert "The Office S3E9" in ai.system_prompt("what episode is this", SimpleNamespace(id=42), await jessyos.on_screen())
    assert "living-room TV (JessyOS) is showing" not in ai.system_prompt("hi", SimpleNamespace(id=42), None)
    app["screen"] = ""
    assert await jessyos.on_screen() is None and jessyos._quiet_until > 0  # no answer: skipped for a minute
    jessyos._quiet_until = 0

    # forgotten pairing on the JessyOS side
    keys[jessyos.TOKEN] = "stale"
    assert "forgot this pairing" in (await run("jessyos", {"request": "x"}))["error"]

    # the AI's rules: the bot's owner only, and never right after reading outside text
    req = SimpleNamespace(guild=SimpleNamespace(voice_client=None), read_outside_text=False,
                          tv_owner=False, member=SimpleNamespace(id=2))
    assert "owner" in ai._blocked("jessyos", {}, req)
    req.tv_owner = await jessyos.allowed(SimpleNamespace(id=1))
    assert ai._blocked("jessyos_remote", {}, req) is None
    req.read_outside_text = True
    assert "not done" in ai._blocked("jessyos", {}, req)
    assert {"jessyos", "jessyos_remote"} <= {t["function"]["name"] for t in ai.TOOLS}

    # the TV's names as speech recognition spells them; ordinary words aren't
    for said in ("play avengers on jessyos", "play avengers on Jesse OS", "open jesflix", "Open Jess flicks", "open chess flix",
                 "put it on the TV", "pon la tele", "Jessie's OS, next episode", "open jesse flicks"):
        assert jessyos.mentions_tv(said), said
    for said in ("play despacito", "I'm on Discord", "jesus is risen", "open the stream", "pon algo tranquilo", "chess"):
        assert not jessyos.mentions_tv(said), said

    # the owner naming the TV: the AI is told on the message itself that it's for the TV
    sent_to_model = []
    async def fake_chat(msgs, tools=True):
        sent_to_model.append(msgs[-1]["content"])
        return {"content": "ok"}
    real_chat, ai.chat = ai.chat, fake_chat
    bot.CONFIG.update(ai_enabled=True, tts_enabled=False)
    class TextChan(Chan):
        id = 7
        def typing(self):
            return contextlib.nullcontext() if False else _Typing()
    class _Typing:
        async def __aenter__(self): pass
        async def __aexit__(self, *a): pass
    keys.pop(jessyos.TOKEN, None)  # not paired: no screen fetch
    g = SimpleNamespace(id=42, name="g", voice_client=None)
    for who, expect in ((1, True), (2, False)):
        await ai.handle("play avengers on Jesse OS", SimpleNamespace(id=who, display_name="J", guild=g, voice=None), TextChan())
        assert ("this is for the TV" in sent_to_model[-1]) == expect, sent_to_model[-1]
    ai.chat = real_chat

    await runner.cleanup()
    print("jessyos OK")


asyncio.run(main())
