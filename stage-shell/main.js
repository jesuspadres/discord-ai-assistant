// The app's own windows: the control app (launcher.py serving http://127.0.0.1:8765/) and the Stream view (/stage).
// Stream view in its own Electron window. Videos the AI puts up play on the real youtube.com watch page
// (laid over the video area, showing only the player), so even videos whose owners block embedding play
// in full quality. Started by the app (launcher.py): electron.exe stage-shell http://127.0.0.1:8765/stage
const { app, BrowserWindow, WebContentsView, ipcMain, safeStorage, session, shell } = require("electron");
const fs = require("fs"), path = require("path");

// Discord AI Assistant.app (make-mac-app.sh, or the downloaded app: packaging/build.py) runs this with ASSISTANT_HOME set
// and no address: it is the app
const HOME = process.env.ASSISTANT_HOME;
const url = process.argv.find(a => /^http:\/\/127\.0\.0\.1:\d+\//.test(a)) ||
  (HOME ? "http://127.0.0.1:8765/" : "http://127.0.0.1:8765/stage");
const appOrigin = new URL(url).origin;
const isApp = new URL(url).pathname === "/";  // the control app rather than the Stream view
// --signin=youtube: started by the app's "Sign in" button; signs in, saves the login, quits (no window of its own)
const signinSite = (process.argv.find(a => a.startsWith("--signin=")) || "").slice(9);
if (signinSite) app.setPath("userData", app.getPath("userData") + "-signin");  // never shares the Stream view's profile
else if (isApp) {  // its own profile, so it can run beside the Stream view without the two fighting over one
  app.setName("Discord AI Assistant");  // the name only: userData stays where it was
  app.setPath("userData", app.getPath("userData") + "-app");
}
app.commandLine.appendSwitch("autoplay-policy", "no-user-gesture-required");  // AI-picked videos start with sound
// keep drawing while another app covers the window: Chromium stops painting windows Windows says are hidden,
// and Discord's screen share then shows black
app.commandLine.appendSwitch("disable-features", "CalculateNativeWinOcclusion");
app.commandLine.appendSwitch("disable-renderer-backgrounding");
app.commandLine.appendSwitch("disable-background-timer-throttling");
app.commandLine.appendSwitch("disable-backgrounding-occluded-windows");

// YouTube gets its own saved session, so signing in (e.g. YouTube Premium: no ads) is remembered.
// Google refuses sign-in from browsers that say "Electron", so this session presents itself as plain Chrome.
const YT_PARTITION = "persist:youtube";
const chromeUA = () => app.userAgentFallback.replace(/\s(Electron|music-bot-stream-view)\/\S+/g, "");

// only the player: no YouTube header, comments or suggestions
const PLAYER_ONLY = `
  html, body, ytd-app { background: #000 !important; overflow: hidden !important; }
  #masthead-container, #secondary, #below, #chat, ytd-comments, tp-yt-app-drawer, ytd-mini-guide-renderer,
  #related, ytd-watch-metadata, .ytp-pause-overlay, .ytp-endscreen-content { display: none !important; }
  #movie_player, #movie_player.html5-video-player, #player-container-outer, #player-container-inner,
  #player-container, ytd-player, #ytd-player, #container.ytd-player {
    position: fixed !important; inset: 0 !important; width: 100vw !important; height: 100vh !important;
    max-width: none !important; max-height: none !important; margin: 0 !important; padding: 0 !important;
    z-index: 2147483647 !important; }
  .html5-video-container, video.html5-main-video {
    width: 100vw !important; height: 100vh !important; left: 0 !important; top: 0 !important;
    object-fit: contain !important; }`;

let win, video = null, watcher = null;

function closeVideo() {
  clearInterval(watcher);
  if (video) {
    win.contentView.removeChildView(video);
    video.webContents.close();
    video = null;
  }
}

ipcMain.handle("video:show", (_e, { id, rect }) => {
  if (!/^[\w-]{11}$/.test(id || "")) return;
  closeVideo();
  video = new WebContentsView({ webPreferences: { partition: YT_PARTITION, backgroundThrottling: false } });  // no preload, no node: just YouTube
  win.contentView.addChildView(video);
  video.setBounds(rect);
  const wc = video.webContents;
  wc.setWindowOpenHandler(() => ({ action: "deny" }));
  wc.on("dom-ready", () => wc.insertCSS(PLAYER_ONLY));
  // YouTube's own fullscreen button: fill the window, then go back to the video area (not stay big and crop)
  wc.on("enter-html-full-screen", () => { const b = win.getContentBounds(); video.setBounds({ x: 0, y: 0, width: b.width, height: b.height }); });
  wc.on("leave-html-full-screen", () => setTimeout(() => win.webContents.send("video:refit"), 150));
  wc.loadURL(`https://www.youtube.com/watch?v=${id}`).catch(() => {});  // YouTube redirects once; that's fine
  watcher = setInterval(async () => {  // tell the page when the video (not an ad) has finished
    if (!video) return;
    const ended = await wc.executeJavaScript(
      "(() => { const v = document.querySelector('video.html5-main-video');" +
      " return !!(v && v.ended && !document.querySelector('.ad-showing')); })()").catch(() => false);
    if (ended) {
      closeVideo();
      win.webContents.send("video:ended");
    }
  }, 1500);
});
// any other link the bot opens (TikTok, Twitch, a news page...): the real site, in its own saved session
ipcMain.handle("site:show", (_e, { url: to, rect }) => {
  if (!/^https?:\/\//.test(to || "")) return;
  closeVideo();
  video = new WebContentsView({ webPreferences: { partition: "persist:web", backgroundThrottling: false } });  // no preload, no node
  win.contentView.addChildView(video);
  video.setBounds(rect);
  const wc = video.webContents;
  wc.setWindowOpenHandler(({ url: next }) => { if (/^https?:/.test(next)) wc.loadURL(next); return { action: "deny" }; });
  wc.on("enter-html-full-screen", () => { const b = win.getContentBounds(); video.setBounds({ x: 0, y: 0, width: b.width, height: b.height }); });
  wc.on("leave-html-full-screen", () => setTimeout(() => win.webContents.send("video:refit"), 150));
  wc.loadURL(to).catch(() => {});
});

// seek / volume from Discord (".seek 1:23", "adelántale 30"): YouTube's player API when there, else the page's <video>
ipcMain.handle("video:cmd", (_e, c) => {
  if (!video || !c) return;
  const num = x => (x !== null && x !== undefined && Number.isFinite(+x) ? +x : null);
  const seek = num(c.seek), by = num(c.by), vol = num(c.volume);
  let js = "";
  if (c.play === true || c.play === false)  // pause / resume from the app
    js = c.play ? "if (p && p.playVideo) p.playVideo(); else v.play();" : "if (p && p.pauseVideo) p.pauseVideo(); else v.pause();";
  else if (seek !== null || by !== null)
    js = `const t = ${seek !== null ? seek : `Math.max(0, (p && p.getCurrentTime ? p.getCurrentTime() : v.currentTime) + ${by})`};
          if (p && p.seekTo) p.seekTo(t, true); else v.currentTime = t;`;
  else if (vol !== null)
    js = `const x = ${Math.max(0, Math.min(100, vol))};
          if (p && p.setVolume) { p.unMute(); p.setVolume(x); } else { v.muted = false; v.volume = x / 100; }`;
  if (js) video.webContents.executeJavaScript(`(() => { const p = document.getElementById("movie_player");
    const v = document.querySelector("video.html5-main-video") || document.querySelector("video");
    if (!p && !v) return; ${js} })()`).catch(() => {});
});
ipcMain.handle("video:bounds", (_e, rect) => { if (video) video.setBounds(rect); });
ipcMain.handle("video:state", async () => video && video.webContents.executeJavaScript(  // where the video is, for the app
  `(() => { const v = document.querySelector("video.html5-main-video") || document.querySelector("video");
    return v && Number.isFinite(v.duration) ? { t: v.currentTime, d: v.duration, paused: v.paused } : null; })()`).catch(() => null));
ipcMain.handle("video:hide", () => closeVideo());

// Sign-ins (the app's Keys & accounts page). Google refuses sign-in inside app windows ("this browser may not be
// secure"), so the person signs in in a real Edge / Chrome window with its own separate profile. Once YouTube shows
// them signed in, the YouTube/Google login cookies are saved to LOGIN_FILE, encrypted with the system keychain
// (safeStorage), and that window is closed. The Stream view loads the file, and forgets the login when it's deleted.
const EDGE = ["C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe",
              "C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe",
              "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
              "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"].find(p => fs.existsSync(p));
const CACHE = path.join(require("os").homedir(), ".cache", "discord-music-bot");
const SIGNIN_PROFILE = path.join(CACHE, "youtube-signin");
const LOGIN_FILE = path.join(CACHE, "signins", "youtube.bin");  // launcher.py checks / deletes it

// Edge's DevTools over --remote-debugging-pipe: no network port, only this process can talk to it.
// Messages are JSON ending in \0, written to Edge's fd 3 and read from its fd 4.
function devtools(edge) {
  let buf = "", n = 0;
  const waiting = new Map();
  edge.stdio[4].on("data", d => {
    buf += d;
    for (let i; (i = buf.indexOf("\0")) >= 0; buf = buf.slice(i + 1)) {
      const m = JSON.parse(buf.slice(0, i)), w = waiting.get(m.id);
      if (w) { waiting.delete(m.id); m.error ? w.reject(m.error) : w.resolve(m.result); }
    }
  });
  return (method, params = {}) => new Promise((resolve, reject) => {
    if (edge.exitCode !== null) return reject(new Error("Edge closed"));
    const id = ++n;
    waiting.set(id, { resolve, reject });
    edge.stdio[3].write(JSON.stringify({ id, method, params }) + "\0");
  });
}

const LOGIN_DOMAINS = /(^|\.)(youtube|google)\.com$/;
function saveLogin(cookies) {
  fs.mkdirSync(path.dirname(LOGIN_FILE), { recursive: true, mode: 0o700 });
  fs.writeFileSync(LOGIN_FILE, safeStorage.encryptString(JSON.stringify(cookies.filter(c => LOGIN_DOMAINS.test(c.domain)))),
                   { mode: 0o600 });
}
function readLogin() {
  try { return JSON.parse(safeStorage.decryptString(fs.readFileSync(LOGIN_FILE))); } catch { return null; }
}
async function copyLogin(cookies) {  // into the Stream view's YouTube session
  const s = session.fromPartition(YT_PARTITION);
  const sameSite = { Strict: "strict", Lax: "lax", None: "no_restriction" };
  for (const c of cookies.filter(c => LOGIN_DOMAINS.test(c.domain))) {
    await s.cookies.set({
      url: `https://${c.domain.replace(/^\./, "")}${c.path || "/"}`, name: c.name, value: c.value,
      domain: c.domain.startsWith(".") ? c.domain : undefined, path: c.path, secure: c.secure, httpOnly: c.httpOnly,
      expirationDate: c.expires > 0 ? c.expires : undefined, sameSite: sameSite[c.sameSite] || "unspecified",
    }).catch(() => {});  // a cookie Electron won't take isn't worth failing the whole sign-in over
  }
}

// Google also refuses a browser under DevTools control, so the sign-in window is a plain one. Once the login is on
// disk, that window is closed and the same profile is opened again, hidden and with DevTools, only to read the cookies.
const sleep = ms => new Promise(r => setTimeout(r, ms));
const browser = (args, stdio) => require("child_process").spawn(EDGE,
  [`--user-data-dir=${SIGNIN_PROFILE}`, "--no-first-run", ...args], { stdio });
const exited = p => p.exitCode !== null ? Promise.resolve() : Promise.race([new Promise(r => p.once("exit", r)), sleep(5000)]);
const signedIn = cookies => cookies.some(c => c.name === "SAPISID" && /youtube\.com$/.test(c.domain));

function loginOnDisk() {  // shortcut: a byte search of the cookie database (names and sites aren't encrypted)
  return ["Default/Network/Cookies", "Default/Cookies"].some(f => {
    try {
      const db = fs.readFileSync(path.join(SIGNIN_PROFILE, f));
      return db.includes("SAPISID") && db.includes(".youtube.com");
    } catch { return false; }
  });
}

async function readCookies() {
  const edge = browser(["--headless=new", "--remote-debugging-pipe", "about:blank"], ["ignore", "ignore", "ignore", "pipe", "pipe"]);
  const cdp = devtools(edge);
  try {
    for (let i = 0; i < 20 && edge.exitCode === null; i++) {
      const r = await cdp("Storage.getCookies").catch(() => null);
      if (r) return r.cookies;
      await sleep(500);
    }
    return [];
  } finally {
    await cdp("Browser.close").catch(() => {});
    if (edge.exitCode === null) edge.kill();
    await exited(edge);
  }
}

async function signIn() {
  if (!EDGE) return;
  const url = "https://accounts.google.com/ServiceLogin?service=youtube&continue=" + encodeURIComponent("https://www.youtube.com/");
  for (let attempt = 0; attempt < 3; attempt++) {
    if (loginOnDisk()) {  // signed in (now, or in an earlier try): copy it over
      const cookies = await readCookies();
      if (signedIn(cookies)) return saveLogin(cookies);
    }
    const win = browser(["--new-window", url], "ignore");
    // up to 10 minutes; Chrome writes new cookies to disk within about 30 s of signing in
    for (let i = 0; i < 300 && win.exitCode === null && !loginOnDisk(); i++) await sleep(2000);
    if (win.exitCode === null) win.kill();
    await exited(win);  // the profile is locked until it has quit
    if (!loginOnDisk()) return;  // closed without signing in, or out of time
  }
}

// the Stream view follows LOGIN_FILE: signed in from the app -> use it; signed out (file deleted) -> forget it
async function followLogin() {
  const s = session.fromPartition(YT_PARTITION);
  const had = await s.cookies.get({ domain: ".youtube.com", name: "SAPISID" });
  if (!fs.existsSync(LOGIN_FILE) && had.length && !fs.existsSync(path.dirname(LOGIN_FILE)))
    saveLogin((await s.cookies.get({})).map(c => ({ ...c, expires: c.expirationDate,  // Electron's shape -> Chrome's
      sameSite: { strict: "Strict", lax: "Lax", no_restriction: "None" }[c.sameSite] })));  // signed in here before: keep it
  const apply = async () => {
    const login = readLogin();
    if (login) return copyLogin(login);
    for (const c of await s.cookies.get({}))
      if (LOGIN_DOMAINS.test(c.domain))
        await s.cookies.remove(`https://${c.domain.replace(/^\./, "")}${c.path || "/"}`, c.name).catch(() => {});
  };
  await apply();
  fs.watchFile(LOGIN_FILE, { interval: 2000 }, () => apply());
}

// live websites (site:show) must never reach your PC or home network: block local addresses up front, and if a
// site's name turns out to point at one (DNS rebinding), blank the view
function isLocal(h) {  // a host name or IP address on this PC / the home network
  h = (h || "").replace(/^\[|\]$/g, "").toLowerCase();
  if (h.includes(":")) return /^(::1?$|f[cd]|fe[89ab]|::ffff:)/.test(h);  // IPv6 loopback, private, link-local, v4-mapped
  return /^(127\.|10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|169\.254\.|100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.|0\.)/.test(h)
    || h === "localhost" || /\.(local|localhost|internal|lan|home|arpa)$/.test(h);
}
function guardWeb(partition = "persist:web") {
  const web = session.fromPartition(partition);
  web.webRequest.onBeforeRequest((d, done) => {
    let host = "";
    try { host = new URL(d.url).hostname; } catch {}
    // any scheme (WebSockets too) to a local address, and anything that isn't a normal web resource
    done({ cancel: isLocal(host) || !/^(https?|wss?|data|blob|about):/.test(d.url) });
  });
  web.webRequest.onResponseStarted(d => {
    if (d.ip && isLocal(d.ip) && video && video.webContents.id === d.webContentsId)
      video.webContents.loadURL("about:blank").catch(() => {});
  });
}

// --render=<url>: the bot's read_webpage for pages that build their text with JavaScript (listings, scores, shops).
// Loads it in a hidden window behind the same local-address guard, prints {title, text} as JSON, quits. No window
// is shown and nothing is kept (an in-memory session).
const renderUrl = (process.argv.find(a => a.startsWith("--render=")) || "").slice(9);

function render(to) {
  if (process.platform === "darwin") app.dock.hide();
  const partition = "render";  // no "persist:": forgotten on quit
  const s = session.fromPartition(partition);
  s.setUserAgent(chromeUA());  // sites serve "Electron" a stripped page or nothing
  guardWeb(partition);
  let reachedLocal = false;  // a name that pointed at this PC or the home network (DNS rebinding): send nothing back
  s.webRequest.onResponseStarted(d => { if (d.ip && isLocal(d.ip)) reachedLocal = true; });
  const w = new BrowserWindow({ show: false, width: 1280, height: 2000,
                                webPreferences: { partition, sandbox: true, backgroundThrottling: false } });
  w.webContents.setAudioMuted(true);
  w.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
  const done = out => { process.stdout.write(JSON.stringify(out) + "\n"); app.exit(0); };
  setTimeout(() => done({ error: "the page took too long" }), 25000);
  w.webContents.once("did-finish-load", () => setTimeout(async () => {  // give its scripts a moment to fill it in
    const page = await w.webContents.executeJavaScript(
      "({ title: document.title, text: (document.body && document.body.innerText) || '' })").catch(e => ({ error: String(e) }));
    done(reachedLocal ? { error: "that page reached a local address" } : page);
  }, 4000));
  w.loadURL(to).catch(e => done({ error: String(e.message || e) }));
}

app.whenReady().then(() => {
  if (renderUrl) return /^https?:\/\//.test(renderUrl) ? render(renderUrl) : app.exit(1);
  if (signinSite) return signinSite === "youtube" ? signIn().finally(() => app.quit()) : app.exit(1);
  if (isApp) return HOME ? startApp() : openApp();
  // one Stream view: opening it again brings the open one to the front instead of starting another
  if (!app.requestSingleInstanceLock()) return app.quit();
  app.on("second-instance", () => {
    if (!win) return;
    if (win.isMinimized()) win.restore();
    win.show(); win.focus();
    if (process.platform === "darwin") app.focus({ steal: true });
  });
  session.fromPartition(YT_PARTITION).setUserAgent(chromeUA());
  followLogin();
  guardWeb();
  win = new BrowserWindow({
    width: 1600, height: 900, title: "Stream view", backgroundColor: "#120C2E", autoHideMenuBar: true,
    webPreferences: { preload: path.join(__dirname, "preload.js"), contextIsolation: true, sandbox: true,
                      backgroundThrottling: false },
  });
  // the window only ever shows the app's own page; anything else opens in the normal browser
  win.webContents.on("will-navigate", (e, to) => {
    if (new URL(to).origin !== appOrigin) { e.preventDefault(); shell.openExternal(to); }
  });
  win.webContents.setWindowOpenHandler(({ url: to }) => {
    if (/^https?:/.test(to)) shell.openExternal(to);
    return { action: "deny" };
  });
  win.loadURL(url);
  for (const ev of ["resize", "maximize", "unmaximize", "leave-full-screen"])  // window size changed: re-place the video
    win.on(ev, () => win.webContents.send("video:refit"));
});
app.on("window-all-closed", () => app.quit());

// opened as Discord AI Assistant.app: start the app's Python side if it isn't running (it serves the page and runs the
// bot), wait for it, then show the window. Clicking the Dock icon later just shows the window again.
const answers = () => new Promise(ok => require("http").get(url, r => { r.resume(); ok(true); }).on("error", () => ok(false)));
async function startApp() {
  if (!(await answers())) {
    const logs = path.join(require("os").homedir(), ".cache", "discord-music-bot", "logs");
    fs.mkdirSync(logs, { recursive: true });
    const log = fs.openSync(path.join(logs, "app.log"), "a");
    const py = process.platform === "win32" ? path.join(HOME, ".venv", "Scripts", "pythonw.exe")  // no console window
                                            : path.join(HOME, ".venv", "bin", "python");
    require("child_process").spawn(py, ["launcher.py", "--serve-only"],
      { cwd: HOME, detached: true, windowsHide: true, stdio: ["ignore", log, log] }).unref();
    for (let i = 0; i < 100 && !(await answers()); i++) await new Promise(r => setTimeout(r, 200));
  }
  openApp();
}
app.on("activate", () => { if (isApp && !BrowserWindow.getAllWindows().length) openApp(); });

// the control app: just the app's page, in a real window (no browser tab, never slowed down in the background)
function openApp() {
  const w = new BrowserWindow({
    width: 1200, height: 840, minWidth: 420, minHeight: 500, title: "Discord AI Assistant", backgroundColor: "#1C1442",
    autoHideMenuBar: true, webPreferences: { contextIsolation: true, sandbox: true, backgroundThrottling: false },
  });
  // only ever the app's own page; links (a song, a source) open in the normal browser
  w.webContents.on("will-navigate", (e, to) => {
    if (new URL(to).origin !== appOrigin) { e.preventDefault(); shell.openExternal(to); }
  });
  w.webContents.setWindowOpenHandler(({ url: to }) => {
    if (/^https?:/.test(to)) shell.openExternal(to);
    return { action: "deny" };
  });
  w.loadURL(url);
}

// selfcheck: STREAM_VIEW_SELFTEST=<file> makes the window report what the YouTube view is doing, then quit
if (process.env.STREAM_VIEW_SELFTEST) setTimeout(async () => {
  const state = video && await video.webContents.executeJavaScript(
    "(() => { const v = document.querySelector('video.html5-main-video'); return v && { t: Math.round(v.currentTime)," +
    " playing: !v.paused, ad: !!document.querySelector('.ad-showing'), width: v.videoWidth }; })()").catch(e => String(e));
  const ua = video && video.webContents.getUserAgent();
  fs.writeFileSync(process.env.STREAM_VIEW_SELFTEST, JSON.stringify({
    youtubeView: !!video, bounds: video && video.getBounds(), state,
    savedSession: !!(video && video.webContents.session.storagePath),
    looksLikeChrome: !!ua && !/Electron/.test(ua) && /Chrome\//.test(ua) }));
  app.quit();
}, 30000);
