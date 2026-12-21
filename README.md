# Discord AI Assistant

An AI helper that lives in your Discord server. Talk to it by text (@mention it or type `.ai …`) or by voice
("hey discord, …"), in English or Spanish. It can:

- **Answer from your own docs**: rules, prices, hours, FAQs. Add them in the app's **Knowledge** tab.
- **Catch you up**: "what did I miss in #general?" gives the decisions, open questions and who does what.
- **Take meeting notes** in a voice call: `.notes` to start, `.notes stop` for a summary and the full transcript.
- **Set reminders**: "remind us Friday at 3pm to send the invoices".
- **Look things up**: web search, news, Wikipedia, pictures, YouTube videos.
- **DJ the voice channel**: "pon algo para el gym", "play something chill", "skip", "súbele".
- **Show things on a big screen** (the Stream view) you can share in a call: video, lyrics, what's next.

It runs on your own Mac or Windows computer, with any OpenAI-compatible AI service.

## 1. Get the app

Download the latest build from [Releases → latest](../../releases/tag/latest). Everything is included.

- **Mac** (Apple Silicon): unzip `Discord-AI-Assistant-mac-arm64.zip` and move **Discord AI Assistant** to
  Applications. The first time, right-click it → **Open** → **Open**. If macOS says it's damaged, run this once in
  Terminal: `xattr -dr com.apple.quarantine "/Applications/Discord AI Assistant.app"`
- **Windows**: unzip `Discord-AI-Assistant-windows-x64.zip` and run **Discord AI Assistant.exe**. If SmartScreen
  warns you: **More info** → **Run anyway**.

Your settings and knowledge files go in `Documents/Discord AI Assistant`. Keys go in the Keychain (Mac) or
Credential Manager (Windows), never in a file.

## 2. Create the bot in Discord

1. Go to https://discord.com/developers/applications → **New Application**.
2. **Bot** tab → **Reset Token** → copy it. Also turn on **Message Content Intent** on that tab.
3. **OAuth2 → URL Generator**: tick `bot` and `applications.commands`, then the permissions `Connect`, `Speak`,
   `Send Messages`, `Read Message History` and `Attach Files`. Open the link it makes and add the bot to your server.

## 3. Set it up in the app

1. **Keys & accounts**: paste the bot token and your AI API key (the default service is cheaperinference.com).
2. **Assistant**: turn on "Let people talk to the assistant" and pick a language.
3. **Home**: press **Start**. Pick **Chat + voice** if you want it to listen in voice channels.
4. **In Discord**: join a voice channel and type **`.join`**. The bot comes into your call and posts its controls.
   In Chat + voice, type `.listen` (or press 👂) so it hears its wake word.

That's it. The **Get started** checklist on Home shows anything still missing.

## Using it

| Do this | Say or type |
|---|---|
| Bring the bot into your voice channel | `.join` (then `.listen` to talk to it) |
| Play music | `.play <song or link>`, "pon …", "play …", charts and playlists: "play mexico top 50", "pon éxitos de reggaetón" |
| Control music | `.skip` `.pause` `.resume` `.stop` `.queue` `.shuffle` `.volume 80`, or just ask |
| Ask anything | `@bot …` or `.ai …`, or "hey discord, …" in voice |
| Meeting notes | `.notes`, `.notes stop` |
| Talk without the wake word | press 🎤 **Talk** on the bot's card |
| See every command | `.help` |
| Control the TV (JessyOS; the bot's owner only, address in the Assistant tab) | `.jessyos pair` once (type the code the TV shows), then "put on ESPN", "play The Office S3E10 with Spanish subtitles", "next episode", "who's in this?", "go down two and press OK" |

- **Knowledge base**: in the app's **Knowledge** tab, make a file and start each topic with a heading like
  `# Refund policy`. The assistant answers from it and names the file. Changes work right away.
- **Voice**: optional ElevenLabs voices and speech recognition (paste the key under **Keys & accounts**). The free
  offline voices work without it, and take over if ElevenLabs fails.
- **Stream view**: the **📺 Stream view** button opens a window to screen-share. Turn on "Also share sound" in Discord.

## Safety

- In a voice channel, only people in that channel can control the bot.
- Catch-up only reads channels the person asking can read. Reminders never ping @everyone or roles.
- Text from websites and other people's messages can't make it delete, stop or cancel anything.
- It only opens public internet addresses, never your computer or home network.
- Logs leave out what people say (set `BOT_LOG_TRANSCRIPTS=1` to include it while debugging).

## For developers: run from source

Needs Python 3.10+, ffmpeg and Node.js.

- **Mac**: install [Homebrew](https://brew.sh), then run `bash setup-mac.sh` in this folder once. Open
  **Discord AI Assistant** from Launchpad, or double-click `Discord AI Assistant.command`. If you move the folder,
  run `bash make-mac-app.sh`.
- **Windows**:
  ```
  python -m venv .venv
  .venv\Scripts\pip install -r requirements.txt
  .venv\Scripts\pythonw launcher.py
  ```
  For voice, also make `.venv-voice` with `requirements-voice.txt`, then run `python models.py` to download the
  speech models (~650 MB).

When running from source, knowledge files live in `knowledge/` in this folder. Every push to `main` builds the
downloadable apps.

**Self-checks** (no Discord needed; on Windows use `.venv\Scripts\python`): `selfcheck.py` (music),
`selfcheck_app.py` (the app), `selfcheck_ai.py` (the AI, with a fake model), `selfcheck_assistant.py` (knowledge,
catch-up, reminders), `selfcheck_security.py` (safety rules), `selfcheck_card.py` (cards and buttons),
`selfcheck_voice.py` (voice; Windows only), `selfcheck_jessyos.py` (the TV tools, with a fake JessyOS).

If YouTube playback breaks, update yt-dlp first: `pip install -U "yt-dlp[default]"`.

## License

MIT, see [LICENSE](LICENSE).
