# PR #510 審閱歸檔：登記冊 eth-dual-ema 換到 543c0fb；真倉第一次平倉與暫停後更正 14 格說明

- squash `6ff2bc9`（base `66cd284`）；審閱 AI：ChatGPT；2 輪，R1 BLOCK（head `df582b9`）、R2 PASS（head `d29ebe8`）。
- CI run 52288644744：2241 passed（只改資料，測試數不變）。
- R1 四項都屬實：
  1. `orders.single_send` 把「一個訂單編號」寫成「一次成交」。
  2. `google.close_whole_trade_entry` 寫「沒遇過分多筆成交」，查收益紀錄後發現 12/28 12:45 的開倉就是 3 筆成交，原句是錯的。
  3. 三個通知相關格子仍寫「真倉沒有發出過通知」。
  4. `runtime.status_snapshot` 仍寫「安全暫停沒有出現過」。
- 開發端逐格重查後另外更正四格：FLEET.OPS_RUNTIME_ALERT、FLEET.OPS_GOOGLE_DIVERGED、ETH.ROUND_FAILED 兩格。
- 審閱者獨立逐欄比對 base 與 head：除 recent_changes 外 30 個欄位不同，格子狀態零變更；google 軸的 UNKNOWN 歸 OPS_GOOGLE_DIVERGED 與 ops-notify 程式相符。
- 教訓：
  - 真倉第一次發生某件事（平倉、暫停、通知）後，要把該策略所有寫「沒有發生過」的格子逐格對主機紀錄重查，不能只改想得到的。
  - 訂單編號數不等於成交筆數；成交筆數看收益紀錄的 COMMISSION 列。
- 現場數字都是開發端對 A1 的唯讀查證，審閱者未獨立取得。不升版、不打 tag、不部署。
