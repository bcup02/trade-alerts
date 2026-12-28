# PR #512 審閱歸檔：名詞對照表只寫詞義；登記冊、觀察區與 SOP 的過時文字更新

- squash `3d204b8`（base `41beec0`）；審閱 AI：ChatGPT；1 輪 PASS，head `a2718ce`。
- CI run 52342404112：2241 passed（測試數不變）。
- 使用者 2026-12-29 定：名詞對照表只解釋名詞，會變動的狀態看到就刪掉，不是更新成最新值。刪掉 12 條裡的這類內容，原則寫進檔案的 `note`。
- 審閱者逐欄比對：對照表的 zh、en、retired 零變更；登記冊格子的 state、evidence、limit、verified_at、sources 零變更；`competition-paxg` 的狀態與 ack 以檢查名稱為鍵，換 `covers` 不影響。
- 非阻擋建議 F-512-01（未處理）：`host.main` 的「也是唯一的正式機」也可能變動，下次改對照表時一起刪。
- 審閱者未獨立確認：進度頁實際使用 `phase-r033-p5`（開發端已從進度頁資料庫讀到）、正式機 R033 開關狀態。
- 不升版、不打 tag；正式機不部署。
- 隔離聲明：審閱期間沒有接觸 /opt、/etc、/var/lib、systemd、交易所、Google 或實機帳本。
