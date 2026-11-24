// Stream view in its own Electron window. Videos the AI puts up play on the real youtube.com watch page
// (laid over the video area, showing only the player), so even videos whose owners block embedding play
// in full quality. Started by the app (launcher.py): electron.exe stage-shell http://127.0.0.1:8765/stage
const { app, BrowserWindow, WebContentsView, ipcMain, session, shell } = require("electron");
const fs = require("fs"), path = require("path");

const url = process.argv.find(a => /^http:\/\/127\.0\.0\.1:\d+\/stage/.test(a)) || "http://127.0.0.1:8765/stage";
const appOrigin = new URL(url).origin;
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
  if (seek !== null || by !== null)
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
ipcMain.handle("video:hide", () => closeVideo());

// "Sign in to YouTube": Google refuses sign-in inside app windows ("this browser may not be secure"), so the
// person signs in in a real Edge window with its own separate profile. Once YouTube shows them signed in, its
// YouTube/Google login cookies are copied into this window's saved session and that Edge window is closed.
const EDGE = ["C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe",
              "C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe"].find(p => fs.existsSync(p));
const SIGNIN_PROFILE = path.join(require("os").homedir(), ".cache", "discord-music-bot", "youtube-signin");
const DEBUG_PORT = 9227;  // local-only, open just while the sign-in window is up
let signingIn = false;

function cdp(wsUrl, method, params = {}) {  // one Chrome DevTools Protocol call
  return new Promise((resolve, reject) => {
    const ws = new WebSocket(wsUrl);
    ws.onopen = () => ws.send(JSON.stringify({ id: 1, method, params }));
    ws.onmessage = m => { const r = JSON.parse(m.data); if (r.id === 1) { ws.close(); r.error ? reject(r.error) : resolve(r.result); } };
    ws.onerror = () => reject(new Error("devtools connection failed"));
  });
}

async function copyLogin(cookies) {
  const s = session.fromPartition(YT_PARTITION);
  const sameSite = { Strict: "strict", Lax: "lax", None: "no_restriction" };
  for (const c of cookies.filter(c => /(^|\.)(youtube|google)\.com$/.test(c.domain))) {
    await s.cookies.set({
      url: `https://${c.domain.replace(/^\./, "")}${c.path || "/"}`, name: c.name, value: c.value,
      domain: c.domain.startsWith(".") ? c.domain : undefined, path: c.path, secure: c.secure, httpOnly: c.httpOnly,
      expirationDate: c.expires > 0 ? c.expires : undefined, sameSite: sameSite[c.sameSite] || "unspecified",
    }).catch(() => {});  // a cookie Electron won't take isn't worth failing the whole sign-in over
  }
}

ipcMain.handle("youtube:signin", async () => {
  if (signingIn || !EDGE) return;
  signingIn = true;
  const edge = require("child_process").spawn(EDGE, [
    `--user-data-dir=${SIGNIN_PROFILE}`, `--remote-debugging-port=${DEBUG_PORT}`, "--remote-debugging-address=127.0.0.1",
    "--no-first-run", "--new-window",
    "https://accounts.google.com/ServiceLogin?service=youtube&continue=" + encodeURIComponent("https://www.youtube.com/")]);
  try {
    for (let i = 0; i < 300; i++) {  // up to 10 minutes to sign in
      await new Promise(r => setTimeout(r, 2000));
      let ws;
      try { ws = (await (await fetch(`http://127.0.0.1:${DEBUG_PORT}/json/version`)).json()).webSocketDebuggerUrl; }
      catch { if (edge.exitCode !== null && i > 3) break; continue; }  // Edge closed before signing in
      const { cookies } = await cdp(ws, "Storage.getCookies");
      if (cookies.some(c => c.name === "SAPISID" && /youtube\.com$/.test(c.domain))) {
        await copyLogin(cookies);
        await cdp(ws, "Browser.close").catch(() => {});
        break;
      }
    }
  } finally {
    signingIn = false;
    if (edge.exitCode === null) edge.kill();
  }
});
ipcMain.handle("youtube:signedIn", async () =>
  (await session.fromPartition(YT_PARTITION).cookies.get({ domain: ".youtube.com", name: "SAPISID" })).length > 0);

app.whenReady().then(() => {
  session.fromPartition(YT_PARTITION).setUserAgent(chromeUA());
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
