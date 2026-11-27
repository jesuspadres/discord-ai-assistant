"""Offline test of the app (launcher.py) talking to the bot's real control channel; no Discord login.
Run: .venv\\Scripts\\python selfcheck_app.py"""
import asyncio, json, os, shutil, threading, urllib.error, urllib.request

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
    # it quits when its window says goodbye, never just because a background window polls slowly
    now = launcher.time.monotonic
    launcher.last_poll[0], launcher.bye[0] = now() - 600, 0.0
    assert not launcher.app_closed(now()), "10 min without a poll (window in the background) isn't closed"
    assert (await asyncio.to_thread(page_req, "/api/bye", key, f"127.0.0.1:{PAGE_PORT}", {}))[0] == 200
    assert not launcher.app_closed(now()), "a reload gets a few seconds to poll again"
    assert launcher.app_closed(now() + 11), "closed: said goodbye and nothing polled since"
    launcher.last_poll[0] = now()  # reloaded: polled after the goodbye
    assert not launcher.app_closed(now() + 11) and launcher.app_closed(now() + 1801), "30 min of silence still ends it"
    # knowledge base: save, list, delete; only plain file names, never a path out of the folder
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["ASSISTANT_DATA"] = tmp  # launcher reloads settings each request, so DATA follows this
        kb = lambda path, body=None: asyncio.to_thread(page_req, path, key, f"127.0.0.1:{PAGE_PORT}", body)
        code, body = await kb("/api/knowledge_save", {"name": "rules.md", "text": "# Hours\nAbierto 9-5 ñ"})
        assert code == 200 and json.loads(body)["files"] == [{"name": "rules.md", "text": "# Hours\nAbierto 9-5 ñ"}], body
        assert open(os.path.join(tmp, "knowledge", "rules.md"), encoding="utf-8").read().endswith("ñ")
        for bad in ("../evil.md", "sub/x.md", "x.py", ".md", "..\\x.md"):
            assert (await kb("/api/knowledge_save", {"name": bad, "text": "x"}))[0] == 400, bad
        assert os.listdir(tmp) == ["knowledge"], "nothing written outside the folder"
        assert json.loads((await kb("/api/knowledge"))[1])["files"][0]["name"] == "rules.md"
        assert json.loads((await kb("/api/knowledge_delete", {"name": "rules.md"}))[1])["files"] == []
        del os.environ["ASSISTANT_DATA"]
    print("knowledge base editing: save, list, delete, bad names refused OK")
    launcher.stop = lambda: 1 / 0  # simulate a bug inside a button's handler
    code, body = await asyncio.to_thread(page_req, "/api/stop", key, f"127.0.0.1:{PAGE_PORT}", {})
    assert code == 500 and b"ZeroDivisionError" in body, (code, body)
    srv.shutdown()

    # the downloaded app's own speech models: linked into place, and linked again after the app moves
    import models, tempfile
    with tempfile.TemporaryDirectory() as tmp:
        old, dest = models.BUNDLED, os.path.join(tmp, "cache")
        for where in ("app1", "app2"):  # app2: the app was moved, app1's links are broken now
            models.BUNDLED = os.path.join(tmp, where)
            for m in models.ARCHIVES:
                os.makedirs(os.path.join(models.BUNDLED, os.path.basename(m)))
            open(os.path.join(models.BUNDLED, models.VAD), "w").close()
            if where == "app2":
                shutil.rmtree(os.path.join(tmp, "app1"))
                assert len(models.missing(dest)) == len(models.ARCHIVES) + 1
            models.download(progress=lambda t: None, dest=dest)
            assert not models.missing(dest) and os.path.realpath(os.path.join(dest, models.VAD)).startswith(
                os.path.realpath(models.BUNDLED))
        models.BUNDLED = old
    print("bundled speech models: linked, relinked after a move OK")
    print("app selfcheck OK")


asyncio.run(main())
