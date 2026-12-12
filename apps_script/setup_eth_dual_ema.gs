/**
 * One-time sheet setup for the ETH dual-EMA strategy (project eth-dual-ema), for the production spreadsheet.
 * Run setupOnceEthDualEma() by hand in the Apps Script editor; it is never routed from a request.  Safe to run again.
 *
 * Before the first run: add the Script Property ETH_DUAL_EMA_HMAC_SECRET with the secret the host holds
 * (GOOGLE_LEDGER_V2_HMAC_SECRET, at least 32 characters).  The function moves it into GOOGLE_LEDGER_V2_SOURCES and
 * deletes the property.  The secret is never logged.  Running it again with that property set replaces the secret.
 *
 * It does two things: puts the header row on the empty strategy tab (copied from another strategy tab, format and all),
 * and registers the source by the tab's fixed id.  Nothing else in the registry or the spreadsheet is changed.
 */
const ETH_SETUP = {
  tab: 'ETH雙均線組合',
  headerFrom: '競賽策略',
  projectId: 'eth-dual-ema',
  sourceId: 'eth-dual-ema-prod',
  secretProperty: 'ETH_DUAL_EMA_HMAC_SECRET',
  registryProperty: 'GOOGLE_LEDGER_V2_SOURCES',
};

function setupOnceEthDualEma() {
  const lock = LockService.getScriptLock();
  lock.waitLock(30000);
  try {
    const properties = PropertiesService.getScriptProperties();
    const book = SpreadsheetApp.getActiveSpreadsheet();
    const tab = book.getSheetByName(ETH_SETUP.tab);
    const from = book.getSheetByName(ETH_SETUP.headerFrom);
    if (!tab) throw new Error('找不到分頁：' + ETH_SETUP.tab);
    if (!from || from.getLastRow() < 1) throw new Error('找不到可抄欄位列的分頁：' + ETH_SETUP.headerFrom);

    // Everything is checked before anything is written.
    let registry;
    try {
      registry = JSON.parse(properties.getProperty(ETH_SETUP.registryProperty));
    } catch (err) {
      registry = null;                       // the parse error would quote the property, secrets and all
    }
    if (!registry || typeof registry !== 'object' || Array.isArray(registry)) {
      throw new Error('指令碼屬性 ' + ETH_SETUP.registryProperty + ' 不存在或不是 JSON 物件，沒有改任何東西');
    }
    const existing = Object.prototype.hasOwnProperty.call(registry, ETH_SETUP.sourceId) ? registry[ETH_SETUP.sourceId] : null;
    if (existing && existing.project_id !== ETH_SETUP.projectId) throw new Error('來源 ' + ETH_SETUP.sourceId + ' 已登記給別的專案');
    const given = (properties.getProperty(ETH_SETUP.secretProperty) || '').trim();
    if (given && given.length < 32) throw new Error(ETH_SETUP.secretProperty + ' 少於 32 個字元');
    const secret = given || (existing && existing.hmac_secret);
    if (!secret) throw new Error('請先在指令碼屬性填 ' + ETH_SETUP.secretProperty);

    const width = from.getLastColumn();
    const wanted = from.getRange(1, 1, 1, width).getValues()[0];
    const empty = tab.getLastRow() === 0;
    if (!empty && JSON.stringify(tab.getRange(1, 1, 1, width).getValues()[0]) !== JSON.stringify(wanted)) {
      throw new Error('分頁 ' + ETH_SETUP.tab + ' 已有內容，但第一列和 ' + ETH_SETUP.headerFrom + ' 的欄位列不同，沒有改任何東西');
    }

    if (empty) {
      from.getRange(1, 1, 1, width).copyTo(tab.getRange(1, 1));
      tab.setFrozenRows(from.getFrozenRows());
    }
    registry[ETH_SETUP.sourceId] = {hmac_secret: secret, project_id: ETH_SETUP.projectId, sheet_id: tab.getSheetId()};
    properties.setProperty(ETH_SETUP.registryProperty, JSON.stringify(registry));
    properties.deleteProperty(ETH_SETUP.secretProperty);

    const done = {header: empty ? 'written' : 'already there', source_id: ETH_SETUP.sourceId, sheet_id: tab.getSheetId(),
      sources: Object.keys(registry).sort()};
    Logger.log(JSON.stringify(done));
    return done;
  } finally {
    lock.releaseLock();
  }
}
