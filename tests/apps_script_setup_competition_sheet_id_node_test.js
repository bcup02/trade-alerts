// setupOnceCompetitionSheetId: only sheet_id is added to the existing source, the receiver accepts the result and then
// finds the tab by id even after a rename, nothing is written when a check fails, and no secret reaches a log or error.
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');

const REGISTRY = 'GOOGLE_LEDGER_V2_SOURCES';
const SOURCE = 'btc-competition-wsl-prod';
const ENTRY = {hmac_secret: 'zzleak-secret', project_id: 'btc-competition', sheet_name: '競賽策略', allowed_actions: ['append_fill_v2']};
const ETH = {hmac_secret: 'zzleak-eth', project_id: 'eth-dual-ema', sheet_id: 7};
const PROD = {[SOURCE]: ENTRY, 'eth-dual-ema-prod': ETH};
const source = name => fs.readFileSync(__dirname + '/../apps_script/' + name, 'utf8');

function world({registry = PROD, tab = true} = {}) {
  const props = {};
  if (registry !== null) props[REGISTRY] = typeof registry === 'string' ? registry : JSON.stringify(registry);
  const writes = [], logs = [], fail = {}, during = {}, lock = {held: 0, taken: 0};
  const act = (name, value) => {
    if (fail[name]) throw new Error(name + ' failed: ' + value);
    if (during[name]) during[name]();
  };
  const sheet = {name: '競賽策略', getSheetId: () => 4242, getName: () => sheet.name};
  const book = {getSheetByName: name => (tab && name === sheet.name ? sheet : null), getSheets: () => (tab ? [sheet] : [])};
  const context = {
    Logger: {log: text => logs.push(String(text))},
    LockService: {getScriptLock: () => ({
      waitLock: () => { act('waitLock', ''); lock.held += 1; lock.taken += 1; },
      releaseLock: () => { lock.held -= 1; act('releaseLock', JSON.stringify(props)); },
    })},
    PropertiesService: {getScriptProperties: () => ({
      getProperty: key => { act('getProperty', JSON.stringify(props)); return Object.prototype.hasOwnProperty.call(props, key) ? props[key] : null; },
      setProperty: (key, value) => {
        act('setProperty', value); writes.push('set ' + key); props[key] = value;
        act('afterWrite', value);                      // the service stored it and then failed
      },
    })},
    Utilities: {newBlob: text => ({getBytes: () => Array.from(Buffer.from(text, 'utf8'))})},
    SpreadsheetApp: {getActiveSpreadsheet: () => book},
  };
  vm.createContext(context);
  vm.runInContext(source('google_ledger_receiver.gs'), context);     // one script project: the setup uses its rule
  vm.runInContext(source('setup_competition_sheet_id.gs'), context);
  return {run: () => context.setupOnceCompetitionSheetId(), context, props, sheet, book, writes, logs, fail, during, lock};
}

const registryOf = w => JSON.parse(w.props[REGISTRY]);
const quiet = err => !String(err.message).includes('zzleak');

let w = world();
let done = w.run();
assert.deepStrictEqual([done.registration, done.sheet_id], ['written', 4242]);
assert.deepStrictEqual(registryOf(w), {...PROD, [SOURCE]: {...ENTRY, sheet_id: 4242}});
assert.deepStrictEqual(w.writes, ['set ' + REGISTRY]);
assert.deepStrictEqual([w.lock.held, w.lock.taken], [0, 1]);
assert.ok(!w.logs.join('').includes('zzleak'));

// after a rename the receiver still finds the tab, by project and by source
w.sheet.name = '改名後';
assert.strictEqual(w.context.registeredSourceForProject(w.book, 'btc-competition').source.sheet_id, 4242);
assert.strictEqual(w.context.resolveRegisteredSheet(w.book, registryOf(w)[SOURCE]), w.sheet);

// run again: nothing is written
w.sheet.name = '競賽策略';
done = w.run();
assert.strictEqual(done.registration, 'unchanged');
assert.strictEqual(w.writes.length, 1);

const bad = {
  'no registry': {registry: null},
  'broken registry': {registry: '{"x": "zzleak-broken'},
  'registry is a list': {registry: '[]'},
  'not the production registry': {registry: {'eth-dual-ema-prod': ETH}},
  'another project under this source': {registry: {[SOURCE]: {...ENTRY, project_id: 'x'}}},
  'no secret in the entry': {registry: {[SOURCE]: {project_id: 'btc-competition', sheet_name: '競賽策略'}}},
  'no tab': {tab: false},
  'other tab name registered': {registry: {[SOURCE]: {...ENTRY, sheet_name: '別的分頁'}}},
  'other id registered': {registry: {[SOURCE]: {...ENTRY, sheet_id: 1}}},
  'second source elsewhere': {registry: {...PROD, 'btc-competition-x': {...ENTRY, sheet_name: '別的分頁'}}},
  'too big': {registry: {...PROD, filler: {note: 'x'.repeat(9000)}}},
};
for (const [name, options] of Object.entries(bad)) {
  w = world(options);
  const before = JSON.stringify(w.props);
  assert.throws(() => w.run(), quiet, name);
  assert.strictEqual(JSON.stringify(w.props), before, name);
  assert.deepStrictEqual([w.writes, w.lock.held], [[], 0], name);
  assert.ok(!w.logs.join('').includes('zzleak'), name);
}

// a registry edited while the run is going is left alone
w = world();
let reads = 0;
w.during.getProperty = () => { reads += 1; if (reads === 2) w.props[REGISTRY] = JSON.stringify({...PROD, late: ETH}); };
assert.throws(() => w.run(), quiet);
assert.deepStrictEqual(w.writes, []);

// a service's own error is not passed on
for (const name of ['waitLock', 'getProperty', 'setProperty']) {
  w = world();
  w.fail[name] = true;
  assert.throws(() => w.run(), quiet, name);
  assert.strictEqual(w.lock.held, 0, name);
}
w = world();
w.fail.releaseLock = true;
assert.strictEqual(w.run().registration, 'written');
assert.ok(!w.logs.join('').includes('zzleak'));

// the write is stored but the service still fails: reported as written, because the property says so
w = world();
w.fail.afterWrite = true;
assert.strictEqual(w.run().registration, 'written');
assert.strictEqual(registryOf(w)[SOURCE].sheet_id, 4242);

// the write is not stored: said so, and nothing changed
w = world();
w.fail.setProperty = true;
assert.throws(() => w.run(), err => quiet(err) && err.message.includes('沒有改變'));
assert.deepStrictEqual(registryOf(w), PROD);

// it cannot be told: said so (the read back fails, or shows something else)
for (const readBack of [() => { throw new Error('zzleak'); }, props => { props[REGISTRY] = '{}'; }]) {
  w = world();
  w.fail.setProperty = true;
  let reads = 0;
  w.during.getProperty = () => { reads += 1; if (reads === 3) readBack(w.props); };
  assert.throws(() => w.run(), err => quiet(err) && err.message.includes('結果不明'));
}

// a log that fails after the write does not turn a written registration into an error
w = world();
w.context.Logger.log = () => { throw new Error('zzleak'); };
assert.strictEqual(w.run().registration, 'written');

// the lock release and the log both fail: a settled write is still reported, and a refusal keeps its own words
w = world();
w.fail.releaseLock = true;
w.context.Logger.log = () => { throw new Error('zzleak'); };
assert.strictEqual(w.run().registration, 'written');
w = world({tab: false});
w.fail.releaseLock = true;
w.context.Logger.log = () => { throw new Error('zzleak'); };
assert.throws(() => w.run(), err => quiet(err) && err.message.includes('找不到分頁'));

console.log('apps_script_setup_competition_sheet_id ok');
