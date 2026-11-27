"""Builds the downloadable app for the OS it runs on: dist/Discord-AI-Assistant-mac-arm64.zip or
dist/Discord-AI-Assistant-windows-x64.zip. Run by .github/workflows/build.yml on every push to main.
Needs: uv (with `uv python install 3.12` done), node + npm, git, and imageio-ffmpeg in the Python running this.

Inside the app: Electron (renamed "Discord AI Assistant") whose resources/app/index.js starts stage-shell/main.js from
resources/assistant: the project files, both bot environments (.venv, .venv-voice: a standalone Python each),
bin/ with ffmpeg, node and (Mac) libopus, and models/ with the speech models. Settings and knowledge files go to
~/Documents/Discord AI Assistant."""
import glob, io, json, os, platform, plistlib, shutil, stat, subprocess, sys, tarfile, urllib.request, zipfile

import imageio_ffmpeg

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # the project's models.py

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WIN, MAC = sys.platform == "win32", sys.platform == "darwin"
ELECTRON_VERSION = "44.11.3"  # same as setup-mac.sh
NAME = "Discord AI Assistant"
BUILD, DIST = os.path.join(ROOT, "build"), os.path.join(ROOT, "dist")
INDEX_JS = """const path = require("path"), os = require("os"), fs = require("fs"), { app } = require("electron");
const home = path.join(__dirname, "..", "assistant");
// the app was called "Discord Assistant": keep its browser profile (YouTube session) and move its data folder over
app.setPath("userData", path.join(app.getPath("appData"), "Discord Assistant"));
const data = path.join(os.homedir(), "Documents", "Discord AI Assistant"), old = path.join(os.homedir(), "Documents", "Discord Assistant");
try { if (fs.existsSync(old) && !fs.existsSync(data)) fs.renameSync(old, data); } catch {}  // else: a fresh folder
Object.assign(process.env, { ASSISTANT_HOME: home, ASSISTANT_ELECTRON: process.execPath, PYTHONDONTWRITEBYTECODE: "1",
  ASSISTANT_DATA: data });  // the app's own folder is read-only
require(path.join(home, "stage-shell", "main.js"));
"""


def run(*cmd, **kw):
    print("+", " ".join(cmd), flush=True)
    subprocess.run(cmd, check=True, **kw)


def standalone_python() -> str:
    """The folder of the uv-installed standalone Python 3.12 (relocatable, unlike the runner's own)."""
    base = subprocess.run(["uv", "python", "dir"], check=True, capture_output=True, text=True).stdout.strip()
    found = [d for d in glob.glob(os.path.join(base, "cpython-3.12*")) if "freethreaded" not in d]
    assert found, f"no standalone Python 3.12 in {base}: run `uv python install 3.12` first"
    return sorted(found)[-1]


def python_env(dest: str, requirements: str):
    """A standalone Python copied to where launcher.py looks (.venv/bin/python, .venv\\Scripts\\python.exe),
    with the requirements installed straight into it."""
    home = os.path.join(dest, "Scripts") if WIN else dest
    shutil.copytree(standalone_python(), home, symlinks=True)
    for tests in glob.glob(os.path.join(home, "**", "test"), recursive=True):  # Python's own test suite: 100+ MB
        if os.path.isfile(os.path.join(tests, "regrtest.py")):
            shutil.rmtree(tests)
    for marker in glob.glob(os.path.join(home, "**", "EXTERNALLY-MANAGED"), recursive=True):
        os.remove(marker)  # it's ours to install into
    py = os.path.join(home, "python.exe") if WIN else os.path.join(home, "bin", "python")
    if not WIN and not os.path.exists(py):
        os.symlink("python3", py)
    run(py, "-m", "pip", "install", "-q", "--no-warn-script-location", "-r", os.path.join(ROOT, requirements))
    return py


def electron() -> str:
    tmp = os.path.join(BUILD, "electron-npm")
    run("npm", "install", "--prefix", tmp, "--no-fund", "--no-audit", f"electron@{ELECTRON_VERSION}", shell=WIN)
    dist = os.path.join(tmp, "node_modules", "electron", "dist")
    if not (os.path.isdir(dist) and os.listdir(dist)):  # newer packages don't fetch the browser on install
        run("node", os.path.join(tmp, "node_modules", "electron", "install.js"))
    return dist


def official_node(bin_dir: str):
    """nodejs.org's own single-file node (a package manager's one needs its libraries), same version as ours."""
    v = subprocess.run(["node", "-p", "process.version"], check=True, capture_output=True, text=True,
                       shell=WIN).stdout.strip()
    name = f"node-{v}-win-x64" if WIN else f"node-{v}-darwin-{'arm64' if platform.machine() == 'arm64' else 'x64'}"
    url = f"https://nodejs.org/dist/{v}/{name}.{'zip' if WIN else 'tar.gz'}"
    print("+ download", url, flush=True)
    with urllib.request.urlopen(url) as r:
        data = io.BytesIO(r.read())
    if WIN:
        with zipfile.ZipFile(data) as z, open(os.path.join(bin_dir, "node.exe"), "wb") as f:
            f.write(z.read(f"{name}/node.exe"))
    else:
        with tarfile.open(fileobj=data) as t, open(os.path.join(bin_dir, "node"), "wb") as f:
            f.write(t.extractfile(f"{name}/bin/node").read())
        os.chmod(os.path.join(bin_dir, "node"), 0o755)


def main():
    shutil.rmtree(BUILD, ignore_errors=True)
    os.makedirs(BUILD)
    os.makedirs(DIST, exist_ok=True)
    dist = electron()
    if MAC:
        app = os.path.join(BUILD, f"{NAME}.app")
        shutil.copytree(os.path.join(dist, "Electron.app"), app, symlinks=True)
        resources = os.path.join(app, "Contents", "Resources")
        with open(os.path.join(app, "Contents", "Info.plist"), "rb") as f:
            info = plistlib.load(f)
        info.update(CFBundleName=NAME, CFBundleDisplayName=NAME, CFBundleIdentifier="local.discord-assistant")
        with open(os.path.join(app, "Contents", "Info.plist"), "wb") as f:
            plistlib.dump(info, f)
    else:
        app = os.path.join(BUILD, NAME)
        shutil.copytree(dist, app)
        os.rename(os.path.join(app, "electron.exe"), os.path.join(app, f"{NAME}.exe"))
        resources = os.path.join(app, "resources")

    os.makedirs(os.path.join(resources, "app"))
    with open(os.path.join(resources, "app", "package.json"), "w") as f:
        json.dump({"name": "discord-assistant", "productName": NAME, "main": "index.js"}, f)
    with open(os.path.join(resources, "app", "index.js"), "w") as f:
        f.write(INDEX_JS)

    home = os.path.join(resources, "assistant")
    files = subprocess.run(["git", "ls-files"], cwd=ROOT, check=True, capture_output=True, text=True).stdout.split("\n")
    for rel in filter(None, files):
        if rel.split("/")[0] in (".github", "packaging"):
            continue
        os.makedirs(os.path.dirname(dest := os.path.join(home, rel)), exist_ok=True)
        shutil.copy2(os.path.join(ROOT, rel), dest)

    bin_dir = os.path.join(home, "bin")  # launcher.py puts this first on PATH
    os.makedirs(bin_dir)
    shutil.copy2(imageio_ffmpeg.get_ffmpeg_exe(), ffmpeg := os.path.join(bin_dir, "ffmpeg.exe" if WIN else "ffmpeg"))
    os.chmod(ffmpeg, os.stat(ffmpeg).st_mode | stat.S_IEXEC)
    official_node(bin_dir)
    if MAC:  # Discord voice needs it (Windows: discord ships it); only needs the system's own libraries
        run("brew", "install", "opus")
        shutil.copy2(os.path.realpath("/opt/homebrew/lib/libopus.dylib"), os.path.join(bin_dir, "libopus.dylib"))

    import models  # the speech models go inside: nothing to download on first start
    models.download(dest=os.path.join(home, "models"))
    music = python_env(os.path.join(home, ".venv"), "requirements.txt")
    voice = python_env(os.path.join(home, ".venv-voice"), "requirements-voice.txt")
    # smoke test: both environments load what the bots need, from inside the app
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}  # nothing new inside the app after this
    run(music, "-c", "import discord, yt_dlp, piper, keyring, numpy, ddgs, launcher, bot", cwd=home, env=env)
    run(voice, "-c", "import discord, sherpa_onnx, piper, shazamio, keyring, numpy", cwd=home, env=env)
    voice_ok = "import bot, discord, os; assert os.name == 'nt' or discord.opus.is_loaded(), 'no libopus'"
    for py in (music, voice):  # can it play in a voice channel: Opus loads
        run(py, "-c", voice_ok, cwd=home, env={**env, "PATH": bin_dir + os.pathsep + os.environ["PATH"]})
    run(os.path.join(bin_dir, "ffmpeg"), "-version", stdout=subprocess.DEVNULL)
    run(os.path.join(bin_dir, "node"), "--version")

    if MAC:
        run("codesign", "--force", "--deep", "--sign", "-", app)  # renamed bundle: sign again (ad hoc)
        out = os.path.join(DIST, "Discord-AI-Assistant-mac-arm64.zip")
        run("ditto", "-c", "-k", "--sequesterRsrc", "--keepParent", app, out)  # keeps the bundle's symlinks
    else:
        longest = max((os.path.join(dp, f) for dp, _, fs in os.walk(app) for f in fs), key=len)
        print(f"longest path inside: {len(os.path.relpath(longest, BUILD))} chars", flush=True)
        out = shutil.make_archive(os.path.join(DIST, "Discord-AI-Assistant-windows-x64"), "zip", BUILD, NAME)
    print("built", out, f"{os.path.getsize(out) / 1e6:.0f} MB")


if __name__ == "__main__":
    main()
