# PR #440 審閱歸檔：ETH雙均線組合的一次性 Apps Script 設定函式

- PR：bcup02/trade-alerts #440
- base：`87c029ecf9d2d682b68ea7e056092822f830f639`；head：`4c56ca98be67e34e2e8e3718a47fec41a6a58113`
- squash：`fb298920af99d78f594cf6490c5fb8a88cf21ac3`
- 審閱：ChatGPT 4 輪，第 4 輪 **PASS**
- CI：run 48944712137，1795 passed；Node 測試通過

## 內容
`apps_script/setup_eth_dual_ema.gs` 的 `setupOnceEthDualEma()`：空分頁抄 21 欄欄位列、在登記表加 `eth-dual-ema-prod`。執行時不能有人同時編輯指令碼屬性。不改版本號、不改接收端、不需重新部署 Web App。

## 各輪
1. BLOCK：凍結列重試、容量限制、同時編輯、覆蓋既有登記、例外外洩密鑰。
2. BLOCK（4 項程式＋治理）：全部屬性總容量、釋放鎖例外、接收端契約、複製物件丟欄位。
3. 程式 PASS；只剩治理項。
4. PASS：使用者就全部營運環境接觸紀錄裁定結案（原文在 my-crypto-bot #197）。程式零變更。

## 教訓
- 寫登記表前要用接收端自己的驗證函式判定寫出的內容；原地修改，不要複製物件。
- 開發期間用正式憑證的查詢（含唯讀）一律先問。

## 部署
尚未推到任何 Apps Script 專案、未執行。上傳與執行都要另行取得使用者授權。
