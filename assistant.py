"""Server assistant tools for the AI (ai.py merges these into its tool list): catch up on a channel, answer from the
server's knowledge base (the knowledge/ folder), reminders, and voice meeting notes (bot_voice.py does the listening)."""
import asyncio, datetime, glob, json, logging, os, re, time, unicodedata

import discord

import bot
from bot import client

HERE = os.path.dirname(os.path.abspath(__file__))
KNOWLEDGE_DIR = os.path.join(HERE, "knowledge")
REMINDERS_PATH = os.path.join(HERE, "reminders.json")
MAX_REMINDERS = 50   # pending per server
log = logging.getLogger("discord.assistant")
meeting_hook = None  # set by bot_voice: async (req, action) -> dict; meeting notes need the voice add-on

TOOLS = [
    {"type": "function", "function": {
        "name": "catch_up", "description": "Read a text channel's recent messages so you can summarize them "
        "(what did I miss, decisions, open questions, action items). Defaults to the current channel.",
        "parameters": {"type": "object", "properties": {
            "channel": {"type": "string", "description": "channel name, without #; empty = this channel"},
            "hours": {"type": "integer", "description": "how far back, default 24, max 168"},
            "limit": {"type": "integer", "description": "max messages, default 150, max 300"}}}}},
    {"type": "function", "function": {
        "name": "search_knowledge", "description": "Search this server's knowledge base (FAQ, policies, product and "
        "business info written by the owners). Use it for any question about the business, its products, rules or "
        "procedures, before the web.",
        "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "set_reminder", "description": "Post a reminder in this channel later, mentioning the person who asked.",
        "parameters": {"type": "object", "properties": {
            "text": {"type": "string", "description": "what to remind about"},
            "at": {"type": "string", "description": "local date and time, YYYY-MM-DD HH:MM"},
            "in_minutes": {"type": "integer", "description": "instead of at: minutes from now"}},
            "required": ["text"]}}},
    {"type": "function", "function": {
        "name": "list_reminders", "description": "Pending reminders in this server.",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "cancel_reminder", "description": "Cancel a pending reminder by its id (from list_reminders).",
        "parameters": {"type": "object", "properties": {"id": {"type": "integer"}}, "required": ["id"]}}},
    {"type": "function", "function": {
        "name": "meeting_notes", "description": "Take notes of the voice channel: start transcribing everyone, "
        "stop (posts a summary with decisions and action items plus the full transcript), or status.",
        "parameters": {"type": "object", "properties": {
            "action": {"type": "string", "enum": ["start", "stop", "status"]}}, "required": ["action"]}}},
]
NAMES = {t["function"]["name"] for t in TOOLS}
ANYONE = NAMES - {"meeting_notes"}  # not about the voice channel, so people outside it may use them too


def _plain(s: str) -> str:
    """Lowercase without accents, so "política" matches "politica"."""
    return "".join(c for c in unicodedata.normalize("NFKD", s.lower()) if not unicodedata.combining(c))


def search_knowledge(query: str, n: int = 5) -> list[dict]:
    # shortcut: word-overlap ranking over markdown sections; switch to embeddings past a few hundred pages of docs
    words = {w[:5] for w in re.findall(r"\w{3,}", _plain(query))}  # 5-letter stems: "recorded" finds "recording"
    hits = []
    for path in sorted(glob.glob(os.path.join(KNOWLEDGE_DIR, "**", "*.md"), recursive=True) +
                       glob.glob(os.path.join(KNOWLEDGE_DIR, "**", "*.txt"), recursive=True)):
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
        for section in re.split(r"\n(?=#{1,6} )", text):  # one hit per heading, so answers keep their context
            body, head = _plain(section), _plain(section.split("\n", 1)[0])
            score = sum(w in body for w in words) + sum(w in head for w in words)  # heading words count double
            if score and section.strip():
                hits.append((score, os.path.relpath(path, KNOWLEDGE_DIR), section.strip()[:1500]))
    hits.sort(key=lambda h: -h[0])
    return [{"source": src, "text": text} for _, src, text in hits[:n]]


def _load_reminders() -> list:
    try:
        with open(REMINDERS_PATH, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return []


reminders: list[dict] = _load_reminders()


def _save_reminders():
    with open(REMINDERS_PATH, "w", encoding="utf-8") as f:
        json.dump(reminders, f, indent=1, ensure_ascii=False)
    os.chmod(REMINDERS_PATH, 0o600)  # what people asked to be reminded of stays private to your account


def _when(ts: float) -> str:
    return datetime.datetime.fromtimestamp(ts).strftime("%a %b %d, %H:%M")


async def catch_up(args: dict, req) -> dict:
    g, name = req.guild, str(args.get("channel") or "").strip().lstrip("#").lower()
    ch = req.channel
    if name:
        ch = next((c for c in g.text_channels if c.name.lower() == name), None)
        if not ch:
            return {"error": f"no text channel named {name!r}", "channels": [c.name for c in g.text_channels][:50]}
    perms = ch.permissions_for(req.member)
    if not (perms.view_channel and perms.read_message_history):
        return {"error": f"{req.member.display_name} can't read #{ch.name}"}  # never leak channels they can't see
    hours = max(1, min(int(args.get("hours") or 24), 168))
    limit = max(10, min(int(args.get("limit") or 150), 300))
    since = discord.utils.utcnow() - datetime.timedelta(hours=hours)
    lines = []
    async for m in ch.history(limit=limit, after=since, oldest_first=False):  # newest first, flipped below
        text = m.content or (m.embeds[0].description if m.embeds and m.embeds[0].description else "")
        if m.attachments:
            text += " [" + ", ".join(a.filename for a in m.attachments) + "]"
        if text.strip():
            lines.append(f"{m.created_at.astimezone():%a %H:%M} {m.author.display_name}: {text[:400]}")
    lines.reverse()
    return {"channel": ch.name, "hours": hours, "messages": len(lines), "log": "\n".join(lines)[-12000:]}


async def run_tool(name: str, args: dict, req):
    g = req.guild
    if name == "catch_up":
        return await catch_up(args, req)
    if name == "search_knowledge":
        found = await asyncio.to_thread(search_knowledge, args.get("query") or "")
        return {"results": found} if found else {"info": "nothing in the knowledge base about that"}
    if name == "set_reminder":
        text = str(args.get("text") or "").strip()[:300]
        try:
            due = time.time() + 60 * int(args["in_minutes"]) if args.get("in_minutes") else \
                datetime.datetime.fromisoformat(str(args.get("at") or "").strip()).timestamp()
        except ValueError:
            return {"error": "give the time as YYYY-MM-DD HH:MM (local time) or in_minutes"}
        if not text or not time.time() < due < time.time() + 366 * 86400:
            return {"error": "need some text and a time in the next year"}
        mine = [r for r in reminders if r["guild"] == g.id]
        if len(mine) >= MAX_REMINDERS:
            return {"error": f"this server already has {MAX_REMINDERS} pending reminders"}
        r = {"id": max((r["id"] for r in reminders), default=0) + 1, "guild": g.id, "channel": req.channel.id,
             "author": req.member.id, "by": req.member.display_name, "due": due, "text": text}
        reminders.append(r)
        _save_reminders()
        req.buttons.append(("Cancel reminder", f"rem:cancel:{r['id']}"))
        return {"set": r["id"], "when": _when(due), "text": text}
    if name == "list_reminders":
        mine = sorted((r for r in reminders if r["guild"] == g.id), key=lambda r: r["due"])
        req.buttons += [(f"Cancel: {r['text'][:60]}", f"rem:cancel:{r['id']}") for r in mine[:5]]  # one tap, no ids
        return [{"id": r["id"], "when": _when(r["due"]), "text": r["text"], "by": r["by"]} for r in mine] or \
            {"info": "no pending reminders"}
    if name == "cancel_reminder":
        r = next((r for r in reminders if r["guild"] == g.id and r["id"] == int(args["id"])), None)
        if not r:
            return {"error": f"no reminder {args['id']}"}
        if r["author"] != req.member.id and not req.channel.permissions_for(req.member).manage_messages:
            return {"error": f"only {r['by']} or a moderator can cancel that one"}
        reminders.remove(r)
        _save_reminders()
        return {"cancelled": r["text"]}
    if name == "meeting_notes":
        if not meeting_hook:
            return {"error": "meeting notes need the bot started as Chat + voice"}
        return await meeting_hook(req, args.get("action") or "status")
    return {"error": f"unknown tool {name}"}


async def reminder_loop():
    while True:
        await asyncio.sleep(15)
        due = [r for r in reminders if r["due"] <= time.time()]  # ones missed while offline go out late, not never
        if not due:
            continue
        for r in due:
            reminders.remove(r)
        _save_reminders()  # before sending: a crash mid-send can't post the same reminder twice
        for r in due:
            if not (ch := client.get_channel(r["channel"])):
                continue
            e = discord.Embed(title="⏰ Reminder", description=r["text"], color=bot.ACCENT)
            try:
                await ch.send(f"<@{r['author']}>", embed=e.set_footer(text=f"Set by {r['by']}"),
                              allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=True))
            except discord.HTTPException as ex:
                log.warning(f"[assistant] reminder {r['id']} not sent: {ex}")


@client.listen("on_ready")
async def _start_reminders():
    if not getattr(client, "_reminders", None):  # on_ready fires again after reconnects
        client._reminders = asyncio.create_task(reminder_loop())
