"""Checks the safety rules: who may control the bot, what web text may trigger, which addresses the bot may fetch,
and that logs keep what people say out. Run: .venv\\Scripts\\python selfcheck_security.py"""
import asyncio, json, os, subprocess, sys, urllib.error
from types import SimpleNamespace

sys.stdout.reconfigure(encoding="utf-8")
import ai, bot, settings  # noqa: E402


async def main():
    # 1) only people in the bot's voice channel may change things (looking things up is fine for anyone)
    chan = SimpleNamespace(name="Music")
    guild = SimpleNamespace(id=1, voice_client=SimpleNamespace(channel=chan))
    inside = SimpleNamespace(display_name="In", guild=guild, voice=SimpleNamespace(channel=chan))
    outside = SimpleNamespace(display_name="Out", guild=guild, voice=None)
    r_in, r_out = ai.Req(inside, None), ai.Req(outside, None)
    assert ai._blocked("control", {"action": "stop"}, r_out) and not ai._blocked("control", {"action": "stop"}, r_in)
    assert not ai._blocked("web_search", {"query": "x"}, r_out), "lookups are open to everyone"
    assert not ai._blocked("read_webpage", {"url": "https://x.com"}, r_out), "reading a page shows nothing, so it's a lookup"
    assert ai._blocked("delete_playlist", {"name": "gym"}, r_out)
    assert ai._blocked("show_card", {"title": "x"}, r_out), "only the channel puts things on the shared screen"
    for name in ("stop", "test", "help"):
        ctx = SimpleNamespace(voice_client=guild.voice_client, author=outside, command=SimpleNamespace(name=name))
        try:
            ok = await bot.in_bots_channel(ctx)
        except bot.commands.CheckFailure:
            ok = False
        assert ok == (name == "help"), name
    print("only the voice channel controls the bot OK")

    # 2) after reading web / search text, destructive actions wait for the person to ask directly
    r_in.read_outside_text = True
    assert ai._blocked("delete_playlist", {"name": "gym"}, r_in) and ai._blocked("control", {"action": "leave"}, r_in)
    assert ai._blocked("remove_songs", {"positions": [1]}, r_in) and ai._blocked("control", {"action": "skip"}, r_in)
    assert ai._blocked("edit_playlist", {"name": "gym", "remove_positions": [1]}, r_in)
    assert not ai._blocked("edit_playlist", {"name": "gym", "add": [{"title": "AMG"}]}, r_in), "adding songs isn't destructive"
    assert not ai._blocked("queue_songs", {"songs": [], "play_now": True}, r_in), "search then play now still works"
    assert {"show_video", "open_link", "identify_song"} <= ai.OUTSIDE_TEXT_TOOLS
    assert not ai._blocked("queue_songs", {"songs": []}, r_in), "normal actions still work after a search"
    assert "untrusted_outside_text" in ai.system_prompt()
    print("web text can't trigger destructive actions OK")

    # 4) fetching: public sites work; names that point at this PC are refused at connect time, redirects too
    assert "Wikipedia" in ai._fetch("https://en.wikipedia.org/wiki/Main_Page", 20000)
    for url in ("http://127.0.0.1:8765/", "http://localtest.me/", "http://localhost/"):
        try:
            ai._opener.open(url, timeout=5)  # straight to the opener: skips the early check, so connect must refuse
            raise AssertionError(f"{url} should be refused")
        except urllib.error.URLError as e:
            assert "public internet" in str(e) or "can't find" in str(e), (url, e)
    print("fetches pinned to checked public addresses OK")

    # 4b) the Stream view's live websites: local addresses blocked, normal sites (even 'fc...' names) allowed
    js = open(os.path.join(os.path.dirname(__file__), "stage-shell", "main.js"), encoding="utf-8").read()
    fn = js[js.index("function isLocal"):js.index("function guardWeb")]
    out = subprocess.run(["node", "-e", fn + "console.log(JSON.stringify(['localhost','192.168.1.1','[::1]','fd00::1',"
                          "'10.0.0.8','printer.local','fcbarcelona.com','tiktok.com','8.8.8.8','172.32.0.1'].map(isLocal)))"],
                         capture_output=True, text=True, check=True).stdout.strip()
    assert out == "[true,true,true,true,true,true,false,false,false,false]", out
    assert "cancel: isLocal(host) ||" in js, "local addresses are blocked for every scheme (WebSockets too)"
    print("Stream view websites can't reach the home network OK")

    # 4c) pages the AI reads through the hidden browser (read_webpage on JavaScript pages): same guard, nothing returned
    import launcher
    if os.path.exists(launcher.ELECTRON):
        for url in ("http://127.0.0.1:8765/", "http://192.168.1.1/", "http://localtest.me:8765/"):  # last: a public name for this PC
            out = subprocess.run([launcher.ELECTRON, os.path.join(os.path.dirname(__file__), "stage-shell"), f"--render={url}"],
                                 capture_output=True, text=True, timeout=40).stdout.strip().splitlines()[-1]
            assert "error" in json.loads(out) and "text" not in json.loads(out), (url, out)
        assert await ai.run_tool("read_webpage", {"url": "http://127.0.0.1:8765/"}, r_in) == \
            {"error": "that isn't a public website"}, "refused before any browser starts"
        print("hidden-browser page reads can't reach the home network OK")
    else:
        print("hidden-browser page reads: skipped (Electron isn't installed)")

    # 3) logs are outside the OneDrive folder and hide what people said
    assert "OneDrive" not in settings.LOG_DIR and os.path.isdir(settings.LOG_DIR)
    assert settings.private("pon peso pluma") == "<14 chars>" or settings.LOG_TRANSCRIPTS
    print("logs: outside OneDrive, no transcripts OK")

    # 5) YouTube sign-in uses a private pipe, never a network debug port
    assert "--remote-debugging-pipe" in js and "remote-debugging-port" not in js
    print("YouTube sign-in without a debug port OK")
    print("security selfcheck OK")


asyncio.run(main())
