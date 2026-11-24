"""Offline test of the app (launcher.py) talking to the bot's real control channel; no Discord login.
Run: .venv\\Scripts\\python selfcheck_app.py"""
import asyncio, json, os, threading, urllib.error, urllib.request

os.environ.update(BOT_CONTROL_PORT="8796", BOT_CONTROL_KEY="selfcheck")
import bot, launcher  # noqa: E402

PAGE_PORT = 8795


def page_req(path, key=None, host=f"127.0.0.1:{PAGE_PORT}", body=None):
    r = urllib.request.Request(f"http://127.0.0.1:{PAGE_PORT}{path}", data=None if body is None else json.dumps(body).encode(),
                               headers={"Host": host, **({"X-Key": key} if key else {})})
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


async def main():
    closed = []

    async def fake_close():
        closed.append(True)

    bot.client.close = fake_close
    await bot.start_control_api()
    launcher.bot.update(pid=os.getpid(), port=8796, key="selfcheck")
    call = lambda *a: asyncio.to_thread(launcher.bot_call, *a)

    # the real app -> bot calls, exactly as the buttons make them
    assert (await call("/state"))["guilds"] == []
    assert (await call("/reload", {})) == {"ok": True}, "settings must reach the running bot"
    assert "HTTP 405" in (await call("/reload"))["error"], "a GET must give a readable error, not crash"
    launcher.bot["key"] = "wrong"
    assert (await call("/state"))["error"] == "forbidden"
    launcher.bot["key"] = "selfcheck"
    assert (await call("/shutdown", {})) == {"ok": True}
    await asyncio.sleep(0.2)
    assert closed, "shutdown must close the Discord client"

    # the app's own server: key + Host checks, and a crashing route still answers
    launcher.PORT = PAGE_PORT
    srv = launcher.ThreadingHTTPServer(("127.0.0.1", PAGE_PORT), launcher.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    code, page = await asyncio.to_thread(page_req, "/")
    key = page.split(b'const KEY = "')[1].split(b'"')[0].decode()
    assert code == 200 and b"{{BOOT}}" not in page and b'"ai_model"' in page, "settings must be in the page"
    code, stage = await asyncio.to_thread(page_req, "/stage")
    assert code == 200 and key.encode() in stage and b"{{PAGE_KEY}}" not in stage, "Stream view must get the page key"
    assert (await asyncio.to_thread(page_req, "/video?id=saYGiwAv9FU"))[0] == 403, "video stream needs the key"
    assert (await asyncio.to_thread(page_req, f"/video?id=../../x&k={key}"))[0] == 403, "only real YouTube ids"
    assert (await asyncio.to_thread(page_req, "/api/status"))[0] == 403
    assert (await asyncio.to_thread(page_req, "/api/status", key, "evil.example:8795"))[0] == 403
    launcher.stop = lambda: 1 / 0  # simulate a bug inside a button's handler
    code, body = await asyncio.to_thread(page_req, "/api/stop", key, f"127.0.0.1:{PAGE_PORT}", {})
    assert code == 500 and b"ZeroDivisionError" in body, (code, body)
    srv.shutdown()
    print("app selfcheck OK")


asyncio.run(main())
