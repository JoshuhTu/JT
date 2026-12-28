// Stage Session, the Mac app for Session Builder. This has the window, the menu bar icon and the menus. The work is done by
// session_app.py: this starts it, shows the page at its address, and trades lines of JSON with it (see Frame there).
const { app, BrowserWindow, Menu, Tray, dialog, ipcMain, nativeImage, screen, session, shell } = require('electron');
const { spawn } = require('node:child_process');
const { createInterface } = require('node:readline');
const fs = require('node:fs'), http = require('node:http'), path = require('node:path');

const NAME = 'Stage Session', MAC = process.platform === 'darwin', TRIED = process.env.SESSION_APP_HOME;      // the last: a folder to test with
const HOME = TRIED || path.join(app.getPath('appData'), 'Session Builder');                      // the settings the earlier version made count here too
const PROGRAM = app.isPackaged ? path.join(process.resourcesPath, 'program') : path.join(__dirname, '..');
const PYTHON = app.isPackaged ? path.join(process.resourcesPath, 'python/bin/python3') : 'python3';
const BUILD = require('./package.json').build || 'dev';
const GROUNDS = { stage: '#17151a', desk: '#e8e8e5', colour: '#ffffff' };                      // --ground of each look in index.html
const AUDIO = ['wav', 'aif', 'aiff', 'aifc', 'mp3', 'm4a', 'aac', 'flac', 'caf', 'ogg'];
fs.mkdirSync(HOME, { recursive: true });
app.setPath('userData', path.join(HOME, 'Window'));
app.commandLine.appendSwitch('disable-component-update');                 // nothing in it needs the internet

const kept = (name) => { try { return JSON.parse(fs.readFileSync(path.join(HOME, name), 'utf8')) || {}; } catch { return {}; } };
const keep = (name, what) => { const to = path.join(HOME, name); fs.writeFileSync(to + '.part', JSON.stringify(what)); fs.renameSync(to + '.part', to); };
const there = (...at) => fs.existsSync(path.join(...at));
const tell = (message, detail, buttons = ['OK'], over = win) => {
  const say = { type: 'none', message, detail, buttons, defaultId: 0, cancelId: Math.max(0, buttons.findIndex((b) => /^(Cancel|Not Now)$/.test(b))) };
  return over && over.isVisible() ? dialog.showMessageBoxSync(over, say) : dialog.showMessageBoxSync(say);
};

let win = null, panel = null, tray = null, hello = null, quitting = false, hidden = 0;
let server = null;               // { child, folder, url, token }
let now = { last: '', unsaved: false };
let falls = [];                  // when session_app.py stopped by itself
let slow = 0;                    // a timer: how long quitting may take

// ------------------------------------------------------------ session_app.py

function start(folder, was = {}) {
  return new Promise((ok, no) => {
    const log = path.join(HOME, 'log.txt'), out = fs.openSync(log, was.port ? 'a' : 'w'), bits = path.join(app.getPath('userData'), 'Python ' + BUILD);
    const child = spawn(PYTHON, ['-s', '-E', '-X', 'utf8', '-X', 'pycache_prefix=' + bits, path.join(PROGRAM, 'session_app.py'), 'inside'],
      { cwd: HOME, stdio: ['pipe', 'pipe', out], env: { ...process.env, SESSION_APP_HOME: HOME } });
    fs.closeSync(out);
    const late = setTimeout(() => { child.kill(); no(Error('It took too long.')); }, 300000);      // macOS may be asking you whether it can use the folder
    child.stdin.on('error', () => {});                                    // it's gone, and 'exit' says so
    child.on('error', (e) => { clearTimeout(late); no(e); });
    child.on('exit', () => {
      clearTimeout(late);
      no(Error(fs.readFileSync(log, 'utf8').trim().split('\n').slice(-3).join('\n')));
      if (server && server.child === child) fell();
    });
    createInterface({ input: child.stdout }).on('line', (line) => {
      let got;
      try { got = JSON.parse(line); } catch { return; }
      if (got.url) { clearTimeout(late); server = { child, folder, url: got.url, token: got.token }; ok(server); }
      if (got.pick) pick(got);
      if (got.home) moveHome();
      if (got.done && hello) hello.webContents.send('now', got);          // how far it is with setting up
      if ('last' in got) { now = got; menus(); if (panel) panel.webContents.send('now', facts()); }
    });
    child.stdin.write(JSON.stringify({ folder, ...was }) + '\n');
  });
}

const send = (what) => { if (server) server.child.stdin.write((typeof what === 'string' ? what : JSON.stringify(what)) + '\n'); };
function stop() { const was = server; server = null; if (was) was.child.stdin.end('quit\n'); }      // it finishes a set that's being built, then stops

// It stopped by itself. The window keeps its address, so nothing in it is lost.
async function fell() {
  const was = server;
  server = null;
  if (quitting) return;
  falls = [...falls.filter((t) => Date.now() - t < 60000), Date.now()];
  try {
    if (falls.length > 3) throw Error('It keeps stopping.');
    await start(was.folder, { port: +new URL(was.url).port, token: was.token });
    if (server.url !== was.url && win) win.loadURL(server.url);
  } catch (e) { broken(e); }
}

function broken(e) {
  const log = path.join(HOME, 'log.txt');
  if (tell(NAME + ' ran into a problem and has to close.', String(e.message || e).slice(0, 600), ['Quit', 'Show Log']) === 1) shell.showItemInFolder(log);
  quitting = true;
  app.exit(1);
}

async function pick({ pick: number, what, prompt, many }) {
  const say = { message: prompt, buttonLabel: 'Choose', properties: what === 'folder' ? ['openDirectory', 'createDirectory'] : ['openFile', ...(many ? ['multiSelections'] : [])],
    ...(what === 'folder' ? {} : { filters: [what === 'set' ? { name: 'Ableton sets', extensions: ['als'] } : { name: 'Audio', extensions: AUDIO }] }) };
  show();
  const { filePaths } = await dialog.showOpenDialog(win, say).catch(() => ({ filePaths: [] }));
  send({ picked: number, paths: filePaths });
}

// ------------------------------------------------------------ your folder

// The version that runs in Chrome may still be open. It knows the folder, and two at once would get in each other's way.
function older() {
  return new Promise((ok) => {
    const { port, token } = kept('running.json');
    if (!port) return ok(null);
    const ask = http.get({ host: '127.0.0.1', port, path: '/api/hello', headers: { 'X-App': token }, timeout: 3000 }, (r) => {
      let text = '';
      r.on('data', (d) => { text += d; }).on('end', () => { try { ok({ port, token, folder: JSON.parse(text).stamp.split('|')[0] }); } catch { ok(null); } });
    });
    ask.on('timeout', () => ask.destroy()).on('error', () => ok(null));
  });
}
const close = ({ port, token }) => new Promise((ok) => {
  http.request({ host: '127.0.0.1', port, path: '/api/quit', method: 'POST', headers: { 'X-App': token, 'Content-Length': 2 }, timeout: 3000 }, (r) => r.resume().on('end', ok))
    .on('error', ok).end('{}');
});

const inside = (folder) => { try { return fs.readdirSync(folder).filter((f) => !f.startsWith('.')); } catch { return []; } };
// Where a new folder goes when you choose this one: in it, or right here when there's nothing else in it.
const spot = (picked) => (path.basename(picked) === NAME || !inside(picked).length ? picked : path.join(picked, NAME));

// The folder you work from: { folder, fresh }. A fresh one still has to be set up.
async function choose(over) {
  for (;;) {
    const say = { message: 'Choose your folder: the one with template.als and Songs in it', buttonLabel: 'Choose', properties: ['openDirectory', 'createDirectory'] };
    const { filePaths: [picked] } = await (over ? dialog.showOpenDialog(over, say) : dialog.showOpenDialog(say)), around = picked && path.dirname(picked);
    if (!picked) return null;
    if (there(picked, 'template.als')) return { folder: picked };
    if (there(around, 'template.als')) {
      const n = tell(`Use “${path.basename(around)}” instead?`, `Your template is in there, not in “${path.basename(picked)}”.`, [`Use “${path.basename(around)}”`, 'Choose Another', 'Cancel'], over);
      if (n === 0) return { folder: around };
      if (n === 2) return null;
      continue;
    }
    const to = there(picked, 'Songs') ? picked : spot(picked), name = path.basename(picked);
    if (there(to, 'template.als')) return { folder: to };                 // “Stage Session” in the one you chose
    const n = to === picked ? tell(`Set up “${name}”?`, 'There’s no template.als in it yet. I’ll put a starter template and its spoken cues in it, and places for your songs and setlists. What’s there now stays.', ['Set Up', 'Choose Another', 'Cancel'], over)
      : tell(`Make a new folder in “${name}”?`, `There’s no template.als in “${name}”. I’ll make “${NAME}” in it, with a starter template, its spoken cues, and places for your songs and setlists. Everything else in “${name}” stays as it is.`, ['Make It', 'Choose Another', 'Cancel'], over);
    if (n === 0) return { folder: to, fresh: true };
    if (n === 2) return null;
  }
}

async function settle({ folder, fresh }) {
  const was = server;
  stop();
  try { await start(folder, fresh ? { new: true } : {}); } catch (e) {
    if (!was && !hello) return broken(e);
    if (was) { await start(was.folder).catch(broken); if (hello) farewell(); show(); if (win) win.loadURL(server.url); }
    return tell('I can’t use that folder.', String(e.message || e).slice(0, 600), ['OK'], hello || win);
  }
  keep('app.json', { ...kept('app.json'), folder });
  if (hello) farewell();
  if (win) { win.loadURL(server.url); show(); } else open();
}
const farewell = () => { const old = hello; hello = null; old.destroy(); };

async function moveHome() {
  if (hello) return hello.show();
  if (now.unsaved) return tell('Save your changes first.', 'Then change the folder.');
  show();
  const got = await choose(win);
  if (!got || got.folder === server.folder) return;
  if (got.fresh) welcome({ busy: true });                                 // it takes a little while, so say what it's doing
  await settle(got);
}

// The first time, or when the folder isn't there any more. `at` is where a new one would go.
function welcome({ found = '', lost = '', busy = false } = {}) {
  hello = new BrowserWindow({ width: 640, height: 560, resizable: false, fullscreenable: false, maximizable: false, closable: !busy, show: false, title: NAME, titleBarStyle: 'hiddenInset',
    backgroundColor: GROUNDS.stage, webPreferences: { preload: path.join(__dirname, 'preload.js'), spellcheck: false } });
  hello.facts = { found, lost, busy, at: path.join(TRIED ? path.join(TRIED, 'Music') : app.getPath('music'), NAME), fonts: path.join(PROGRAM, 'app/fonts/fonts.css') };
  hello.once('ready-to-show', () => hello && hello.show());
  hello.on('closed', () => { hello = null; if (!server && !quitting) app.quit(); });
  hello.loadFile(path.join(__dirname, 'welcome.html'));
}

// ------------------------------------------------------------ the window

function placed() {              // where it was, if that's still on a screen
  const at = kept('window.json');
  if (!(at.width > 0 && at.height > 0)) return {};
  const area = screen.getDisplayMatching(at).workArea, wide = Math.min(at.x + at.width, area.x + area.width) - Math.max(at.x, area.x);
  return wide > 200 && at.y >= area.y - 1 && at.y < area.y + area.height - 80 ? at : { width: Math.min(at.width, area.width), height: Math.min(at.height, area.height) };
}
const run = (code) => win && win.webContents.executeJavaScript(code).catch(() => {});

function open(part = '') {
  win = new BrowserWindow({ width: 1360, height: 900, minWidth: 760, minHeight: 540, ...placed(), show: false, title: NAME, titleBarStyle: 'hiddenInset', trafficLightPosition: { x: 16, y: 22 },
    acceptFirstMouse: true, backgroundColor: GROUNDS[kept('settings.json').theme] || GROUNDS.stage,
    webPreferences: { autoplayPolicy: 'no-user-gesture-required', backgroundThrottling: false, spellcheck: false } });
  const page = win.webContents, full = () => run(`document.documentElement.classList.toggle('full', ${win.isFullScreen()})`);
  win.once('ready-to-show', () => win.show());
  win.on('enter-full-screen', full).on('leave-full-screen', full);
  win.on('hide', () => page.setBackgroundThrottling(true)).on('show', () => page.setBackgroundThrottling(false));      // it rests while it's away
  win.on('close', (e) => {
    if (!win.isFullScreen()) keep('window.json', win.getNormalBounds());
    if (quitting || !MAC) return;
    e.preventDefault();                                                   // it goes on in the menu bar, and keeps what isn't saved
    run('dispatchEvent(new Event("sessionhidden"))');
    if (win.isFullScreen()) win.once('leave-full-screen', () => win.hide()).setFullScreen(false); else win.hide();
  });
  win.on('closed', () => { win = null; });
  page.on('did-finish-load', full);
  page.on('will-prevent-unload', (e) => {
    show();
    if (tell(quitting ? 'Quit without saving?' : 'Go on without saving?', 'You have changes that aren’t saved.', ['Cancel', quitting ? 'Quit' : 'Go On']) === 1) e.preventDefault(); else quitting = false;
  });
  page.on('will-navigate', (e) => { if (!server || new URL(e.url).origin !== new URL(server.url).origin) e.preventDefault(); });
  page.setWindowOpenHandler(({ url }) => { if (url.startsWith('https://')) shell.openExternal(url); return { action: 'deny' }; });
  page.on('render-process-gone', (_, why) => { if (!quitting && why.reason !== 'clean-exit') win.loadURL(server.url); });
  page.session.setPermissionRequestHandler((_, what, answer) => answer(false));
  win.loadURL(server.url + part);
}

function show(part = '') {
  if (hello) return hello.show();
  if (!server) return;
  if (!win) return open(part);
  if (win.isMinimized()) win.restore();
  win.show();
  app.focus({ steal: true });
  if (part) run('location.hash = "settings"');
}

// ------------------------------------------------------------ the menus and the menu bar icon

const facts = () => ({ last: now.last, up: !!server });
const DO = {
  open: () => show(),
  settings: () => show('#settings'),
  live: () => send('live'),
  quit: () => app.quit(),
  welcome: () => hello && hello.facts,
  use: () => settle({ folder: hello.facts.found }),
  make: () => settle({ folder: hello.facts.at, fresh: true }),           // set_up leaves what's there alone, so this also opens one you made before
  put: async () => { const { filePaths: [picked] } = await dialog.showOpenDialog(hello, { message: 'Choose where your Stage Session folder goes', buttonLabel: 'Choose', properties: ['openDirectory', 'createDirectory'] }); if (picked) hello.facts.at = spot(picked); return hello.facts; },
  choose: async () => { const got = await choose(hello); if (!got) return; if (got.fresh) hello.webContents.send('now', { busy: true }); await settle(got); },
  now: facts,
};
ipcMain.handle('do', (e, word) => {
  if (![hello, panel].some((w) => w && !w.isDestroyed() && e.sender === w.webContents) || !Object.hasOwn(DO, word)) return null;
  if (panel && e.sender === panel.webContents && word !== 'now') panel.hide();
  return DO[word]();
});

// Something from a menu. The page has these on its keys too, and gets a key first: what it leaves comes here (see sessionAct there).
async function act(name, how) {
  if (!server || hello) return show();
  if (!win || !win.isVisible()) show();
  const field = await run(`window.sessionAct && sessionAct(${JSON.stringify(name)}, ${!!(how && how.triggeredByAccelerator)})`);
  if (field && win) win.webContents[name]();                              // you're typing, so undo that
}

function menus() {
  const line = { type: 'separator' }, up = !!server, live = { label: 'Open Last Set in Ableton', enabled: !!now.last, click: DO.live };
  const does = (label, name, key) => ({ label, enabled: up, ...(key ? { accelerator: 'Cmd+' + key } : {}), click: (_, __, how) => act(name, how) });
  Menu.setApplicationMenu(Menu.buildFromTemplate([
    { label: NAME, submenu: [{ role: 'about', label: 'About ' + NAME }, line, { label: 'Settings…', accelerator: 'Cmd+,', enabled: up, click: DO.settings }, line,
      { role: 'hide', label: 'Hide ' + NAME }, { role: 'hideOthers' }, { role: 'unhide' }, line, { role: 'quit', label: 'Quit ' + NAME }] },
    { label: 'File', submenu: [does('Save', 'save', 'S'), does('Build', 'build', 'B'), line, does('Setlist from Planning Center…', 'plan'), does('Practice Mixes…', 'mixes'), live, line, { label: 'Show My Folder in Finder', enabled: up, click: () => shell.openPath(server.folder) },
      { label: 'Change My Folder…', enabled: up, click: moveHome }, line, { role: 'close', label: 'Close Window' }] },
    { label: 'Edit', submenu: [does('Undo', 'undo', 'Z'), does('Redo', 'redo', 'Shift+Z'), line, { role: 'cut' }, { role: 'copy' }, { role: 'paste' }, { role: 'selectAll' }, line,
      does('Duplicate Section', 'copy', 'D'), does('Move Section Earlier', 'earlier'), does('Move Section Later', 'later'), does('Rename', 'rename', 'R'), does('Take Out', 'drop'), line, does('Search', 'find', 'F')] },
    { label: 'Create', submenu: [does('Add Empty Section', 'section', 'I'), does('Add Track', 'track', 'T'), does('Add Cue at Playhead', 'cue')] },
    { label: 'Playback', submenu: [does('Play or Stop', 'play'), does('Carry On from Where It Stopped', 'carry'), does('Play Selected Section', 'launch'), does('Go to Start', 'home'), line, does('Solo Track', 'solo'), does('Mute Track', 'mute')] },
    { label: 'View', submenu: [does('Songs', 'songs', '1'), does('Setlist', 'setlist', '2'), does('Template', 'template', '3'), line, does('Arrangement', 'arr'), does('Session', 'ses'), does('Both', 'both'), does('Loops', 'loops'), line, does('Busses and Routing…', 'routing'), line,
      does('Zoom In', 'zoomIn'), does('Zoom Out', 'zoomOut'), line, { role: 'zoomIn', label: 'Bigger Text' }, { role: 'zoomOut', label: 'Smaller Text' }, { role: 'resetZoom', label: 'Normal Text' }, line,
      { label: 'Reload', enabled: up, click: () => win && win.webContents.reload() }, { role: 'togglefullscreen' }] },
    { role: 'windowMenu' },
    { role: 'help', submenu: [does('Keyboard Shortcuts', 'help'), line, { label: 'Show Log', click: () => shell.showItemInFolder(path.join(HOME, 'log.txt')) }] },
  ]));
  if (MAC) app.dock.setMenu(Menu.buildFromTemplate([live]));
}

function icon() {
  const at = (n) => path.join(__dirname, n), image = nativeImage.createFromPath(at('menubarTemplate.png'));      // and @2x next to it
  image.setTemplateImage(true);
  tray = new Tray(image);
  tray.setToolTip(NAME);
  tray.on('click', toggle).on('right-click', toggle);
  under();
}

function under() {               // the panel under the icon
  const at = (n) => path.join(__dirname, n);
  panel = new BrowserWindow({ width: 320, height: 340, show: false, frame: false, resizable: false, movable: false, minimizable: false, maximizable: false, fullscreenable: false, skipTaskbar: true,
    alwaysOnTop: true, title: NAME, ...(MAC ? { type: 'panel', vibrancy: 'popover', visualEffectState: 'active', hiddenInMissionControl: true } : {}), webPreferences: { preload: at('preload.js'), spellcheck: false } });
  if (MAC) panel.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true, skipTransformProcessType: true });
  panel.on('blur', () => { panel.hide(); hidden = Date.now(); });
  panel.on('close', (e) => { if (!quitting) { e.preventDefault(); panel.hide(); } }).on('closed', () => { panel = null; });
  panel.loadFile(at('panel.html'));
}

function toggle() {
  if (!panel) under();                                                    // it went when you nearly quit
  if (panel.isVisible()) return panel.hide();
  if (Date.now() - hidden < 250) return;                                  // that same click just closed it
  const at = tray.getBounds(), area = screen.getDisplayMatching(at).workArea, [w] = panel.getSize();
  panel.setPosition(Math.round(Math.min(Math.max(at.x + at.width / 2 - w / 2, area.x + 8), area.x + area.width - w - 8)), Math.round(Math.max(at.y + at.height, area.y) + 4));
  panel.webContents.send('now', facts());
  panel.show();
}

// ------------------------------------------------------------ starting and stopping

function moveIn() {              // true: it's moving, and opens again from there
  if (!MAC || !app.isPackaged || TRIED || app.isInApplicationsFolder()) return false;
  const was = there('/Applications', NAME + '.app');
  if (tell(`Move ${NAME} to your Applications folder?`, was ? 'The version that’s there now goes to the Trash.' : 'That’s where your other apps are.', ['Move', 'Not Now']) !== 0) return false;
  try { return app.moveToApplicationsFolder({ conflictHandler: () => true }); } catch (e) {
    tell('I couldn’t move it.', `Drag ${NAME} into Applications yourself, then open it there.\n\n${e.message}`);
    return false;
  }
}

async function begin() {
  if (process.env.SESSION_APP_WAIT) await new Promise((ok) => { globalThis.begin = ok; });      // for test_app.js, which answers the questions
  app.setAboutPanelOptions({ applicationName: NAME, applicationVersion: app.getVersion(), version: '', copyright: 'Not made by Ableton. Ableton and Live are trademarks of Ableton AG.' });
  if (moveIn()) return;
  for (const f of fs.readdirSync(app.getPath('userData'))) if (/^Python \w+$/.test(f) && f !== 'Python ' + BUILD) fs.rmSync(path.join(app.getPath('userData'), f), { recursive: true, force: true });
  session.defaultSession.setSpellCheckerEnabled(false);
  menus();
  const old = await older();
  if (old) {
    tell('Your earlier Session Builder is still open.', 'If something in it isn’t saved, save it there now. Then click Continue, and I’ll close it.', ['Continue']);
    await close(old);
  }
  icon();
  const { folder } = kept('app.json');
  if (folder && there(folder)) return settle({ folder });
  welcome({ found: old && there(old.folder) ? old.folder : '', lost: folder });
}

if (!app.requestSingleInstanceLock({ version: app.getVersion(), build: BUILD })) app.quit();
else {
  app.on('second-instance', (_, args, at, it) => {
    if (it && it.build && it.build !== BUILD) {
      if (tell('This is the other version of ' + NAME + '.', `Quit it, then open the new one again.`, ['Quit', 'Not Now']) === 0) app.quit();
    } else show();
  });
  app.on('activate', () => show());
  app.on('before-quit', () => {
    quitting = true;
    // The page says whether something isn't saved. If it was just loading it may never answer, so don't wait for it for ever.
    clearTimeout(slow); slow = setTimeout(() => { if (quitting && win && !now.unsaved) { win.destroy(); app.quit(); } }, 4000);
  });
  app.on('window-all-closed', () => { if (!MAC) app.quit(); });
  app.on('will-quit', stop);
  app.whenReady().then(begin).catch(broken);
}
