// Draws the app's icon (app/icon.icns) and the menu bar's (menubarTemplate.png and @2x): a stage of three risers.
// Run it after changing the drawing: node mac/icons.js   (it needs Playwright's Chromium)
const { chromium } = require('playwright'), fs = require('fs'), path = require('path');

// One step of the stage, seen from a corner: its middle, how far it reaches, and its top, left and right faces.
const step = (y, reach, top, left, right, tall = 70) => `
  <path fill="${left}" d="M${512 - reach} ${y}L512 ${y + reach / 2}V${y + reach / 2 + tall}L${512 - reach} ${y + tall}Z"/>
  <path fill="${right}" d="M${512 + reach} ${y}L512 ${y + reach / 2}V${y + reach / 2 + tall}L${512 + reach} ${y + tall}Z"/>
  <path fill="${top}" d="M512 ${y - reach / 2}L${512 + reach} ${y}L512 ${y + reach / 2}L${512 - reach} ${y}Z"/>`;
const stage = step(516, 326, '#6aa1ff', '#3d6fc4', '#2c559e') + step(434, 228, '#b195ff', '#7d62cc', '#634aad') + step(352, 130, '#ff6b5c', '#d44a3d', '#ab352b');
// The smallest sizes have no shadow, and a stage that fills more of the tile.
const icon = (small) => `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024" width="100%" height="100%">
  <defs><filter id="s" x="-10%" y="-10%" width="120%" height="125%"><feDropShadow dx="0" dy="12" stdDeviation="13" flood-opacity=".32"/></filter></defs>
  <rect x="100" y="100" width="824" height="824" rx="186" fill="#f3ede6"${small ? '' : ' filter="url(#s)"'}/>
  <g transform="translate(512 512) scale(${small ? 1.13 : 1}) translate(-512 -512)">${stage}</g></svg>`;
const line = 'fill="none" stroke="#000" stroke-width="1.5" stroke-linejoin="round" stroke-linecap="round"';
const bar = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 18 18" width="100%" height="100%"><path ${line} d="M1.5 11.6L9 15.4L16.5 11.6"/><path ${line} d="M3.8 8.4L9 11L14.2 8.4"/>
  <path fill="#000" stroke="#000" stroke-linejoin="round" d="M9 2.6L13 4.6L9 6.7L5 4.6Z"/></svg>`;

(async () => {
  const browser = await chromium.launch(), page = await browser.newPage();
  const draw = async (svg, size) => { await page.setViewportSize({ width: size, height: size }); await page.setContent(`<style>*{margin:0}svg{display:block}</style>${svg}`); return page.screenshot({ omitBackground: true }); };
  const parts = [];
  for (const [kind, size] of [['icp4', 16], ['icp5', 32], ['ic11', 32], ['ic12', 64], ['ic07', 128], ['ic13', 256], ['ic08', 256], ['ic14', 512], ['ic09', 512], ['ic10', 1024]]) {
    const picture = await draw(icon(size < 64), size), head = Buffer.alloc(8); head.write(kind, 0, 'latin1'); head.writeUInt32BE(picture.length + 8, 4); parts.push(head, picture);
  }
  const body = Buffer.concat(parts), head = Buffer.alloc(8); head.write('icns', 0, 'latin1'); head.writeUInt32BE(body.length + 8, 4);
  fs.writeFileSync(path.join(__dirname, '../app/icon.icns'), Buffer.concat([head, body]));
  fs.writeFileSync(path.join(__dirname, 'menubarTemplate.png'), await draw(bar, 18)); fs.writeFileSync(path.join(__dirname, 'menubarTemplate@2x.png'), await draw(bar, 36));
  await browser.close();
})();
