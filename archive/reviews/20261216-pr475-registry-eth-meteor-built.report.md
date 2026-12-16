# PR #475 審閱歸檔：登記冊 ETH 與流星版下架偵測 21 格改「已完成、尚未上線」

- PR：bcup02/trade-alerts #475
- base：`5dadf21fab164cd1d6fd1d2c73d73c39b5683e17`；head：`ddf2f4d89510782ca847a2ffa2397c53a4b8960d`（第 1 輪 BLOCK）→ `3b2b38419e95c7d6ff08a24aa144775a2bb95ce5`（第 2 輪 PASS）
- squash：`03d13908e64571e08188d6513fb799e212d3fe21`
- 審閱：ChatGPT 2 輪（BLOCK → PASS）；CI 兩輪都是 2112 passed（run 49801981957、49802921266）

## 內容
登記冊「未做」的理由過時（程式已合併到開發分支）。讀 my-crypto-bot 開發分支 bd8e3d6 與流星版開發分支 67766cf 的程式後，21 格由 pending 改 built：ETH 7 項能力、ETH 6 條錯誤條目×2 格、流星版 MET.PERP_DELIST_EXIT 2 格（awaits_commit ec26353）。沒有任何格子改已做；「項未完成」21 → 7。

## 各輪
1. BLOCK-475-01：ETH.VERIFIED_CLOSE_REPAIR_FAILED 證據寫「每次寫事件」，但已有升格請求時後續失敗靜默重試、不寫事件。
   BLOCK-475-02：MET.PERP_DELIST_EXIT 證據寫「已送出」，沒分交易所確認收單（accepted）與結果不明（unknown）。
2. 兩處證據文字修正；PASS。

## 教訓
- 證據文字寫「每次／全部／已送出」前，先讀該函式的所有分支（靜默返回、結果不明）。
- 改登記冊格子要先用「未做理由」對開發分支現況重新核對，不只靠進度頁的描述。

## 部署
不用部署；兩份登記冊要重發。
