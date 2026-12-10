# PR #432 審閱歸檔：觀察區偵測 ETH雙均線組合年度再平衡（進度頁 3.6d-4）

- PR：bcup02/trade-alerts #432
- base：`fa71c0b42ea5f797642dff5bb6c4c4e68231f25f`；最終 head：`32599e4dfbe9aad809e79b62ecef64b4b37a7e01`
- squash：`ddc288000de539e537c0259e83f1156b697fa3fe`（不改版本號、不打 tag：偵測是單檔腳本）
- 審閱：ChatGPT 4 輪，BLOCK → BLOCK → BLOCK → **PASS**
- CI：run 48573195469，1823 passed
- 對照的策略版本：my-crypto-bot `06ccb983cd4a41923068db9a62fc47464714cafc`（`eth_dual_ema/rebalance.py`）

## 內容
規格第五節「程式追蹤」：`eth-rebalance-a1`（正式機 `/var/lib/eth-dual-ema/live/rebalance.json`）與 `eth-rebalance-dev`（開發機 `.../demo/rebalance.json`）兩個檢查，covers `f-111`。五欄照策略 `_validate` 驗證；進行中與停住每次進入通知一次（key 帶 `#visit`）；今年結束請人在幣安 App 核對；跨年未結束另告今年沒判定；狀態檔不見、或 1/7 前就在卻到 1/9 沒有今年結果算失敗；出錯訊息帶主機名稱。

## 各輪 BLOCK
| 編號 | 問題 | 修正 |
|---|---|---|
| 01 | 缺欄位或階段與結果矛盾也被接受 | 五欄必須都在，年度 2000～2199，只有 closed 有結果 |
| 02 | 一台讀不到，另一台新的 first_seen 跟著遺失 | 拆成兩個檢查，各自 extra |
| 03 | 舊年度跨年未結束掩蓋今年沒判定 | 過了判定期 key 加 `<今年>-blocked` 並寫明 |
| 04 | 合併 key 讓兩台互相重發、失敗蓋掉人工確認 | 同 02，兩個檢查各自去重與 ack |
| 04A | 文件說「每階段一次」與框架行為不符 | 契約定為「每次換階段一次」 |
| 05 | 兩台出錯時通知一模一樣 | 例外在檢查這層加主機名稱 |
| 04B | 舊 ack 壓掉重新進入同一階段 | `_eth_visit` 每次進入編號 |

## 教訓
- 一個檢查讀多台主機時，首次觀測、去重、ack 都會互相牽連；第一版就一台一個檢查。
- 新檢查的通知承諾要對著框架的 `notified_key`／`acked_key`／`report` 實際行為寫，並用 run_checks＋notify＋ack＋report 跨輪測試固定下來。
- 驗證外部狀態檔要逐欄對照對方的驗證函式（存在、型別、範圍、欄位之間的約束），不要用 `get` 把缺欄位當 null。

## 審閱者列明的限制（不阻擋）
- 本地偵測狀態只壞了 visit 而保留舊 acked_key 時，重新從 0 計數可能與歷史編號碰撞（正常路徑不會產生）。
- 未本地重跑、未實機驗證。

## 部署
合併後只換開發機 `/opt/observation-watch/observation_watch.py` 單檔；兩台都還沒裝 ETH雙均線組合，檢查顯示「還沒啟用」。
