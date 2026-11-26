# About the assistant
Replace or add files in this folder with your own business information (FAQ, policies, prices, hours, onboarding,
procedures). Any `.md` or `.txt` file works; each heading is one searchable section. Changes apply right away.

## What can the assistant do?
- Answer questions from this knowledge base, citing the file it used.
- Catch you up on a channel: "what did I miss in #general?" gives decisions, open questions and action items.
- Reminders: "remind us Friday at 3pm to send the invoices". They survive restarts.
- Meeting notes: `.notes` in a voice channel transcribes everyone; `.notes stop` posts a summary, decisions,
  action items and the full transcript.
- Search the web, news and Wikipedia, and show pictures, videos and web pages on the shared Stream view.
- Play music in the voice channel: songs, playlists, Spotify links, and "something for a rainy night".
- Everything works by text (@mention or `.ai`) or by voice after the wake word.

## Privacy and recording
The wake word is always heard on the bot's own computer. Speech recognition does too by default, and then audio is
never sent anywhere; if the owner picks ElevenLabs for speech recognition in the app, what people say to the bot (and
meeting audio) is sent to ElevenLabs to be transcribed, and the bot says so when meeting notes start. Audio is never
saved. Meeting notes keep
only the text, and only while `.notes` is on; the bot announces in text and out loud when it starts. To write
summaries and answers, the text (transcript, channel messages, questions) goes to the AI provider set in the app.
Logs don't contain what people say or type. Channel catch-up only reads channels the person asking is allowed to read.

## Who can control it?
While the bot is in a voice channel, only people in that channel can change the music or start meeting notes.
Questions, catch-up, the knowledge base and reminders work for everyone. Reminders can be cancelled by the person who
set them or by a moderator (Manage Messages).
