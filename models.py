"""The speech models (speech recognition, wake word, speech detector, Piper voices): ~650 MB in
~/.cache/discord-music-bot/models. setup-mac.sh runs this. The downloaded app carries them (models/ next to this
file): on first start they're linked (Mac) or copied (Windows) into place instead of downloaded.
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
BUNDLED = os.path.join(os.path.dirname(os.path.abspath(__file__)), "models")  # in the downloaded app


def missing(dest=MODELS) -> list[str]:
    todo = [a for a in ARCHIVES if not os.path.isdir(os.path.join(dest, os.path.basename(a)))]
    return todo + ([VAD] if not os.path.isfile(os.path.join(dest, VAD)) else [])  # a broken link counts as missing


def download(progress=print, dest=MODELS):
    os.makedirs(dest, exist_ok=True)
    todo = missing(dest)
    for i, m in enumerate(todo, 1):
        name = os.path.basename(m)
        target, src = os.path.join(dest, name), os.path.join(BUNDLED, name)
        if os.path.lexists(target):
            os.remove(target)  # a link to where the app used to be (moved, or run from Downloads once)
        if os.path.exists(src) and os.path.realpath(src) != os.path.realpath(target):
            progress("Setting up the voice models…")
            if os.name != "nt":
                os.symlink(src, target)  # instant, no second copy
                continue
            shutil.rmtree(target + ".part", ignore_errors=True)  # Windows: links need admin rights, so copy
            (shutil.copytree if os.path.isdir(src) else shutil.copy2)(src, target + ".part")
            os.replace(target + ".part", target)  # only a finished copy counts as there
            continue
        progress(f"Downloading the voice models ({i} of {len(todo)})…")
        if m == VAD:
            urllib.request.urlretrieve(f"{REL}/asr-models/{VAD}", target + ".part")
            os.replace(target + ".part", target)
            continue
        part = os.path.join(dest, ".part")
        shutil.rmtree(part, ignore_errors=True)  # left over from a download that was cut off
        with urllib.request.urlopen(f"{REL}/{m}.tar.bz2") as r, tarfile.open(fileobj=r, mode="r|bz2") as tar:
            tar.extractall(part, filter="data")  # "data": no paths outside the folder, no links out
        os.replace(os.path.join(part, name), target)  # only a finished one counts as there
        os.rmdir(part)


if __name__ == "__main__":
    download()
    print("Voice models: all there.")
