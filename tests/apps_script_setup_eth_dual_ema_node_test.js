// setupOnceEthDualEma: header on the empty tab, source registered by sheet id, the rest of the registry untouched,
// nothing written when a check fails, and no secret in any log line or error.
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');

const SECRET = 'zzleak-' + 'a'.repeat(40);
const OTHER = {hmac_secret: 'zzleak-other', project_id: 'btc-competition', sheet_name: '競賽策略'};
const HEADER = ['trade_id', 'execution_mode', 'symbol'];

function world({registry = {'btc-competition-wsl-prod': OTHER}, given = SECRET, ethRows = [], tabs = true} = {}) {
  const props = {};
  if (registry !== null) props.GOOGLE_LEDGER_V2_SOURCES = typeof registry === 'string' ? registry : JSON.stringify(registry);
  if (given !== null) props.ETH_DUAL_EMA_HMAC_SECRET = given;
  const eth = {id: 4242, rows: ethRows.map(r => r.slice()), frozen: 0};
  const from = {id: 1, rows: [HEADER.slice(), ['T-1', 'LIVE', 'BTCUSDT']], frozen: 1};
  const writes = [], logs = [];
  const api = sheet => ({
    sheet,
    getSheetId: () => sheet.id,
    getLastRow: () => sheet.rows.length,
    getLastColumn: () => Math.max(0, ...sheet.rows.map(r => r.length)),
    getFrozenRows: () => sheet.frozen,
    setFrozenRows: n => { writes.push('freeze'); sheet.frozen = n; },
    getRange: (row, column, height = 1, width = 1) => ({
      sheet, row, column,
      getValues: () => Array.from({length: height}, (_, i) => Array.from({length: width}, (_, j) => (sheet.rows[row - 1 + i] || [])[column - 1 + j] ?? '')),
      copyTo: target => {
        writes.push('copy');
        target.sheet.rows[target.row - 1] = Array.from({length: width}, (_, j) => sheet.rows[row - 1][column - 1 + j]);
      },
    }),
  });
  const context = {JSON, Object, Array, Error, Math,
    Logger: {log: text => logs.push(String(text))},
    LockService: {getScriptLock: () => ({waitLock: () => {}, releaseLock: () => {}})},
    PropertiesService: {getScriptProperties: () => ({
      getProperty: key => Object.prototype.hasOwnProperty.call(props, key) ? props[key] : null,
      setProperty: (key, value) => { writes.push('set ' + key); props[key] = value; },
      deleteProperty: key => { delete props[key]; },
    })},
    SpreadsheetApp: {getActiveSpreadsheet: () => ({getSheetByName: name => {
      if (!tabs && name === 'ETH雙均線組合') return null;
      return name === 'ETH雙均線組合' ? api(eth) : name === '競賽策略' ? api(from) : null;
    }})},
  };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(__dirname + '/../apps_script/setup_eth_dual_ema.gs', 'utf8'), context);
  return {run: () => context.setupOnceEthDualEma(), props, eth, writes, logs};
}

const registryOf = w => JSON.parse(w.props.GOOGLE_LEDGER_V2_SOURCES);
const entry = secret => ({hmac_secret: secret, project_id: 'eth-dual-ema', sheet_id: 4242});

// first run
let w = world();
assert.strictEqual(w.run().header, 'written');
assert.deepStrictEqual(w.eth.rows, [HEADER]);
assert.strictEqual(w.eth.frozen, 1);
assert.deepStrictEqual(registryOf(w), {'btc-competition-wsl-prod': OTHER, 'eth-dual-ema-prod': entry(SECRET)});
assert.ok(!('ETH_DUAL_EMA_HMAC_SECRET' in w.props));
assert.ok(!w.logs.join('').includes('zzleak'));

// run again without the property: same registry, header not rewritten
const writesBefore = w.writes.filter(x => x === 'copy').length;
assert.strictEqual(w.run().header, 'already there');
assert.strictEqual(w.writes.filter(x => x === 'copy').length, writesBefore);
assert.deepStrictEqual(registryOf(w)['eth-dual-ema-prod'], entry(SECRET));

// a new secret replaces the old one
const next = 'zzleak-' + 'b'.repeat(40);
w.props.ETH_DUAL_EMA_HMAC_SECRET = next;
w.run();
assert.deepStrictEqual(registryOf(w)['eth-dual-ema-prod'], entry(next));

// every failed check writes nothing and says nothing secret
for (const [name, options] of Object.entries({
  'no registry': {registry: null},
  'broken registry': {registry: '{"x": "zzleak-broken'},
  'registry is a list': {registry: '[]'},
  'no secret': {given: null},
  'short secret': {given: 'zzleak-short'},
  'no tab': {tabs: false},
  'other header': {ethRows: [['something', 'else']]},
  'taken source id': {registry: {'eth-dual-ema-prod': {hmac_secret: 'zzleak-x', project_id: 'another', sheet_id: 1}}},
})) {
  const bad = world(options);
  const before = JSON.stringify(bad.props);
  assert.throws(() => bad.run(), err => !String(err.message).includes('zzleak'), name);
  assert.deepStrictEqual(bad.writes, [], name);
  assert.strictEqual(JSON.stringify(bad.props), before, name);
}

console.log('apps_script_setup_eth_dual_ema_node_test: ok');
