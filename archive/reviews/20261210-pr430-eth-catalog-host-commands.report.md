# PR #430 審閱歸檔：ETH雙均線組合條目補上主機上可直接貼的指令（進度頁 3.6d-3b）

- PR：bcup02/trade-alerts #430
- base：`5aeb2ddadd58a8464f5c3a45ca3898d74be3440d`；最終 head：`1d9ca3f6719eac248867d1c041d62cfccceadb84`
- squash：`86d225469530dcfc50ce7b09b7cc9f21ae0f8980`；tag：`v0.30.59`
- 審閱：ChatGPT 4 輪，BLOCK → BLOCK → BLOCK → **PASS**
- CI：run 48520714408，1764 passed
- 對照的策略版本：my-crypto-bot `b58fd54250b4a09b9fe0aa9441ecef2571afe21f`（含 #185 `--host-env`）

## 內容
39 條 `ETH.*` 條目刪掉「請用指令處理」這類通用句，在第一次叫人用某指令的步驟附上完整寫法：
`cd /opt/eth-dual-ema && sudo -u eth-dual-ema .venv/bin/python -m eth_dual_ema --host-env <子指令>`（真倉 `--account live --line 28/55`，註明測試網與另一條線怎麼換）。`ai_prompt` 不放指令。
測試鎖住：舊寫法不再出現、每條指令以策略的 `notices.COMMAND` 開頭（共 40 條）、提到某指令就要給寫法、服務帳號與程式目錄、反引號內只准白名單的唯讀檢查。

## 各輪 BLOCK（全部在 `ETH.STATE_LOST` 的下線與恢復步驟）
| 編號 | 問題 | 修正 |
|---|---|---|
| 01 | 寫 OFFLINE 後，已經開始的那一輪還在跑就初始化 | 讀回模式檔、`systemctl is-active` 要 inactive／failed、確認沒有人手動在跑；不確定就維持下線 |
| 02 | 切回真倉前沒核對硬鎖與帳戶 | 先看鎖檔與 `ETH_ACCOUNT`／`ETH_ENABLE_LIVE_TRADING`；不符就維持下線、不自行改設定 |
| 02A | 只看日誌字樣，會把失敗或安全暫停的輪次當成恢復 | 三項確認：輪次結束碼與結果、`status` 兩線 `halt` null／`unledgered` 0、重新 reconcile 兩線 RECONCILED |
| 02B | 測試網也要有效的鎖檔 | 鎖檔有效性兩種模式都要求 |
| 02C | 時間記在切換前，可能把下線輪次當成上線輪次；也沒證明輪次已結束 | 寫入 → 讀回確認 → 才記時間；查 `ActiveState=inactive` 與結束時間晚於開始；status 與 reconcile 都在其後 |

## 教訓
寫「恢復上線怎麼確認」的步驟，要逐一問：檢查的那一輪是不是在切換之後才開始、是不是已經跑完、結束碼 0 能不能代表策略沒有暫停、對帳報告是不是切換後新產生的。時間基準一定放在「切換已確認」之後。

## 審閱者列明未完成（不影響 PASS）
未建本地 checkout、未重跑全量測試與破壞檢查、未重產生成頁面；systemd 屬性與時間順序是靜態核對，沒有在實機驗證；跨 repo 背景文件後幾輪沒有重新核驗。

## 留給後續
- 3.6d-3c：my-crypto-bot 與 ops-notify 改釘 v0.30.59；策略端加測試，用實際的指令解析器解析目錄裡每條 ETH 指令。
- `ETH_ACCOUNT` 與模式檔一致性目前只靠人工核對，真倉前要補程式檢查。

## 部署與隔離
本 PR 只改錯誤目錄文字與測試，不部署策略、不發任何通知。開發與審閱沒有接觸交易所、Google 表或實機帳本。PASS 不代表授權部署或解除真倉硬鎖。
