// The Stream view page can ask the Electron window to show a YouTube video over part of the page.
const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("host", {
  showVideo: (id, rect) => ipcRenderer.invoke("video:show", { id, rect }),
  setVideoBounds: rect => ipcRenderer.invoke("video:bounds", rect),
  showSite: (url, rect) => ipcRenderer.invoke("site:show", { url, rect }),
  videoCmd: cmd => ipcRenderer.invoke("video:cmd", cmd),
  onRefit: fn => ipcRenderer.on("video:refit", () => fn()),
  hideVideo: () => ipcRenderer.invoke("video:hide"),
  onVideoEnded: fn => ipcRenderer.on("video:ended", () => fn()),
  signInToYouTube: () => ipcRenderer.invoke("youtube:signin"),
  youtubeSignedIn: () => ipcRenderer.invoke("youtube:signedIn"),
});
