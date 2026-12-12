// setupOnceEthDualEma: header on the empty tab, source registered by sheet id in a form the receiver accepts, nothing
// else in the registry touched, nothing written when a check fails, a run stopped half way finished by the next one,
// and no secret in any log line or error -- a service's own error included.
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');

const SECRET = 'zzleak-' + 'a'.repeat(40);
const NEXT = 'zzleak-' + 'b'.repeat(40);
const OTHER = {hmac_secret: 'zzleak-other', project_id: 'btc-competition', sheet_name: '競賽策略'};
const PROD = {'btc-competition-wsl-prod': OTHER};
const HEADER = ['trade_id', ...Array.from({length: 20}, (_, i) => 'col' + (i + 2))];
const REGISTRY = 'GOOGLE_LEDGER_V2_SOURCES';
const TEMP = 'ETH_DUAL_EMA_HMAC_SECRET';
const entry = (secret, more = {}) => ({hmac_secret: secret, project_id: 'eth-dual-ema', sheet_id: 4242, ...more});
const source = name => fs.readFileSync(__dirname + '/../apps_script/' + name, 'utf8');

function world({registry = PROD, given = SECRET, ethRows = [], tabs = true, fromRows = null, more = {}} = {}) {
  const props = {...more};
  if (registry !== null) props[REGISTRY] = typeof registry === 'string' ? registry : JSON.stringify(registry);
  if (given !== null) props[TEMP] = given;
  const eth = {id: 4242, rows: ethRows.map(r => r.slice()), frozen: 0};
  const from = {id: 1, rows: fromRows || [HEADER.slice(), ['T-1', 'LIVE', 'BTCUSDT']], frozen: 1};
  const writes = [], logs = [], fail = {}, during = {}, lock = {held: 0, taken: 0};
  const act = (name, value) => {                       // a service call that may be made to fail, quoting its input
    if (fail[name]) throw new Error(name + ' failed: ' + value);
    if (during[name]) during[name]();
  };
  const api = sheet => ({
    sheet,
    getSheetId: () => sheet.id,
    getLastRow: () => sheet.rows.length,
    getLastColumn: () => Math.max(0, ...sheet.rows.map(r => r.length)),
    getFrozenRows: () => sheet.frozen,
    setFrozenRows: n => { act('setFrozenRows', JSON.stringify(props)); writes.push('freeze'); sheet.frozen = n; },
    getRange: (row, column, height = 1, width = 1) => ({
      sheet, row, column,
      getValues: () => Array.from({length: height}, (_, i) => Array.from({length: width}, (_, j) => (sheet.rows[row - 1 + i] || [])[column - 1 + j] ?? '')),
      copyTo: target => {
        act('copyTo', JSON.stringify(props));
        writes.push('copy');
        target.sheet.rows[target.row - 1] = Array.from({length: width}, (_, j) => sheet.rows[row - 1][column - 1 + j]);
      },
    }),
  });
  const context = {
    Logger: {log: text => logs.push(String(text))},
    LockService: {getScriptLock: () => ({
      waitLock: () => { act('waitLock', ''); lock.held += 1; lock.taken += 1; },
      releaseLock: () => { lock.held -= 1; act('releaseLock', JSON.stringify(props)); },
    })},
    PropertiesService: {getScriptProperties: () => ({
      getProperty: key => { act('getProperty', JSON.stringify(props)); return Object.prototype.hasOwnProperty.call(props, key) ? props[key] : null; },
      setProperty: (key, value) => { act('setProperty', value); writes.push('set ' + key); props[key] = value; },
      deleteProperty: key => { act('deleteProperty', props[key]); delete props[key]; },
      getProperties: () => { act('getProperties', JSON.stringify(props)); return {...props}; },
    })},
    Utilities: {newBlob: text => ({getBytes: () => Array.from(Buffer.from(text, 'utf8'))})},
    SpreadsheetApp: {flush: () => act('flush', ''), getActiveSpreadsheet: () => ({getSheetByName: name => {
      if (!tabs && name === 'ETH雙均線組合') return null;
      return name === 'ETH雙均線組合' ? api(eth) : name === '競賽策略' ? api(from) : null;
    }})},
  };
  vm.createContext(context);
  vm.runInContext(source('google_ledger_receiver.gs'), context);     // one script project: the setup uses its rule
  vm.runInContext(source('setup_eth_dual_ema.gs'), context);
  return {run: () => context.setupOnceEthDualEma(), context, props, eth, writes, logs, fail, during, lock};
}

const registryOf = w => JSON.parse(w.props[REGISTRY]);
const quiet = err => !String(err.message).includes('zzleak');

// first run; the receiver, loaded beside it, accepts what was written
let w = world();
let done = w.run();
assert.deepStrictEqual([done.header, done.registration], ['written', 'written']);
assert.deepStrictEqual(w.eth.rows, [HEADER]);
assert.strictEqual(w.eth.frozen, 1);
assert.deepStrictEqual(registryOf(w), {...PROD, 'eth-dual-ema-prod': entry(SECRET)});
assert.ok(!(TEMP in w.props));
assert.ok(!w.logs.join('').includes('zzleak'));
assert.deepStrictEqual([w.lock.held, w.lock.taken], [0, 1]);
assert.strictEqual(w.context.validRegistration(registryOf(w)['eth-dual-ema-prod']), true);
assert.strictEqual(w.context.sourceRegistration('eth-dual-ema-prod').sheet_id, 4242);
assert.ok(!source('google_ledger_receiver.gs').match(/ETH_SETUP|setupOnceEthDualEma/));

// run again without the property: nothing is written
const before = w.writes.length;
done = w.run();
assert.deepStrictEqual([done.header, done.registration], ['already there', 'unchanged']);
assert.strictEqual(w.writes.length, before);

// a new secret replaces the old one and nothing else of the entry
w = world({registry: {...PROD, 'eth-dual-ema-prod': entry(SECRET, {allowed_actions: ['read_reconciliation_v2'], sheet_name: 'label'})},
  given: NEXT, ethRows: [HEADER]});
w.run();
assert.deepStrictEqual(registryOf(w)['eth-dual-ema-prod'], entry(NEXT, {allowed_actions: ['read_reconciliation_v2'], sheet_name: 'label'}));
assert.deepStrictEqual(registryOf(w)['btc-competition-wsl-prod'], OTHER);

// every failed check writes nothing, releases the lock and says nothing secret
const bad = {
  'no registry': {registry: null},
  'broken registry': {registry: '{"x": "zzleak-broken'},
  'registry is a list': {registry: '[]'},
  'not the production registry': {registry: {'eth-dual-ema-dev': entry(SECRET)}},
  'no secret': {given: null},
  'short secret': {given: 'zzleak-short'},
  'no tab': {tabs: false},
  'other header': {ethRows: [['something', 'else']]},
  'source tab is narrow': {fromRows: [HEADER.slice(0, 5)]},
  'source tab has no header': {fromRows: [HEADER.map(x => x === 'trade_id' ? 'T-9' : x)]},
  'entry is another project': {registry: {...PROD, 'eth-dual-ema-prod': entry(SECRET, {project_id: 'another'})}},
  'entry is another tab': {registry: {...PROD, 'eth-dual-ema-prod': entry(SECRET, {sheet_id: 1})}},
  'entry is by name': {registry: {...PROD, 'eth-dual-ema-prod': {hmac_secret: SECRET, project_id: 'eth-dual-ema', sheet_name: 'ETH雙均線組合'}}},
  'entry secret is short': {registry: {...PROD, 'eth-dual-ema-prod': entry('zzleak-short')}},
  'entry secret is no text': {registry: {...PROD, 'eth-dual-ema-prod': entry(12345678901234567890)}},
  'entry is null': {registry: {...PROD, 'eth-dual-ema-prod': null}},
  'project bound elsewhere by another source': {registry: {...PROD, 'eth-old': entry(SECRET, {sheet_id: 7})}},
  'entry label is no text': {registry: {...PROD, 'eth-dual-ema-prod': entry(SECRET, {sheet_name: 123})}},
  'entry label is no text, new secret': {registry: {...PROD, 'eth-dual-ema-prod': entry(SECRET, {sheet_name: 123})}, given: NEXT},
  'entry actions are no list': {registry: {...PROD, 'eth-dual-ema-prod': entry(SECRET, {allowed_actions: 'append_open_v2'})}},
  'all properties together would be too large': {more: {another: 'x'.repeat(449900)}},
  'registry would be too large': {registry: {...PROD, big: {hmac_secret: 'zzleak', project_id: 'p', sheet_name: '大'.repeat(2950)}}},
};
for (const [name, options] of Object.entries(bad)) {
  const b = world(options);
  const was = JSON.stringify(b.props);
  assert.throws(() => b.run(), quiet, name);
  assert.deepStrictEqual(b.writes, [], name);
  assert.strictEqual(JSON.stringify(b.props), was, name);
  assert.strictEqual(b.lock.held, 0, name);
}

// a service fails, quoting what it was given: the message is ours, and running again finishes the work
for (const name of ['waitLock', 'getProperty', 'getProperties', 'copyTo', 'setFrozenRows', 'flush', 'setProperty', 'deleteProperty']) {
  const b = world();
  b.fail[name] = true;
  assert.throws(() => b.run(), err => quiet(err) && err.message.includes('設定沒有完成'), name);
  assert.strictEqual(b.lock.held, 0, name);
  delete b.fail[name];
  b.run();
  assert.deepStrictEqual(b.eth.rows, [HEADER], name);
  assert.strictEqual(b.eth.frozen, 1, name);
  assert.deepStrictEqual(registryOf(b), {...PROD, 'eth-dual-ema-prod': entry(SECRET)}, name);
  assert.ok(!(TEMP in b.props), name);
}

// releasing the lock fails: after a run that worked it changes nothing, after one that did not the reason still shows
w = world();
w.fail.releaseLock = true;
assert.strictEqual(w.run().registration, 'written');
assert.ok(!w.logs.join('').includes('zzleak'));
w = world({given: null});
w.fail.releaseLock = true;
assert.throws(() => w.run(), err => quiet(err) && err.message.includes(TEMP));

// a source whose name an object treats specially stays, and so does such a field of the entry that is there
const odd = '{"btc-competition-wsl-prod":' + JSON.stringify(OTHER) + ',"__proto__":{"project_id":"odd"},"eth-dual-ema-prod":{"__proto__":{"k":1},'
  + JSON.stringify(entry(SECRET)).slice(1) + '}';
w = world({registry: odd, given: NEXT, ethRows: [HEADER]});
w.run();
assert.strictEqual(w.props[REGISTRY], odd.replace(SECRET, NEXT));

// someone edits the registry while it runs: theirs stays, ours is not written, and the next run adds ours to theirs
w = world();
const theirs = {...PROD, added: {hmac_secret: 'zzleak-new', project_id: 'x', sheet_id: 9}};
w.during.flush = () => { w.props[REGISTRY] = JSON.stringify(theirs); };
assert.throws(() => w.run(), err => quiet(err) && err.message.includes('被改過'));
assert.deepStrictEqual(registryOf(w), theirs);
assert.ok(TEMP in w.props);
delete w.during.flush;
w.run();
assert.deepStrictEqual(registryOf(w), {...theirs, 'eth-dual-ema-prod': entry(SECRET)});

console.log('apps_script_setup_eth_dual_ema_node_test: ok');
