"""The speech models (speech recognition, wake word, speech detector, Piper voices): ~650 MB in
~/.cache/discord-music-bot/models. setup-mac.sh runs this; the downloaded app fetches them on first start.
Run: python models.py"""
import os, shutil, tarfile, urllib.request

MODELS = os.path.expanduser("~/.cache/discord-music-bot/models")  # bot_voice.py and tts.py read them from here
REL = "https://github.com/k2-fsa/sherpa-onnx/releases/download"
ARCHIVES = ["asr-models/sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8",
            "kws-models/sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01",
            "tts-models/vits-piper-es_MX-ald-medium", "tts-models/vits-piper-es_MX-claude-high",
            "tts-models/vits-piper-en_US-hfc_male-medium", "tts-models/vits-piper-en_US-hfc_female-medium",
            "tts-models/vits-piper-en_GB-alan-medium"]
VAD = "silero_vad.onnx"  # a single file, not an archive


def missing() -> list[str]:
    todo = [a for a in ARCHIVES if not os.path.isdir(os.path.join(MODELS, os.path.basename(a)))]
    return todo + ([VAD] if not os.path.isfile(os.path.join(MODELS, VAD)) else [])


def download(progress=print):
    os.makedirs(MODELS, exist_ok=True)
    todo = missing()
    for i, m in enumerate(todo, 1):
        progress(f"Downloading the voice models ({i} of {len(todo)})…")
        if m == VAD:
            urllib.request.urlretrieve(f"{REL}/asr-models/{VAD}", os.path.join(MODELS, VAD + ".part"))
            os.replace(os.path.join(MODELS, VAD + ".part"), os.path.join(MODELS, VAD))
            continue
        name, part = os.path.basename(m), os.path.join(MODELS, ".part")
        shutil.rmtree(part, ignore_errors=True)  # left over from a download that was cut off
        with urllib.request.urlopen(f"{REL}/{m}.tar.bz2") as r, tarfile.open(fileobj=r, mode="r|bz2") as tar:
            tar.extractall(part, filter="data")  # "data": no paths outside the folder, no links out
        os.replace(os.path.join(part, name), os.path.join(MODELS, name))  # only a finished one counts as there
        os.rmdir(part)


if __name__ == "__main__":
    download()
    print("Voice models: all there.")
