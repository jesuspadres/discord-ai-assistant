"""Checks link parsing, YouTube lookup and real audio decoding without a Discord token."""
import bot
t = bot.expand("https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT?si=x")
assert t == ["Never Gonna Give You Up Rick Astley audio"], t
p = bot.expand("https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M")
assert len(p) > 10, p
info = bot.resolve(t[0])
url, title = info["url"], info["title"]
assert "Never Gonna" in title and "youtube.com" in url, info
assert info["duration"] and info["id"], info  # the now-playing card needs these
assert bot.resolve("https://youtu.be/dQw4w9WgXcQ")["url"].endswith("dQw4w9WgXcQ")
src = bot.audio_source(url)
frames = [src.read() for _ in range(50)]  # 50 x 20ms PCM frames = 1s of audio
src.cleanup()
assert all(len(f) == 3840 for f in frames), [len(f) for f in frames]
print("OK:", title, "| spotify playlist tracks:", len(p), "| decoded 1s of audio")
