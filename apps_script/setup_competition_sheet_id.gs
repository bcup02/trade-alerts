/**
 * One-time change of the competition strategy's registration (project btc-competition) from its tab name to its tab id,
 * for the production spreadsheet.  Run setupOnceCompetitionSheetId() by hand in the Apps Script editor; it is never
 * routed from a request.
 *
 * It adds sheet_id to the existing source and changes nothing else: the secret, the allowed actions and sheet_name (from
 * then on only a label) stay.  The only write is the one Script Property GOOGLE_LEDGER_V2_SOURCES, and everything that
 * can be checked is checked before it.  Running it again changes nothing.  No secret is logged, and no service's own
 * error message is passed on: it might quote one.
 *
 * Operating condition: nobody edits the Script Properties by hand while it runs.  Properties have no compare-and-set,
 * so an edit landing between the last re-read and the write would be overwritten; the script lock only holds off
 * scripts that take it.  When the write itself fails, the property is read back and the outcome is stated as written,
 * not written, or unknown.
 */
const COMP_SHEET_ID_SETUP = {
  tab: '競賽策略',
  projectId: 'btc-competition',
  sourceId: 'btc-competition-wsl-prod',
  registryProperty: 'GOOGLE_LEDGER_V2_SOURCES',
  maxRegistryBytes: 9000,                            // Apps Script allows 9 KB for one property value
};

function setupOnceCompetitionSheetId() {
  let step = '取得指令碼鎖';
  let lock = null;
  let locked = false;
  const refuse = message => {
    const error = new Error(message);
    error.compSetup = true;                          // our own words, safe to show
    return error;
  };
  try {
    lock = LockService.getScriptLock();
    lock.waitLock(30000);
    locked = true;

    step = '讀取指令碼屬性';
    const properties = PropertiesService.getScriptProperties();
    const raw = properties.getProperty(COMP_SHEET_ID_SETUP.registryProperty);
    let registry = null;
    try {
      registry = JSON.parse(raw);
    } catch (err) {
      registry = null;                               // the parse error would quote the property, secrets and all
    }
    const isObject = value => !!value && typeof value === 'object' && !Array.isArray(value);
    const has = (object, name) => Object.prototype.hasOwnProperty.call(object, name);
    if (!isObject(registry)) throw refuse('指令碼屬性 ' + COMP_SHEET_ID_SETUP.registryProperty + ' 不存在或不是 JSON 物件，沒有改任何東西');
    const entry = has(registry, COMP_SHEET_ID_SETUP.sourceId) ? registry[COMP_SHEET_ID_SETUP.sourceId] : null;
    if (!isObject(entry) || entry.project_id !== COMP_SHEET_ID_SETUP.projectId || !validRegistration(entry)) {
      throw refuse('沒有可用的來源 ' + COMP_SHEET_ID_SETUP.sourceId + '（不像正式機試算表，或登記和預期不同），沒有改任何東西');
    }

    step = '讀取分頁';
    const book = SpreadsheetApp.getActiveSpreadsheet();
    const tab = book.getSheetByName(COMP_SHEET_ID_SETUP.tab);
    if (!tab) throw refuse('找不到分頁：' + COMP_SHEET_ID_SETUP.tab + '，沒有改任何東西');
    const sheetId = tab.getSheetId();

    step = '檢查來源登記';
    if (has(entry, 'sheet_id')) {
      if (entry.sheet_id !== sheetId) throw refuse('來源已登記別的分頁編號，請人工核對；沒有改任何東西');
    } else if (entry.sheet_name !== COMP_SHEET_ID_SETUP.tab) {
      throw refuse('來源目前登記的分頁名稱和預期不同，請人工核對；沒有改任何東西');
    }
    Object.keys(registry).forEach(id => {
      const other = registry[id];
      if (id === COMP_SHEET_ID_SETUP.sourceId || !isObject(other) || other.project_id !== COMP_SHEET_ID_SETUP.projectId) return;
      const same = has(other, 'sheet_id') ? other.sheet_id === sheetId : other.sheet_name === COMP_SHEET_ID_SETUP.tab;
      if (!same) throw refuse('另一個來源把這個專案登記到別的分頁，沒有改任何東西');
    });

    const changed = !has(entry, 'sheet_id');
    if (changed) {
      // changed in place: copying the registry would drop a source whose name an object treats specially
      entry.sheet_id = sheetId;
      if (!validRegistration(entry)) throw refuse('加上分頁編號後接收端不會接受，請人工核對；沒有改任何東西');
      const next = JSON.stringify(registry);
      if (Utilities.newBlob(next).getBytes().length > COMP_SHEET_ID_SETUP.maxRegistryBytes) {
        throw refuse('加入後 ' + COMP_SHEET_ID_SETUP.registryProperty + ' 超過單一屬性的容量，沒有改任何東西');
      }
      step = '寫來源登記';
      if (properties.getProperty(COMP_SHEET_ID_SETUP.registryProperty) !== raw) {
        throw refuse(COMP_SHEET_ID_SETUP.registryProperty + ' 在執行中被改過，沒有寫登記；確認沒有人在改之後再執行一次');
      }
      try {
        properties.setProperty(COMP_SHEET_ID_SETUP.registryProperty, next);
      } catch (err) {
        // the service may fail after it stored the value: say which it was, from the property itself
        let now = null;
        try {
          now = properties.getProperty(COMP_SHEET_ID_SETUP.registryProperty);
        } catch (again) {
          now = null;
        }
        if (now !== next) {
          throw refuse(now === raw
            ? '寫入失敗，來源登記沒有改變；請再執行一次'
            : '寫入結果不明：請到指令碼屬性人工核對 ' + COMP_SHEET_ID_SETUP.registryProperty + '，核對前不要重跑');
        }
      }
    }

    const done = {registration: changed ? 'written' : 'unchanged', source_id: COMP_SHEET_ID_SETUP.sourceId, sheet_id: sheetId};
    try {
      Logger.log(JSON.stringify(done));
    } catch (err) {
      // the registration is already settled: a log that fails must not report it as not done
    }
    return done;
  } catch (err) {
    if (err && err.compSetup) throw err;
    throw new Error('設定沒有完成，停在「' + step + '」（原始錯誤不轉述，避免帶出密鑰）。請再執行一次；仍失敗就回報停在哪一步');
  } finally {
    if (locked) {
      try {
        lock.releaseLock();
      } catch (err) {
        // the lock ends with the run anyway; letting this out would pass on a service's message and hide our own
        try {
          Logger.log('指令碼鎖沒有正常釋放（執行結束時會自動釋放）');
        } catch (again) {
          // nothing here may replace the result or the error already on its way out
        }
      }
    }
  }
}
