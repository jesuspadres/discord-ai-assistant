"""JessyOS (the TV launcher on this Mac, ~/jessy-os) for the AI: put things on the TV through JessyOS's own Claude, or
press its remote keys to move around the screen. Talks to the JessyOS hub as a paired phone does; the bot's owner pairs it
once with `.jessyos pair` (the TV shows the code). ai.py merges these tools into its list."""
import asyncio, contextlib, json, re, time

import aiohttp
import keyring

import bot
from bot import CONFIG, client, say

TOKEN = "jessyos_token"  # keychain entry, next to the bot token
KEYS = ["up", "down", "left", "right", "ok", "back", "home", "backspace", "space", "playpause", "rw", "ff", "menu",
        "volup", "voldown", "mute"]

TOOLS = [
    {"type": "function", "function": {
        "name": "jessyos", "description": "Control or ask about the living-room TV (JessyOS): play a movie, show or "
        "a specific episode (\"the one where…\" works too), subtitles in a language, dubbed audio, skip ahead or back, "
        "the next episode, a live TV channel, a live game or WWE show, a streaming app (Netflix, YouTube…), home, "
        "play/pause, TV volume, lights and plugs, an announcement on the Echo speakers, or what's on screen. The TV's "
        "own assistant does it: it sees the screen, so pass the person's words as they are, \"this\" and \"the second "
        "one\" included. It says what it did.",
        "parameters": {"type": "object", "properties": {"request": {"type": "string", "description":
            'the request in the person\'s words, e.g. "play The Office S3E10 with Spanish subtitles", "put on ESPN", '
            '"skip this episode", "go back 30 seconds"'}}, "required": ["request"]}}},
    {"type": "function", "function": {
        "name": "jessyos_remote", "description": "Press JessyOS's remote keys to move around the TV screen step by "
        "step (menus, app rows, a player) and type into a search box. Use it when the person navigates by hand "
        '("go down two and press OK", "back", "type stranger things"); to put something on, use jessyos. You '
        "can't see the screen.",
        "parameters": {"type": "object", "properties": {
            "keys": {"type": "array", "items": {"type": "string", "enum": KEYS}, "description": "pressed in order, at most 20"},
            "text": {"type": "string", "description": "typed after the keys"},
            "enter": {"type": "boolean", "description": "press OK after typing"}}}}},
]
NAMES = {t["function"]["name"] for t in TOOLS}


# the TV and its apps as people say them and speech recognition spells them: "JessyOS", "Jesse OS", "Jessie's OS",
# "Jesflix", "Jess flicks", "chess flix", "the TV", "la tele"
TV_WORDS = re.compile(r"\bj[ae]s+(?:y|i|ie|e)?'?s?\s*-?\s*o\.?\s*s\b|\b[jc]h?e?s+(?:e|ie|y)?\s*-?\s*fli(?:x|c?ks?)\b"
                      r"|\b(?:tv|tele|telly|televisi[oó]n)\b", re.I)


def mentions_tv(text: str) -> bool:
    return bool(TV_WORDS.search(text))


async def allowed(user) -> bool:
    """The TV is in the bot owner's home: only whoever owns this bot's Discord application (or its team) may use it,
    not the admins of every server the bot is in."""
    try:
        return await client.is_owner(user)
    except Exception:  # Discord didn't say who owns the bot: no TV
        return False


class HubError(Exception):
    pass


async def _until(ws, done, secs: float) -> dict:
    """The first hub message for which done(msg) is true."""
    async def read():
        async for m in ws:
            if m.type == aiohttp.WSMsgType.TEXT and done(msg := json.loads(m.data)):
                return msg
        raise HubError("JessyOS closed the connection")
    return await asyncio.wait_for(read(), secs)


@contextlib.asynccontextmanager
async def _hub(token: str):
    async with aiohttp.ClientSession() as s:
        try:
            ws = await asyncio.wait_for(s.ws_connect(CONFIG["jessyos_url"] + "/ws", params={"token": token}), 5)
        except (aiohttp.ClientError, OSError, asyncio.TimeoutError) as e:
            raise HubError(f"can't reach JessyOS at {CONFIG['jessyos_url']}: is it running? (the address is in the app's Assistant tab)") from e
        async with ws:
            hello = await _until(ws, lambda m: m["t"] == "hello", 5)
            if token and hello.get("role") != "phone":
                raise HubError(f"JessyOS forgot this pairing: the bot's owner types `{CONFIG['prefix']}jessyos pair` again")
            yield ws


def _token() -> str:
    if token := keyring.get_password(bot.KEYRING_SERVICE, TOKEN):
        return token
    raise HubError(f"not connected to JessyOS yet: the bot's owner types `{CONFIG['prefix']}jessyos pair` once")


async def ask(request: str) -> dict:
    async with _hub(_token()) as ws:
        if (await _until(ws, lambda m: m["t"] == "chat", 5)).get("busy"):  # it ignores new requests while busy
            raise HubError("the TV's assistant is busy with another request; try again in a moment")
        await ws.send_json({"t": "chat", "text": request[:4000]})
        await _until(ws, lambda m: m["t"] == "chat" and m.get("busy"), 10)
        log = (await _until(ws, lambda m: m["t"] == "chat" and not m.get("busy"), 120))["log"]
    after = log[max((i for i, e in enumerate(log) if e["role"] == "user"), default=-1) + 1:]
    return {"done": [e["text"] for e in after if e["role"] == "event"],
            "tv_says": " ".join(e["text"] for e in after if e["role"] == "assistant")}


_quiet_until = 0.0  # a JessyOS that doesn't answer "whatson" (older, or off): don't hold every request up for it


async def on_screen() -> str | None:
    """What the TV shows, for the AI's prompt; None when not paired, off, or slow (it never holds a request up long)."""
    global _quiet_until
    if time.monotonic() < _quiet_until or not keyring.get_password(bot.KEYRING_SERVICE, TOKEN):
        return None
    try:
        async with _hub(_token()) as ws:
            await ws.send_json({"t": "whatson"})
            return (await _until(ws, lambda m: m["t"] == "whatson", 1.5))["text"] or None
    except (HubError, asyncio.TimeoutError, aiohttp.ClientError, OSError, ValueError):
        _quiet_until = time.monotonic() + 60
        return None


async def remote(args: dict) -> dict:
    keys = [k for k in args.get("keys") or [] if k in KEYS][:20]
    text, enter = str(args.get("text") or "")[:500], bool(args.get("enter"))
    async with _hub(_token()) as ws:
        for k in keys:
            await ws.send_json({"t": "key", "k": k})
            await asyncio.sleep(0.25)  # lets the TV's screens move before the next press
        if text or enter:
            await ws.send_json({"t": "text", "s": text, "enter": enter})
    return {"pressed": keys, "typed": text}


async def run_tool(name: str, args: dict, req) -> dict:
    try:
        return await (ask(str(args.get("request") or "")) if name == "jessyos" else remote(args))
    except HubError as e:
        return {"error": str(e)}
    except asyncio.TimeoutError:
        return {"error": "JessyOS didn't answer in time"}


@client.command(name="jessyos")
async def jessyos_command(ctx, action: str = ""):
    """`.jessyos pair`: connect the assistant to JessyOS once. The TV shows a 6-digit code to type here."""
    p = CONFIG["prefix"]
    if action != "pair":
        return await say(ctx, f"`{p}jessyos pair` connects me to JessyOS. Then just ask me to put things on the TV.")
    if not await allowed(ctx.author):
        return await say(ctx, "Only the bot's owner (whoever made it in the Discord Developer Portal) can connect the TV.")
    is_code = lambda m: m.author == ctx.author and m.channel == ctx.channel and re.fullmatch(r"\s*\d{6}\s*", m.content)
    try:
        async with _hub("") as ws:  # the TV shows the code only while an unpaired device is connected
            await say(ctx, "Type the 6-digit code showing on the TV (within 3 minutes).")
            code = (await client.wait_for("message", check=is_code, timeout=180)).content.strip()
            await ws.send_json({"t": "pair", "code": code, "name": "Discord AI Assistant"})
            r = await _until(ws, lambda m: m["t"] in ("paired", "pairFail"), 10)
    except HubError as e:
        return await say(ctx, f"{e}.")
    except asyncio.TimeoutError:
        return await say(ctx, f"No code came in time. Try `{p}jessyos pair` again.")
    if r["t"] != "paired":
        return await say(ctx, f"That code didn't match. Try `{p}jessyos pair` again.")
    keyring.set_password(bot.KEYRING_SERVICE, TOKEN, r["token"])  # never written to a file or shown
    await say(ctx, "Connected to JessyOS. Ask me to put something on the TV.")
