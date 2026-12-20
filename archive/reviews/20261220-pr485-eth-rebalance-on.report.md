# PR #485 審閱歸檔：ETH雙均線組合年度再平衡已啟用，22 格改「已做」

- PR：bcup02/trade-alerts #485
- head `5d328b2eef6f6a851a87a2fd32ef83e887005125`（第 1 輪 PASS）
- base：`7ef6bbabc03b43243420a7a09ffe4ac27898e9af`；squash：`e3b1b3c33471c9d95d7165e33473e5caad0db673`
- CI：run 50592533713（2120 passed）

## 內容
正式機 2026-12-20 台北 14:39 啟用年度再平衡。11 條 `ETH.REBALANCE_*` 的 22 格「已完成、尚未上線」改「已做」，limit 寫明啟用後還沒判定過；移除關卡 `eth-rebalance-enable`。

## 非阻擋建議（未做）
- F-485-01：emits_event 證據引用 `alerts.py:356`，再平衡實際寫入路徑應引 `rebalance_alerts.py:299–301`、`:351–352`、`cli.py:285–287`、`alerts.py:559–560`。
- F-485-02：測試裡兩格目前用不到的 limit 例外可移除（同 F-483-05）。

## 審閱限制
正式機啟用與執行結果採用開發端證據；沒有驗證年度再平衡實際成交、轉帳或手機收件。

## 部署
不部署。
