# PR #442 審閱歸檔：ETH 分頁欄位列的比對範本改用「加密策略」分頁

- PR：bcup02/trade-alerts #442
- base：`7d884f69dc5772818cb79ca5e4e0fefe08152510`；head：`eaaa310a6ff8a85b5d7308292a49ddbac4e667e7`
- squash：`270157d298e0f4c5a82011cf8f44b647e64c0788`
- 審閱：ChatGPT 2 輪，第 2 輪 **PASS**
- CI：run 48959509762，1795 passed；Node 測試通過

## 內容
`apps_script/setup_eth_dual_ema.gs` 的 `headerFrom` 由「競賽策略」改為「加密策略」，測試的模擬分頁名同步。「競賽策略」分頁是現貨成交格式，不是標準 21 欄。

## 各輪
1. BLOCK：範本欄位未完整驗證（缺兩個分頁 A1:U1 的證據）。
2. PASS：PR 說明補上 21 欄逐欄對照；head 不變。

## 事後審閱
這行改動在審閱前已經使用者同意推上正式機指令碼（原版比對失敗、沒有寫入任何內容）。這是單次同意，不是常設授權。

## 教訓
- 拿既有分頁當範本前，先讀它的第一列並對照接收端契約。
- 「只有欄位列」的分頁用 `list_by_sheet` 讀起來是空的，不能據此說分頁是空的。
- 動手做「新增分頁」前先問使用者是否已經建好。

## 部署
已用 clasp 推到正式機指令碼；Web App 部署版本未變。使用者回報 `setupOnceEthDualEma` 執行成功。
