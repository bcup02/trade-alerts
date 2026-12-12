/**
 * One-time sheet setup for the ETH dual-EMA strategy (project eth-dual-ema), for the production spreadsheet.
 * Run setupOnceEthDualEma() by hand in the Apps Script editor; it is never routed from a request.
 *
 * Before the first run: add the Script Property ETH_DUAL_EMA_HMAC_SECRET with the secret the host holds
 * (GOOGLE_LEDGER_V2_HMAC_SECRET, at least 32 characters).  The function moves it into GOOGLE_LEDGER_V2_SOURCES and
 * deletes the property.  Running it again with that property set replaces the secret, and nothing else of the entry.
 * While it runs, nobody else may edit the Script Properties (the lock below only holds off this function itself).
 *
 * It puts the header row on the empty strategy tab (copied from another strategy tab, format and frozen rows) and then
 * registers the source by the tab's fixed id.  Everything that can be checked is checked before anything is written.
 * The registration is written last, so the receiver accepts nothing from this source until the tab is ready, and a run
 * that stopped half way is finished by running it again.  No secret is logged, and no service's own error message is
 * passed on: it might quote what it was given.
 */
const ETH_SETUP = {
  tab: 'ETH雙均線組合',
  headerFrom: '競賽策略',
  headerWidth: 21,                                   // the shared A~U ledger columns
  projectId: 'eth-dual-ema',
  sourceId: 'eth-dual-ema-prod',
  productionSource: 'btc-competition-wsl-prod',      // only the production registry has it: not the DEV spreadsheet
  secretProperty: 'ETH_DUAL_EMA_HMAC_SECRET',
  registryProperty: 'GOOGLE_LEDGER_V2_SOURCES',
  maxRegistryBytes: 9000,                            // Apps Script allows 9 KB for one property value
};

function setupOnceEthDualEma() {
  let step = '取得指令碼鎖';
  let lock = null;
  let locked = false;
  const refuse = message => {
    const error = new Error(message);
    error.ethSetup = true;                           // our own words, safe to show
    return error;
  };
  try {
    lock = LockService.getScriptLock();
    lock.waitLock(30000);
    locked = true;

    step = '讀取指令碼屬性';
    const properties = PropertiesService.getScriptProperties();
    const raw = properties.getProperty(ETH_SETUP.registryProperty);
    const given = (properties.getProperty(ETH_SETUP.secretProperty) || '').trim();
    let registry = null;
    try {
      registry = JSON.parse(raw);
    } catch (err) {
      registry = null;                               // the parse error would quote the property, secrets and all
    }
    const isObject = value => !!value && typeof value === 'object' && !Array.isArray(value);
    const has = (object, name) => Object.prototype.hasOwnProperty.call(object, name);
    if (!isObject(registry)) throw refuse('指令碼屬性 ' + ETH_SETUP.registryProperty + ' 不存在或不是 JSON 物件，沒有改任何東西');
    if (!has(registry, ETH_SETUP.productionSource)) {
      throw refuse('這份來源登記沒有 ' + ETH_SETUP.productionSource + '，不像正式機試算表，沒有改任何東西');
    }
    if (given && given.length < 32) throw refuse(ETH_SETUP.secretProperty + ' 少於 32 個字元，沒有改任何東西');

    step = '讀取分頁';
    const book = SpreadsheetApp.getActiveSpreadsheet();
    const tab = book.getSheetByName(ETH_SETUP.tab);
    const from = book.getSheetByName(ETH_SETUP.headerFrom);
    if (!tab) throw refuse('找不到分頁：' + ETH_SETUP.tab);
    if (!from || from.getLastRow() < 1 || from.getLastColumn() < ETH_SETUP.headerWidth) {
      throw refuse('找不到可抄欄位列的分頁：' + ETH_SETUP.headerFrom);
    }
    const header = sheet => sheet.getRange(1, 1, 1, ETH_SETUP.headerWidth).getValues()[0];
    const wanted = header(from);
    if (wanted[0] !== 'trade_id') throw refuse(ETH_SETUP.headerFrom + ' 的第一列不是欄位列，沒有改任何東西');
    const empty = tab.getLastRow() === 0;
    if (!empty && JSON.stringify(header(tab)) !== JSON.stringify(wanted)) {
      throw refuse('分頁 ' + ETH_SETUP.tab + ' 已有內容，但第一列和 ' + ETH_SETUP.headerFrom + ' 的欄位列不同，沒有改任何東西');
    }
    const sheetId = tab.getSheetId();

    step = '檢查來源登記';
    Object.keys(registry).forEach(id => {
      const other = registry[id];
      if (id !== ETH_SETUP.sourceId && isObject(other) && other.project_id === ETH_SETUP.projectId && other.sheet_id !== sheetId) {
        throw refuse('另一個來源 ' + id + ' 把這個專案登記到別的分頁，沒有改任何東西');
      }
    });
    const existing = has(registry, ETH_SETUP.sourceId) ? registry[ETH_SETUP.sourceId] : null;
    if (has(registry, ETH_SETUP.sourceId)
        && !(isObject(existing) && existing.project_id === ETH_SETUP.projectId && existing.sheet_id === sheetId
             && typeof existing.hmac_secret === 'string' && existing.hmac_secret.length >= 32)) {
      throw refuse('已有來源 ' + ETH_SETUP.sourceId + '，但專案、分頁或密鑰和預期不同，請人工核對；沒有改任何東西');
    }
    const secret = given || (existing && existing.hmac_secret);
    if (!secret) throw refuse('請先在指令碼屬性填 ' + ETH_SETUP.secretProperty);
    // an entry that is there keeps every field it has (its allowed_actions above all); only the secret may be replaced
    const entry = existing ? Object.assign({}, existing, {hmac_secret: secret})
      : {hmac_secret: secret, project_id: ETH_SETUP.projectId, sheet_id: sheetId};
    const changed = !existing || existing.hmac_secret !== secret;
    const next = JSON.stringify(Object.assign({}, registry, {[ETH_SETUP.sourceId]: entry}));
    if (changed && Utilities.newBlob(next).getBytes().length > ETH_SETUP.maxRegistryBytes) {
      throw refuse('加入後 ' + ETH_SETUP.registryProperty + ' 超過單一屬性的容量，沒有改任何東西');
    }

    step = '寫欄位列';
    if (empty) from.getRange(1, 1, 1, ETH_SETUP.headerWidth).copyTo(tab.getRange(1, 1));
    step = '凍結欄位列';
    if (tab.getFrozenRows() < from.getFrozenRows()) tab.setFrozenRows(from.getFrozenRows());
    SpreadsheetApp.flush();

    step = '寫來源登記';
    if (properties.getProperty(ETH_SETUP.registryProperty) !== raw) {
      throw refuse(ETH_SETUP.registryProperty + ' 在執行中被改過，沒有寫登記；確認沒有人在改之後再執行一次');
    }
    if (changed) properties.setProperty(ETH_SETUP.registryProperty, next);
    step = '刪除暫存密鑰屬性';
    properties.deleteProperty(ETH_SETUP.secretProperty);

    const done = {header: empty ? 'written' : 'already there', registration: changed ? 'written' : 'unchanged',
      source_id: ETH_SETUP.sourceId, sheet_id: sheetId, sources: Object.keys(JSON.parse(next)).sort()};
    Logger.log(JSON.stringify(done));
    return done;
  } catch (err) {
    if (err && err.ethSetup) throw err;
    throw new Error('設定沒有完成，停在「' + step + '」（原始錯誤不轉述，避免帶出密鑰）。請再執行一次；仍失敗就回報停在哪一步');
  } finally {
    if (locked) lock.releaseLock();
  }
}
