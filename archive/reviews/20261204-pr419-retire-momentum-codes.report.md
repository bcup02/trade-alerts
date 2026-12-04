# PR #419 審閱歸檔：動能策略 MOM.* 12 條錯誤條目退役（進度頁 P2，v0.30.54）

- PR：bcup02/trade-alerts #419；squash `b8a4064`；審閱 AI：ChatGPT；結論：第 1 輪 PASS（head `3c6c926`，base `78b51d4`，CI run 47269244567，1713 passed）；tag `v0.30.54`。
- 範圍：12 條 MOM.*（ERR-015～020、038、039、050、054、058、060）移入 retired_codes（帶原 error_id，error_ids_issued 仍 108、現役 73＋退役 40）；登記冊移除 12 列、a1 查證存檔 73→64；風險登記冊頁面重產（一致性登記冊頁面無變動）；共用處理器測試改用 mycrypto／trend-meteor，待結清標記通知改用 fixture。
- 審閱者裁決帶的條件：不得把 v0.30.54 安裝到仍有動能輔助服務運作的環境。PASS 不含主機部署、停輔助計時器或 P5 下線授權。

## 審閱者未完成與開發端補充
- 審閱者沒有取得加密策略、流星版「不寫位置對帳標記」的完整跨 repo 證據。開發端同日在兩個 repo 的 `origin/operations` 查過（`*.py`、排除 tests）：my-crypto-bot `reconcile_compare.py` 與趨勢 repo `src/trend_meteor/reconcile_compare.py` 都傳 `include_pending_markers=False`，搜尋 `position_reconciliation_pending` 只命中說明文字，沒有寫入端。查的是分支現況，不是登記冊 sources 提交。
- 主機狀態（動能主服務 inactive、匯出檔 open_requests=0、動能 venv v0.30.44）是開發端唯讀查的，審閱者未獨立重驗。

## 非阻斷建議（未做）
1. `test_a_single_owner_rule_still_needs_its_own_cell` 改用 mycrypto 後，不再直接覆蓋「已退役 owner 的單一規則仍需自己的格子」；可用合成的退役 owner fixture 補。
2. `trade_pending_catalog` fixture 的 docstring 應寫明注入的條目沿用動能的歷史通知文字，只供共用處理器測試，不是加密策略的正式操作說明。
3. 「缺條目時整輪照跑」測試沒有同時放一筆可修復成交。

## 教訓
1. 整支策略的條目退役時，只有那支策略引用的共用功能（這次是交易型待結清標記通知）會失去覆蓋；用退役條目原文做 fixture 保住測試，並另加一個走正式目錄的缺條目測試。
