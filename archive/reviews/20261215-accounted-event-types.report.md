# PR #466 審閱歸檔：未記帳處理器可指定哪些事件的 order_id 算已記帳（v0.30.67）

- PR：bcup02/trade-alerts #466；squash `356d67b`（base main `4015dfd`）；tag `v0.30.67`；審閱 AI：ChatGPT；共 2 輪；6 檔（+其後行號重釘）。
- 第 1 輪 BLOCK（head `9612872`，run 49516588837，2108 passed）：重複送單的夥伴認定 `_duplicate_of` 仍遍歷所有帳本事件，沒套用新的事件白名單，非成交註記只要交易對、時間窗、clientOrderId 相符就能當夥伴，spot 路徑可能因此自動補記。
- 第 2 輪 PASS（head `62f5b76`，run 49517452730，2109 passed）。審閱者核對 ledger_events 的所有使用位置、預設 None 與舊版相同、錯誤清單與 anchors 只有行號移動；未 checkout、未重跑 pytest、未跑 anchor checker、未做跨 repo 整合測試。
- 設計：`UnrecordedFillAdapter.order_id_events`（預設 None＝舊行為）；`accounted_order_ids()`；`trade_correction` 以 `exchange_order_ids` 算已記帳、自帶頂層 order_id 不算（即使被列進白名單）。起因是 my-crypto-bot #211 前五輪反覆被「共用庫信任任何一列 order_id」繞過。
- 教訓：新增一個「哪些列算數」的選項，要把同一個判斷的所有使用處列出來逐一套用（本案漏了夥伴認定）；測試用「預設有、指定後沒有」的對照組，才能證明新篩選真的生效。
- 非阻擋建議未做：把 `trade_correction` 放進白名單的測試；普通成交列撤回請求的獨立測試；啟用白名單的完整自動更正流程測試；PR 描述仍寫 2108。
- 未部署；各策略改釘 v0.30.67 才生效（ETH雙均線組合的 #211 已改釘）。
