// What the welcome window and the menu bar panel can ask the app for.
const { contextBridge, ipcRenderer } = require('electron');
contextBridge.exposeInMainWorld('app', {
  ask: (word) => ipcRenderer.invoke('do', word),
  told: (job) => ipcRenderer.on('now', (_, facts) => job(facts)),
});
