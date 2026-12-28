// Tries the app the way you'd use it: node mac/test_app.js <the app's program, or electron> [mac]
// Needs Playwright, and python3 for the practice folder. It never touches your own songs or settings.
const { _electron } = require('playwright');
const { execFileSync, spawn } = require('node:child_process');
const assert = require('node:assert'), fs = require('node:fs'), os = require('node:os'), path = require('node:path');

const [program, source] = process.argv.slice(2), MAC = process.platform === 'darwin', HERE = __dirname;
const work = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'session-builder-'))), mine = path.join(work, 'My Songs é'), home = path.join(work, 'home');
const pics = process.env.PICS, wait = (ms) => new Promise((ok) => setTimeout(ok, ms));
const until = async (what, job, ms = 20000) => {
  for (const end = Date.now() + ms; ;) {
    const got = await job();
    if (got) return got;
    if (Date.now() > end) throw Error('It never happened: ' + what);
    await wait(100);
  }
};
const start = async (home = path.join(work, 'home')) => {
  const from = Date.now();
  const it = await _electron.launch({ executablePath: program, args: [...(source ? [path.resolve(source)] : []), ...(MAC ? [] : ['--no-sandbox'])], env: { ...process.env, SESSION_APP_HOME: home, SESSION_APP_WAIT: '1' } });
  // Answers the app's questions, and keeps what it asked.
  await it.evaluate(({ dialog }) => {
    globalThis.asked = []; globalThis.answers = [];
    const next = (say) => { asked.push(say.message); return answers.shift(); };
    dialog.showOpenDialog = async (...a) => ({ filePaths: next(a.at(-1)) || [] });
    dialog.showMessageBoxSync = (...a) => { const say = a.at(-1), n = say.buttons.indexOf(next(say)); return n < 0 ? say.cancelId : n; };
  });
  await until('it starts', () => it.evaluate(() => !!globalThis.begin && (begin(), true)));
  it.answer = (...list) => it.evaluate((_, l) => { answers.push(...l); }, list);
  it.asked = () => it.evaluate(() => asked.splice(0));
  it.page = (part) => until(part, () => it.windows().find((w) => w.url().includes(part)));
  it.context().setDefaultTimeout(8000);
  it.from = from;
  it.gone = new Promise((ok) => it.process().once('exit', ok));
  return it;
};
let it, page;
const snap = async (page, name) => { if (pics) await page.screenshot({ path: path.join(pics, name + '.png') }); };
const step = (name) => { console.log('ok  ' + name); alive(); };
// If nothing happens for a while, say where it is and what the Mac shows, and stop.
let doing = 'starting', watch;
const alive = (what = 'the next step') => {
  doing = what; clearTimeout(watch);
  watch = setTimeout(async () => {
    console.log('FAIL stuck at: ' + doing);
    const run = (cmd, ...args) => { try { return String(execFileSync(cmd, args, { stdio: 'pipe', timeout: 60000, killSignal: 'SIGKILL' })).trim(); } catch (e) { return String(e.stderr || e.message).trim().slice(-300); } };
    if (MAC && it) {
      const id = it.process().pid, file = path.join(work, 'sample.txt');
      console.log(run('osascript', '-e', 'tell application "System Events" to get name of every process whose visible is true'), '\n' + run('ps', '-axo', 'pid,ppid,stat,etime,command').split('\n').filter((x) => /Stage Session|osascript/.test(x)).map((x) => x.slice(0, 220)).join('\n'));
      run('sample', String(id), '1', '-file', file);
      try { console.log(fs.readFileSync(file, 'utf8').split('Call graph:')[1].split('\n').slice(0, 60).map((x) => x.slice(0, 200)).join('\n')); } catch { console.log('no sample'); }
      console.log('it asked:', await Promise.race([it.asked(), wait(5000)]).catch((e) => e.message));
    }
    process.exit(1);
  }, 150000);
};
// As if you chose it from the menus.
const menu = (label) => it.evaluate(({ Menu }, label) => { const all = (m) => m.items.flatMap((x) => [x, ...(x.submenu ? all(x.submenu) : [])]), found = all(Menu.getApplicationMenu()).find((x) => x.label === label); if (!found || !found.enabled) throw Error('no ' + label); found.click(); }, label);
const sections = () => page.evaluate(() => document.querySelectorAll('button.sec').length);

(async () => {
  alive();
  execFileSync('python3', [path.join(HERE, 'practice.py'), mine]);

  // ---- somebody new
  const newHome = path.join(work, 'new home'), made = path.join(newHome, 'Music/Stage Session'), from = Date.now();
  it = await start(newHome);
  let hello = await it.page('welcome.html');
  await hello.waitForSelector('text=Welcome to Stage Session');
  await snap(hello, 'new');
  await hello.click('text=Set it up');
  await hello.waitForSelector('text=Setting up');
  await snap(hello, 'setting up');
  page = await until('the page', () => it.windows().find((w) => w.url().includes('127.0.0.1')), 200000);
  await page.waitForSelector('text=No songs yet');
  console.log(`--  set up in ${((Date.now() - from) / 1000).toFixed(1)} s, with ${fs.existsSync(path.join(made, 'Samples/Live Cues')) ? fs.readdirSync(path.join(made, 'Samples/Live Cues')).length : 'no'} cues`);
  for (const f of ['template.als', 'Songs', 'Setlists']) assert.ok(fs.existsSync(path.join(made, f)), f);
  assert.equal(JSON.parse(fs.readFileSync(path.join(newHome, 'app.json'))).folder, made);
  await snap(page, 'no songs');
  await page.click('text=Make a practice song');
  await page.waitForSelector('text=Ready to build', { timeout: 60000 });
  step('it sets everything up for somebody new, and makes a song to try');

  await menu('Template');
  await page.waitForSelector('h2:has-text("Your template")');
  await snap(page, 'template');
  if (MAC) assert.ok(await page.waitForSelector('text=LIVE CUES'), 'it says the cues');
  await menu('Songs');
  await page.waitForSelector('text=Ready to build');
  await menu('Keyboard Shortcuts');
  await page.waitForSelector('text=Play from what you selected');
  await snap(page, 'shortcuts');
  await page.keyboard.press('Escape');
  await menu('Session');
  await page.waitForSelector('#sesview');
  await page.keyboard.press('Tab');
  await page.waitForSelector('#sesview', { state: 'detached' });
  step('the menus and the keys do the same things');
  await it.answer([made]);                                                // the folder it has already: nothing to do
  await menu('Change My Folder…');
  await wait(300);
  await it.answer([work], 'Make It');
  await menu('Change My Folder…');
  await until('the second folder', () => fs.existsSync(path.join(work, 'Stage Session/template.als')), 200000);
  await until('its page', async () => JSON.parse(fs.readFileSync(path.join(newHome, 'app.json'))).folder === path.join(work, 'Stage Session'), 200000);
  assert.deepEqual((await it.asked()).slice(-1), [`Make a new folder in “${path.basename(work)}”?`]);
  await until('the other window goes', () => !it.windows().some((w) => w.url().includes('welcome.html')));
  step('it can set up another folder');
  it.evaluate(({ app }) => app.quit()).catch(() => {});
  await it.gone;
  page = null;

  // ---- the first time, with the earlier version still open
  const before = spawn('python3', ['-c', `import sys, json; sys.path.insert(0, ${JSON.stringify(path.dirname(HERE))}); import session_app as a
a.HERE = a.Path(${JSON.stringify(mine)}); s, d, t = a.make_server(a.HERE); a.HOME.mkdir(parents=True, exist_ok=True)
(a.HOME / "running.json").write_text(json.dumps({"port": s.server_address[1], "token": t})); print("up", flush=True); s.serve_forever()`], { env: { ...process.env, SESSION_APP_HOME: home }, stdio: ['ignore', 'pipe', 'inherit'] });
  const ended = new Promise((ok) => before.once('exit', ok));
  await new Promise((ok) => before.stdout.once('data', ok));
  it = await start();
  hello = await it.page('welcome.html');
  await hello.waitForSelector('text=Use this folder');
  await snap(hello, 'welcome');
  assert.equal(await hello.textContent('#name'), 'My Songs é');
  await ended;
  assert.deepEqual(await it.asked(), ['Your earlier Session Builder is still open.']);
  step('it finds the earlier version’s folder, and closes that version');

  await it.answer([path.join(mine, 'Songs')], 'Use “My Songs é”');
  await hello.click('text=Choose another…');
  page = await it.page('127.0.0.1');
  page.on('dialog', (d) => { if (d.type() === 'beforeunload') return; console.log('    the page asks: ' + d.message()); d.dismiss().catch(() => {}); });      // the app answers the first kind itself
  await page.waitForSelector('text=Grace');
  assert.equal((await it.asked()).length, 2);
  assert.equal(JSON.parse(fs.readFileSync(path.join(home, 'app.json'))).folder, mine);
  assert.equal(await page.evaluate(() => document.documentElement.classList.contains('inside')), true);
  step('it opens your folder, also when you choose the one inside it');

  // ---- the window
  const box = await page.evaluate(() => { const at = (q) => document.querySelector(q).getBoundingClientRect(); return { first: Math.min(...[...document.querySelectorAll('.top > *')].map((e) => e.getBoundingClientRect()).filter((r) => r.width).map((r) => r.left)), tabs: at('.tabs').top, build: at('.top .go').top, high: at('.top').height, fonts: [...document.fonts].filter((f) => f.status === 'loaded').map((f) => f.family), web: performance.getEntriesByType('resource').map((r) => r.name).filter((n) => !n.startsWith(location.origin)) }; });
  assert.ok(box.first >= 72 && Math.abs(box.tabs - box.build) < 12 && box.high < 64, JSON.stringify(box));
  assert.ok(box.fonts.some((f) => f.includes('Barlow')) && !box.web.length, JSON.stringify(box));
  if (MAC) {
    const lights = await it.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows().find((w) => w.webContents.getURL().includes('127.0.0.1')).getWindowButtonPosition());
    assert.deepEqual(lights, { x: 16, y: 22 });
  }
  await snap(page, 'window');
  step('there’s room for the round buttons, and it needs no internet for its fonts');

  // ---- a song
  await page.click('text=Grace');
  await page.waitForSelector('.disp:has-text("Grace")');
  const time = () => page.evaluate(() => document.querySelector('.play').parentElement.innerText.match(/\d+:\d\d/)[0]), moves = async () => { const a = await time(); await wait(1300); return a !== await time(); };
  await page.waitForSelector('text=Ready to build');
  await page.click('.play');
  await until('it plays', moves);
  await snap(page, 'playing');
  step('it plays a song');
  const own = await page.inputValue('#key'), next = await page.$eval('#key', (x) => x.options[4].value), helpers = page.workers().length;
  await page.selectOption('#key', next);
  await until('it plays on in another key', async () => await moves() && page.workers().length > helpers);
  assert.ok((await page.innerText('.deck')).includes('Plays your stems in ' + next), await page.innerText('.deck'));
  await page.selectOption('#key', own); await until('it goes back to its own key', moves);
  step('it plays on in another key');

  await page.click('.play'); await page.click('#songmore'); await page.click('#menu >> text=Practice mixes'); await page.waitForSelector('.mixes .tick');
  const players = await page.locator('.mixes .ticks .tick').count(), began = Date.now(); await page.click('.mixes .go');
  await until('the practice mixes are ready', () => page.locator('.mixes .note.news').count(), 90000);
  const mixed = path.join(mine, 'Songs/Grace/Edits/Practice Mixes'), files = fs.readdirSync(mixed).filter((f) => !f.startsWith('.'));
  assert.ok(players > 2 && files.length === players && files.every((f) => (!MAC || f.endsWith('.m4a')) && fs.statSync(path.join(mixed, f)).size > 50000), files.join(', '));
  await snap(page, 'mixes'); await page.keyboard.press('Escape'); await page.waitForSelector('.mixes', { state: 'detached' });
  console.log(`--  ${players} practice mixes in ${((Date.now() - began) / 1000).toFixed(1)} s`);
  step('it makes a practice mix for every player'); await page.click('.play'); await until('it plays again', moves);

  const shown = () => it.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows().find((w) => w.webContents.getURL().includes('127.0.0.1')).isVisible());
  if (MAC) {
    await it.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows().find((w) => w.webContents.getURL().includes('127.0.0.1')).close());
    await until('it hides', async () => !(await shown()));
    await until('it stops playing', async () => !(await moves()));
    await it.evaluate(({ app }) => app.emit('activate'));
    await until('it’s back', shown);
    step('closing the window hides it and stops the music, and the Dock icon brings it back');
  } else await page.click('.play');

  await page.click('.top .go');
  const built = await until('the set', () => {
    try { return fs.readdirSync(mine, { recursive: true }).find((f) => f.endsWith('.als') && f !== 'template.als' && !f.includes('Templates') && !f.includes('.building')); }
    catch (e) { if (e.code !== 'ENOENT') throw e; }      // it's moving the new project into place right now
  }, 40000);
  await until('the panel knows', async () => (await (await it.page('panel.html')).textContent('#last')) !== 'Nothing built yet');
  step('it builds a set: ' + built);
  const under = (job) => it.evaluate(({ BrowserWindow }, how) => { const w = BrowserWindow.getAllWindows().find((x) => x.webContents.getURL().includes('panel.html')); if (how !== 'say') w[how](); return w.isVisible(); }, job);
  await under('show');
  await snap(await it.page('panel.html'), 'panel');
  await (await it.page('panel.html')).click('#settings');
  await page.click('.parts >> text=Your sets');
  await page.waitForSelector('h2:has-text("Your folder")');
  assert.equal(await under('say'), false);
  await page.click('.tabs >> text=Songs');
  step('the menu bar panel shows it, and opens Settings');

  // ---- if the part that does the work stops
  const url = page.url();
  execFileSync('pkill', ['-9', '-f', 'session_app.py inside']);
  await wait(1500);
  await page.click('.tabs >> text=Settings');
  await page.waitForSelector('h2:has-text("Your folder")');
  assert.equal(await page.evaluate(() => fetch('/api/hello', { headers: { 'X-App': window.SESSION_APP } }).then((r) => r.status)), 200);
  assert.equal(page.url(), url);
  step('it goes on by itself when session_app.py stops');
  await snap(page, 'settings');

  // ---- questions from the page
  const other = path.join(work, 'Other'), samples = path.join(work, 'Builds here');
  execFileSync('python3', [path.join(HERE, 'practice.py'), other]);
  fs.mkdirSync(samples);
  await it.answer([samples]);
  await page.click('.line:has-text("Setlist builds") >> text=Change folder…');
  await page.getByText(samples).waitFor();
  assert.deepEqual(await it.asked(), ['Choose where your setlist builds go']);
  await it.answer([other]);
  await page.click('.card:has(h2:has-text("Your folder")) >> text=Change folder…');
  await until('the other folder', async () => (page = it.windows().find((w) => w.url().includes('127.0.0.1'))) && page.url() !== url);
  await page.waitForSelector('text=Grace');
  assert.equal(JSON.parse(fs.readFileSync(path.join(home, 'app.json'))).folder, other);
  step('it asks for folders, and can change to another folder of yours');

  // ---- quitting
  await page.click('text=Hope');
  await page.waitForSelector('.disp:has-text("Hope")');
  assert.equal(await page.locator('button:has-text("Duplicate")').count(), 0, 'its panel waits for a section');
  await page.click('#strip button.sec >> nth=2'); await page.click('button:has-text("Duplicate")');
  await page.waitForSelector('.top button:has-text("Save"):not([disabled])');
  await it.asked();
  await it.answer('Cancel');
  await it.evaluate(({ app }) => app.quit());
  await wait(800);
  assert.deepEqual(await it.asked(), ['Quit without saving?']);
  if (MAC) {
    const keys = (say) => { alive(say); if (process.env.SESSION_TELL) console.log('    ' + say); try { execFileSync('osascript', ['-e', `tell application "System Events" to ${say}`], { stdio: 'pipe', timeout: 9000, killSignal: 'SIGKILL' }); return true; } catch (e) { console.log('--  I couldn’t press keys here: ' + String(e.stderr || e).trim().slice(0, 160)); return false; } };
    await page.evaluate(() => document.activeElement.blur());
    if (keys('keystroke "z" using command down')) {
      await page.waitForSelector('.top button:has-text("Save")[disabled]');
      const n = await sections();
      keys('keystroke "d" using command down');
      await until('one more section', async () => await sections() === n + 1);
      await wait(400);
      assert.equal(await sections(), n + 1, 'the page and the menu both did it');
      step('Command-Z takes back a change to the song, and Command-D duplicates a section once');
      keys('key code 49');
      await until('Space plays', moves);
      keys('key code 49');
      await until('Space stops', async () => !(await moves()));
      const at = page.url();
      keys('key code 125'); keys('key code 125');                         // down to a track
      keys('keystroke "r" using command down');
      await until('Command-R renames', () => page.evaluate(() => /name$/.test(document.activeElement.id)));
      keys('keystroke "d" using command down');
      await wait(400);
      assert.equal(await sections(), n + 1, 'it duplicated while you type');
      assert.equal(page.url(), at);
      keys('key code 53');
      keys('keystroke "3" using command down');
      await page.waitForSelector('h2:has-text("Your template")');
      keys('keystroke "1" using command down');
      await page.waitForSelector('.disp:has-text("Hope")');
      step('Space, the arrows, Command-R and Command-1 to 3 work, and the keys wait while you type');
    }
  }
  await page.click('.top button:has-text("Save")');
  await until('it saves', () => /Arrangement:/.test(fs.readFileSync(path.join(other, 'Songs/Hope/song.txt'), 'utf8')));
  await page.waitForSelector('.top button:has-text("Save")[disabled]');
  it.evaluate(({ app }) => app.quit()).catch(() => {});
  await it.gone;
  await until('session_app.py stops too', () => { try { execFileSync('pgrep', ['-f', 'session_app.py inside']); return false; } catch { return true; } });
  step('it asks before it quits with changes that aren’t saved, and leaves nothing running');

  // ---- the next time
  it = await start();
  page = await it.page('127.0.0.1');
  await page.waitForSelector('text=Hope');
  assert.equal(await (await it.page('panel.html')).textContent('#last'), 'Grace');
  console.log(`--  open in ${((Date.now() - it.from) / 1000).toFixed(1)} s`);
  await page.click('.tabs >> text=Settings'); await page.click('.parts >> text=Your sets');
  await page.getByText(samples).waitFor();
  const twice = spawn(program, [...(source ? [path.resolve(source)] : []), ...(MAC ? [] : ['--no-sandbox'])], { env: { ...process.env, SESSION_APP_HOME: home } });
  await new Promise((ok) => twice.once('exit', ok));
  it.evaluate(({ app }) => app.quit()).catch(() => {});
  await it.gone;
  step('it remembers your folder and your last set, and opens only once');

  fs.renameSync(other, other + ' moved');
  it = await start();
  hello = await it.page('welcome.html');
  await hello.waitForSelector('text=I can’t find your folder');
  await snap(hello, 'lost');
  await hello.close().catch(() => {});
  await it.gone;
  step('it says so when your folder isn’t there');

  console.log('log:', fs.readFileSync(path.join(home, 'log.txt'), 'utf8').trim() || 'empty');
  fs.rmSync(work, { recursive: true, force: true });
  console.log('All good.');
  process.exit(0);
})().catch(async (e) => {
  console.log('FAIL', e.stack || e);
  if (page) console.log('it asked:', await it.asked().catch(() => ''), 'the page:', (await page.evaluate(() => document.body.innerText).catch(() => '')).replace(/\s+/g, ' ').slice(0, 1500));
  try { console.log('log:', fs.readFileSync(path.join(home, 'log.txt'), 'utf8').slice(-2000)); } catch { /* none */ }
  process.exit(1);
});
