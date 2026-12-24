// The Session Builder icon in the menu bar. session_app.py starts this with osascript and stops it.
// It gets one line of JSON whenever something changes, and answers with one word: open, settings, live or quit.
ObjC.import('Cocoa');

const say = (word) => $.NSFileHandle.fileHandleWithStandardOutput.writeData($(word + '\n').dataUsingEncoding(4));
const input = $.NSFileHandle.fileHandleWithStandardInput;
let state = { last: '', unsaved: false }, popover = null, last = null, live = null, waiting = '';

function show() {
  if (!last) return;
  last.stringValue = state.last || 'Nothing built yet';
  live.enabled = !!state.last;
}

function quit() {
  if (state.unsaved) {
    const ask = $.NSAlert.alloc.init;
    ask.messageText = 'Quit without saving?';
    ask.informativeText = 'The Session Builder window has changes that aren’t saved.';
    ask.addButtonWithTitle('Cancel');
    ask.addButtonWithTitle('Quit');
    $.NSApp.activateIgnoringOtherApps(true);
    if (Number(ask.runModal) !== 1001) return;
  }
  say('quit');
  $.NSApp.terminate($());
}

const act = (word) => { if (popover) popover.performClose($()); say(word); };
const method = (job) => ({ types: ['void', ['id']], implementation: job });
ObjC.registerSubclass({
  name: 'SessionBuilderMenu',
  methods: {
    'toggle:': method((button) => {
      if (popover.isShown) { popover.performClose($()); return; }
      show();
      popover.showRelativeToRectOfViewPreferredEdge(item.button.bounds, item.button, 1);
      $.NSApp.activateIgnoringOtherApps(true);
    }),
    'open:': method(() => act('open')),
    'settings:': method(() => act('settings')),
    'live:': method(() => act('live')),
    'quit:': method(() => quit()),
    'heard:': method(() => {
      const data = input.availableData;
      if (Number(data.length) === 0) { $.NSApp.terminate($()); return; }       // the app has stopped
      waiting += $.NSString.alloc.initWithDataEncoding(data, 4).js;
      const lines = waiting.split('\n');
      waiting = lines.pop();
      if (lines.length) { state = JSON.parse(lines[lines.length - 1]); show(); }
      input.waitForDataInBackgroundAndNotify;
    }),
  },
});

$.NSApplication.sharedApplication;
$.NSApp.setActivationPolicy(1);                                   // no Dock icon
const hand = $.SessionBuilderMenu.alloc.init;
const item = $.NSStatusBar.systemStatusBar.statusItemWithLength(-1);
const symbol = (name) => $.NSImage.imageWithSystemSymbolNameAccessibilityDescription(name, 'Session Builder');

function panel() {
  const W = 320, H = 340, view = $.NSView.alloc.initWithFrame($.NSMakeRect(0, 0, W, H));
  const text = (words, size, weight, y, h, x = 20, w = W - 40, align = 1) => {
    const label = $.NSTextField.labelWithString(words);
    label.font = $.NSFont.systemFontOfSizeWeight(size, weight);
    label.alignment = align;
    label.lineBreakMode = 5;                                      // … in the middle of a long name
    label.frame = $.NSMakeRect(x, y, w, h);
    view.addSubview(label);
    return label;
  };
  const button = (title, action, x, y, w) => {
    const b = $.NSButton.buttonWithTitleTargetAction(title, hand, action);
    b.frame = $.NSMakeRect(x, y, w, 32);
    view.addSubview(b);
    return b;
  };
  text('Session Builder', 17, 0.3, H - 42, 24, 18, 200, 0);
  const gear = $.NSButton.buttonWithImageTargetAction(symbol('gearshape'), hand, 'settings:');
  gear.toolTip = 'Settings';
  gear.frame = $.NSMakeRect(W - 50, H - 45, 34, 30);
  view.addSubview(gear);
  const tick = $.NSImageView.imageViewWithImage(symbol('checkmark'));
  tick.symbolConfiguration = $.NSImageSymbolConfiguration.configurationWithPointSizeWeight(34, 0.23);
  tick.frame = $.NSMakeRect(W / 2 - 30, H - 118, 60, 52);
  view.addSubview(tick);
  text('Session Builder is up and running.', 13, 0, H - 148, 20);
  text('Last set', 12, 0.3, H - 188, 18);
  last = text('', 13, 0, H - 208, 20);
  button('Open Session Builder', 'open:', 60, 84, W - 120).keyEquivalent = '\r';
  live = button('Open last set in Ableton', 'live:', 60, 50, W - 120);
  button('Quit', 'quit:', 60, 16, W - 120);
  const controller = $.NSViewController.alloc.init;
  controller.view = view;
  popover = $.NSPopover.alloc.init;
  popover.contentSize = $.NSMakeSize(W, H);
  popover.contentViewController = controller;
  popover.behavior = 1;                                           // a click anywhere else closes it
  item.button.target = hand;
  item.button.action = 'toggle:';
}

// A plain menu, in case this Mac can't make the panel.
function menu() {
  popover = last = live = null;
  const list = $.NSMenu.alloc.init;
  for (const [title, action] of [['Open Session Builder', 'open:'], ['Settings…', 'settings:'], ['Quit', 'quit:']]) {
    const row = $.NSMenuItem.alloc.initWithTitleActionKeyEquivalent(title, action, '');
    row.target = hand;
    list.addItem(row);
  }
  item.menu = list;
}

try {
  const icon = symbol('slider.vertical.3');
  if (icon.isNil()) throw Error('no symbols');
  icon.template = true;
  item.button.image = icon;
} catch (e) { item.button.title = 'SB'; }
item.button.toolTip = 'Session Builder';
try { panel(); } catch (e) { console.log('The menu bar panel failed: ' + e); menu(); }

$.NSNotificationCenter.defaultCenter.addObserverSelectorNameObject(hand, 'heard:', 'NSFileHandleDataAvailableNotification', input);
input.waitForDataInBackgroundAndNotify;
$.NSApp.run;
