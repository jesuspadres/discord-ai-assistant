# AI assistant for Discord

An AI teammate that lives in your Discord server. Ask it by text (@mention or `.ai`) or by voice ("hey bot, …"), and it
acts through real tools instead of just chatting:

- **Knowledge base answers**: drop your FAQ, policies, prices or onboarding docs in `knowledge/` and it answers
  questions from them, citing the file. A support desk that never sleeps.
- **Channel catch-up**: "what did I miss in #general?" gives the decisions, open questions and action items (who does
  what), only from channels the person asking can read.
- **Voice meeting notes**: `.notes` in a voice call transcribes everyone on the bot's own computer (no audio leaves it);
  `.notes stop` posts a summary, decisions, action items and the full transcript.
- **Reminders**: "remind the team Friday at 3pm to send the invoices". Saved to disk, so they survive restarts.
- **Research**: web search, news, Wikipedia and web page summaries, shown as cards or on a shared screen.
- **Voice in and out**: wake word, speech recognition and spoken replies (English and Spanish): free and offline, or
  ElevenLabs voices and transcription. Long answers are spoken as a short summary; the full answer stays in the chat.
- **Buttons on answers**: links become buttons, suggested follow-up questions are one click, reminders get a Cancel
  button and meeting notes a Stop button.
- **Music and Stream view**: an AI DJ for the voice channel and a big screen to share in calls (details below).

Built to be safe in a real server: only people in the bot's voice channel can control it there, text from the web or
other people's messages can't trigger destructive actions, the bot only fetches public internet addresses, logs never
contain what people say, and secrets live in the system keychain. Runs on your own Windows or Mac machine with any
OpenAI-compatible AI provider. A desktop app starts it and edits every setting, no terminal needed.

Needs: Python 3.10+, ffmpeg and Node.js on PATH.

## Business uses
| Need | What it does |
|------|--------------|
| Customer support / community | Answers from your docs 24/7, cites the source, says so when the docs don't cover it |
| Remote teams | Meeting notes with action items, "what did I miss", reminders for deadlines |
| Onboarding | New members ask "how do I…" and get your procedures, not a guess |
| Communities and creators | Research on demand, shared screen for watch parties, music for hangouts |

## Download the app (Mac and Windows)

Every push to `main` builds a ready-to-run app with everything inside (Python, ffmpeg, node, the Opus voice library and
the speech models; ~1.3 GB, nothing else to install):
[Releases → latest](../../releases/tag/latest).

- **Mac** (Apple Silicon): `Discord-Assistant-mac-arm64.zip`. Unzip, move **Discord Assistant** to Applications.
  It isn't signed by Apple, so the first time: right-click it → **Open** → **Open**. If macOS says it's damaged, run
  `xattr -dr com.apple.quarantine "/Applications/Discord Assistant.app"` in Terminal once.
- **Windows** (64-bit): `Discord-Assistant-windows-x64.zip`. Unzip (right-click → Extract All), open the folder, run
  **Discord Assistant.exe**. SmartScreen may warn the first time: **More info** → **Run anyway**.

Your settings and knowledge files live in
`Documents/Discord Assistant`; keys stay in the Keychain / Credential Manager. Then follow step 1 below.

## 1. Create the bot in Discord
1. https://discord.com/developers/applications -> **New Application**
2. **Bot** tab -> **Reset Token** -> copy it (keep it secret)
3. **OAuth2 -> URL Generator**: scopes `bot` + `applications.commands`;
   permissions `Connect`, `Speak`, `Send Messages`, `Read Message History` (catch-up), `Attach Files` (transcripts). Open the generated URL and add it to your server.

## 2. Run it
```
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python bot.py
```
The first run asks for the bot token and saves it in Windows Credential Manager
(entry "discord-music-bot"), so later runs start straight away. If you reset the token,
the bot forgets the old one and asks again. Turn on **Message Content Intent** on the Bot tab.

## On a Mac
Everything works the same on macOS (Apple Silicon or Intel), in the same code.
1. Install Homebrew from https://brew.sh if you don't have it.
2. In Terminal, in this folder: `bash setup-mac.sh` (one time; installs Python 3.12, ffmpeg, Node.js, both bot
   environments, the Stream view window and the voice models, ~650 MB).
3. Open **Discord Assistant** from Launchpad or Spotlight (setup puts it in your Applications folder; drag it to the
   Dock to keep it there). No Terminal needed. If you move this folder, run `bash make-mac-app.sh` to update it.
   **Music Bot.command** in this folder still works too (it keeps a Terminal window open).

Differences from Windows: the token
and AI key go in the Mac Keychain; **Sign in to YouTube** uses Chrome or Edge; `selfcheck_voice.py` needs Windows
(it uses Windows text-to-speech), the other self-checks run with `.venv/bin/python` instead of `.venv\Scripts\python`.
Not tested on a real Mac yet.

## The app (no terminal needed)
On a Mac, open **Discord Assistant**; on Windows, double-click **Music Bot** on the desktop (it runs
`.venv\Scripts\pythonw.exe launcher.py`). The app opens in its own window (the same Electron as the Stream view);
without Electron it opens as a Chrome / Edge app window instead. From the window you can:
start/stop the bot (Chat only, or Chat + voice), follow a setup checklist, see what's playing and control it,
manage the queue, and change settings in sections: **Assistant** (on/off, language, personality, model),
**Voice** (wake word, listening timing, speech recognition, spoken voice), **General** (prefix, reply phrases, music),
**Keys & accounts** (bot token, AI key, ElevenLabs key) and **Activity** (the log). Changes show a save bar.

- Settings are saved in `config.json` and most apply immediately while the bot runs.
- Closing the window doesn't stop the music; reopening the app reconnects to the running bot.
- Only one bot can run at a time (the app refuses to start a second one, and so does the terminal).
- If the bot is started from a terminal instead, it works the same but the app can't show or control it.

## Server assistant
Turn on the AI (next section) and ask by text or voice. Everything below is a tool the AI calls; the code decides what
really happens.
- **Knowledge base**: any `.md` or `.txt` file in `knowledge/` (each heading is one searchable section; edits apply at once).
  `knowledge/about-the-assistant.md` is an example to replace. Questions about the business ("what are your hours",
  "how do refunds work") are answered from it with the file named; if nothing matches, it says so.
- **Catch-up**: "what did I miss in #general", "summarize today in #sales", "what did we decide about the launch" reads
  up to 300 messages from the last 1-168 hours. It refuses channels the person asking can't read.
- **Reminders**: "remind me in 20 minutes to call Ana", "remind us Friday 3pm to send invoices", "my reminders",
  "cancel reminder 3". Posted in the channel they were set in, pinging only the person who set them. Up to 50 pending per
  server, kept in `reminders.json` (readable only by your account). Only the person who set one or a moderator (Manage
  Messages) can cancel it.
- **Meeting notes** (Chat + voice mode): `.notes` (or "hey bot, take notes") starts, `.notes stop` ends,
  `.notes status` shows progress. The bot says out loud and in text that it's transcribing. Speech is recognized
  offline; only the text is kept, in memory. On stop (or if the bot leaves the channel) it posts a summary, decisions,
  action items and open questions, plus the full transcript as a `.txt` file. The summary is written by the AI provider
  from the transcript text; without the AI only the transcript is posted. Only people in the voice channel can start it.

## ElevenLabs (optional)
In the app: paste your ElevenLabs API key under **ElevenLabs** → Save key → **Test** (it lists your voices; click one
to use it, or leave the voice ID empty for your account's first voice), then pick **Voice engine: ElevenLabs** and/or
**Speech recognition: ElevenLabs** and Save settings. Speaking uses `eleven_flash_v2_5`, listening `scribe_v2`.
If ElevenLabs fails (no credits, offline, bad key), the free offline voice and recognizer take over automatically.
The wake word is always heard offline. With ElevenLabs listening, what people say to the bot and meeting audio go to
ElevenLabs; the meeting-notes message says so.

## Buttons on answers
Links in an AI answer become buttons under it, and the AI adds up to three follow-up buttons ("Evening showtimes only")
that ask the question for whoever presses them, with the same permission rules as typing it. Reminders get **Cancel
reminder** (its author or a moderator) and meeting notes **Stop notes** (people in the voice channel). Buttons keep
working after the bot restarts.

## Music DJ (AI)
Talk to the bot: `@PANCAKE 2 put on something for a rainy night`, `.ai make a playlist like Ella Baila Sola`,
or by voice after the wake word ("hey bot, pon algo para el gym"). It picks real songs and acts through tools:
search (titles, artists, lyric snippets), similar songs (YouTube Music radio via ytmusicapi), queue, skip/pause/
volume/shuffle/stop, remove songs, and "what's this song?" (plays near your mic, identified with ShazamIO; voice mode only).
Also: jump to a queued song ("ponme la de Marlboro Rojo ya"), move one up ("play El Azul next"), repeat the current
song, relative volume ("súbele tantito"), and saved playlists ("guarda esto como gym", "pon mi playlist del gym",
"what playlists do I have", "delete gym"); saved playlists live in `playlists.json`.

Setup in the app: AI API key → paste key → Save key → Test connection, then tick "Let people talk to the bot" and Save.
Default provider is cheaperinference.com (`https://api.cheaperinference.com/v1`, model `deepseek-v4.1-flash`);
any OpenAI-compatible service works. Each request is capped at 5 AI steps and 30 queued songs.
Humming a tune isn't supported (no usable open-source hum-to-search); lyrics or a description work well instead.

## Voice replies and sounds
The bot says its AI replies out loud in the voice channel with a free, offline Piper voice (Mexican Spanish,
male "ald" by default, 1.25x speed); music pauses for it. Toggle it with the 🗣️ Voice replies button on the panel
or in More ▾, or in the app (where you can also pick the voice and speed). Voice files live in
`%USERPROFILE%\.cache\discord-music-bot\models\vits-piper-es_MX-*`.
While the bot works (AI thinking, the first song loading) it plays a soft two-note "thinking" loop, quietly on top of
the music if something is playing. English replies switch to a male US-English voice automatically.
If a song switch would cut the bot off mid-sentence, the new song lets it finish first and then fades in.
When the bot asks you something back by voice, it chimes after speaking and listens for your answer (no wake word).

`.play X` / "pon X" plays it now; `.add X` / "agrega X" adds to the end of the queue; "skip to / adelántate a X"
drops every song before X; "play X next" moves it up; "…instead" / "solo eso" replaces the queue.
The app's 🔊 Bot volume slider (always visible while the bot runs) changes the current song and later ones.

## Stream view (share it in Discord)
Click **📺 Stream view** in the app: a big window to screen-share in your voice call. It shows the song's video (muted,
in sync with the bot's audio; album art when YouTube won't embed it), timed lyrics, up next with who requested each
song, and pop-ups when someone skips/adds/asks the AI. Everyone keeps controlling the bot as usual (voice, `.play`,
buttons). The AI can put things on it: "quién es Peso Pluma" (artist card), "pon la entrevista de…" (a YouTube video
with sound; the music pauses and resumes when it's cleared or ends), facts or lists as cards, "quítalo" to clear.
Share it with **Screen → Window → Stream view** and turn on "Also share sound" so friends hear AI-picked videos.
The Stream view opens in its own Electron window (`stage-shell/`; Electron 44 lives in
`%USERPROFILE%\.cache\discord-music-bot\electron`). AI-picked videos play on the real youtube.com page laid over the
video area, so even videos whose owners block embedding (WWE, AAA…) play in full quality. **Sign in to YouTube**
(in the bar that appears on mouse-over) opens Google's sign-in; you type your details there and it's remembered.
Only YouTube Premium removes ads. Without Electron it falls back to an Edge window and a 360p stream for blocked videos.
Sidebar: move the mouse over the window for **Sidebar / Auto / Minimal** (or press S). Auto shows it only when the song
has lyrics; Minimal is just the video plus a small now-playing strip. The choice is remembered.
The AI can also put up any YouTube video (sports, lucha libre, clips, not just music), Wikipedia lookups, news
headlines on any topic, and answers from a web page you link (it reads the page; nothing is posted) (only public internet addresses, never your network).
It searches the web for free (the `ddgs` library: Yahoo/Bing/Google results, no key) to answer questions about facts,
scores and news, shows pictures ("enséñame una foto de…"), and opens any website live ("abre este link": TikTok,
Twitch, news pages; live sites need the Electron window). While a video is on screen, questions and pictures show in
a panel beside it instead of replacing it, and seek / volume requests go to the video.
`.play` with a YouTube link that isn't music (sports, podcasts, clips) puts it on the Stream view instead of the queue.
The Stream view keeps drawing while other windows cover it, so the Discord share doesn't go black.
When the Stream view isn't open, nothing is put on a screen nobody sees: videos play as sound in the voice channel,
cards / pictures / links are posted in Discord as widgets, and seek / volume work on the song. Closing the Stream view
mid-video takes the video down and the music continues.

## Commands
`.play <song, YouTube link or Spotify link>` · `.add <song or link>` · `.watch <video, link or search>` ·
`.seek 1:23` · `.ff [secs]` · `.rewind [secs]` · `.volume 80 / +20 / -20` · `.join` · `.skip` · `.pause` · `.resume` ·
`.queue` · `.shuffle` · `.stop` · `.test` · `.help`
Assistant: `.ai <anything>` (or @mention) · `.notes` / `.notes stop` / `.notes status` (Chat + voice mode)
Seek, fast-forward and rewind work on the song, or on the video on the Stream view if one is up; ⏪ ⏩ are under More ▾.

Every reply starts with a random phrase from `INTROS` near the top of bot.py; edit that list to change them.

Skipping (or asking the AI for a song "now") keeps the current song playing until the next one has loaded
(YouTube takes ~8-15 s), then switches with no silent gap; usually the next song is already preloaded.

Each song gets a now-playing card (art, artist and views, progress bar updated every 10 s, up next, volume, who
requested it) with one row of buttons: ⏯️ ⏭️ ⏹️ 🎤 Talk (voice mode; Queue in music mode) and More ▾, which opens
every control just for you: shuffle, repeat, volume ∓20, add song, queue, listen on/off, leave, help.
When nothing is playing (bot just joined, queue ran out, or `.panel`) a control panel shows ➕ Add song (a text box),
🎤 Talk (push-to-talk, no wake word), 👂 Listen on/off, 📜 Queue and More ▾. Only the newest panel is kept.
Control buttons only work for people in the bot's voice channel. Finished songs shrink to "Played".
All other replies are small cards too (red when something failed).

## Voice commands (optional, `bot_voice.py`)
Same bot plus "hey bot, play <song>". Runs on py-cord in its own venv, because discord.py can't hear
DAVE-encrypted voice yet. Run **either** `bot.py` or `bot_voice.py`, not both (same token).
```
python -m venv .venv-voice
.venv-voice\Scripts\pip install -r requirements-voice.txt
.venv-voice\Scripts\python bot_voice.py
```
Models (~500 MB) go in `%USERPROFILE%\.cache\discord-music-bot\models` (not OneDrive):
`sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8` and `sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01`
from https://github.com/k2-fsa/sherpa-onnx/releases (asr-models / kws-models), plus `silero_vad.onnx` (asr-models, a
single file): the speech detector that ends a command when you stop talking even with background noise, and sends only
the speech to the recognizer. Without it, a command ends when Discord stops sending your audio.
For less noise, also turn on **Noise Suppression (Krisp)** in Discord (User Settings → Voice & Video).

`.listen` turns the ears on, `.unlisten` off. Say "hey bot", hear the chime (music pauses), then
"play …", "skip", "pause", "resume", "stop", "shuffle" (Spanish works too: "pon …", "siguiente", "para").
Only the person who said "hey bot" is listened to until the command ends.
`.venv-voice\Scripts\python selfcheck_voice.py` tests the voice pipeline offline using Windows text-to-speech.

## Check without Discord
`.venv\Scripts\python selfcheck.py` tests Spotify parsing, YouTube lookup and audio decoding.
`.venv\Scripts\python selfcheck_card.py` tests the now-playing card and buttons (add `voice` and use .venv-voice for py-cord).
`.venv\Scripts\python selfcheck_ai.py` tests the AI assistant with a fake model (free) and real YouTube Music lookups.
`.venv\Scripts\python selfcheck_security.py` tests the safety rules below.
`.venv\Scripts\python elevenlabs.py` tests the ElevenLabs code against a fake API (no key or credits needed).
`.venv\Scripts\python selfcheck_assistant.py` tests the knowledge base, catch-up, reminders and permissions offline;
with `.venv-voice` it also tests meeting notes.

## Safety rules
- While the bot is in a voice channel, only people in that channel can control it (commands, buttons, the AI).
  Anyone can still look things up (`.queue`, `.help`, asking the AI who someone is).
- Text the AI reads from web pages, search results and channel messages is marked untrusted; after reading it, the AI
  won't delete playlists, stop / clear / disconnect, cancel reminders or start meeting notes in that same request.
- Catch-up only reads channels the person asking can read. Reminders never ping @everyone or roles.
- The bot and the Stream view only open public internet addresses, checked at connect time, never your PC or network.
- YouTube sign-in talks to Edge over a private pipe (no network debug port).
- Logs live in `%USERPROFILE%\.cache\discord-music-bot\logs` (not OneDrive) and leave out what people say or ask.
  To log that while debugging, start the bot with `BOT_LOG_TRANSCRIPTS=1`.

If YouTube playback breaks later, update yt-dlp first: `.venv\Scripts\pip install -U "yt-dlp[default]"`
