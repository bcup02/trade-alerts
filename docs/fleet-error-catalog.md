# 交易機隊錯誤目錄 v2

**狀態：Phase 3 產出（2026-09-12 v1 定版），2026-09-18 升 v2（風險分級由五級改四級，見 §2）。** 本文件是全機隊錯誤分類的權威來源；機器可讀版本在
[`src/trade_alerts/catalog/fleet-error-catalog-v2.json`](../src/trade_alerts/catalog/fleet-error-catalog-v2.json)，其形狀由
[`schemas/fleet-error-catalog-v2.schema.json`](../schemas/fleet-error-catalog-v2.schema.json)
定義，不變式由 `tests/test_fleet_error_catalog.py` 守住。兩份內容不一致時，以 JSON 為準——
它是 Phase 4 事件日誌與錯誤處理請求佇列的輸入。

放在 `trade-alerts` 的理由：四支策略與 ops-notify 都已相依這個套件，錯誤碼需要一個所有消費者
都看得到、而且有版本標籤可以釘選的落點。Phase 7b 起這份 JSON 隨套件發佈（package data），
`trade_alerts.ops_export` 在正式機／開發機上執行期讀它的 `operator_message` 組通知文字，見 §4.8。

---

## 0. 固定錯誤編號（2026-09-30 起）

每一條錯誤都有一個固定編號 `error_id`（`ERR-001`、`ERR-002`…），**全機隊共用一個流水號**、不分策略，給人看的地方（風險登記冊、之後的每則通知）都帶這個編號。
規則由 `tests/test_fleet_error_catalog.py::test_error_ids_are_dense_unique_and_never_reused` 守住：

- 新增錯誤：用 `ERR-(error_ids_issued+1)`，並把 JSON 最上層的 `error_ids_issued` 加 1。
- 退役錯誤：條目移到 `retired_codes` 時**帶著原本的 `error_id`**，編號永遠不重用。
- 從 `ERR-001` 到 `error_ids_issued` 的每個號碼，在現役條目與 `retired_codes` 裡剛好出現一次。

2026-09-30 當天依 JSON 裡的順序配了 `ERR-001`–`ERR-042`；在這之前就退役的代碼沒有編號。

## 1. 判準

貫穿全專案的唯一問題：

> **這個錯誤讓人做出什麼、跟自動處理不一樣的決定？**

答案是「沒有」→ 它不是錯誤，是一行日誌（`MECHANICAL`）。
答案是具體的某個決定 → 它進錯誤目錄，分風險等級（`JUDGEMENT`）。

這個判準是使用者在盤查 `reconciliation_delta` 時定下的：交易所是權威資料，本地帳本與它不一致
的解法**永遠**是「以交易所為準」，把一個結論早已固定的差異包裝成錯誤→通知→人工處理，不產生
任何決策，只產生疲勞。盤查後推廣到全機隊。

`tests/test_fleet_error_catalog.py::test_mechanical_verdicts_never_reach_a_notifying_tier`
把這條判準寫成了可執行的不變式：`MECHANICAL` 的條目不得落在任何會通知人的風險等級。

## 2. 風險等級（v2，2026-09-18）

| 等級 | 代號 | 中文名 | 通知 | 說明 |
|---|---|---|---|---|
| R0 | `LOG` | 只記錄 | 不通知 | 只進事件日誌。偵測之後的動作是固定的。 |
| R1 | `AUTO` | 自動處理 | **不通知** | 自動執行並記進事件日誌。沒有第二個選項，告訴人也沒有東西可以決定。 |
| R2 | `RETRY_ESCALATE` | 先自己試、失敗才通知 | 連續失敗 `escalate_after`（預設 3）次才通知一次 | 系統自己先試；試不起來才升格：開請求、通知，附白話步驟與給 AI 的根因追查指令。 |
| R3 | `HUMAN_REQUIRED` | 一定要人處理 | 通知並持續提醒 | 高風險：一定要人處理，提醒到有人處理為止。 |

**排序的軸是「人能不能做出跟自動處理不一樣的決定」，不是事情有多嚴重。** R0／R1 人沒有決定可做
（`MECHANICAL`，永遠不通知）；R2／R3 才會到人手上（`JUDGEMENT`）。`test_mechanical_verdicts_never_reach_a_notifying_tier`
照這條寫成不變式。

### 2.1 v2 改了什麼、為什麼

使用者 2026-09-18 讀風險登記冊後拍板，理由與決定：

- **v1 的 R1「提案、交給人決定」沒有意義。** 交易所是權威資料：治標就是照交易所讓帳本、交易所、
  Google 表三方一致，這件事機器能做就該自己做；真正需要人的只有「機器試了還是對不上」，而那時人要做的
  是追查根因——所以 v2 的升格訊息一律附一段可以直接貼給 AI 的根因追查指令（`operator_message.ai_prompt`）。
- **v1 的 R3「逾時自動執行＋Telegram 提早核准」取消。** 動作內容確定的就立即重試；重試起不來才升格。
  v1 R1 與 v1 R3 合併成 v2 R2。
- **v1 的 R2 事後稽核通知取消**，v1 R2 → v2 R1 不通知。自動補寫帳本只是記下交易所上已經發生的事，
  沒有動到任何錢。`audit_notice` 欄位刪除。
- v1 R4 → v2 R3，內容不變。
- 請求佇列只收 R2（升格時）與 R3；ops-notify 只轉送 R3 與升格的 R2。
- 退役代碼列在 JSON 的 `retired_codes`，永不重用（不變式守住）。
- **2026-11-18 舊趨勢策略（`SEY.*`，23 條，ERR-001～014、033～037、051、055、057、068）整批退役**（進度頁 P6 的 6.1）：A1 下線後它不再發出任何代碼，條目移出 `entries` 進 `retired_codes`（帶原本的 `error_id`），一致性登記冊與風險登記冊不再列；歷史事件與帳本仍留在主機存檔。共用程式庫仍認得 `seykota` 這個專案名稱（舊版本的 venv 各自帶著自己的目錄，不受影響）。
- **2026-12-04 動能策略（`MOM.*`，12 條，ERR-015～020、038、039、050、054、058、060）整批退役**（加密改版主線的動能封存）：兩台主機主程式 2026-11-06 起停用。條目移出 `entries` 進 `retired_codes`（帶原本的 `error_id`），兩頁登記冊不再列；歷史事件與帳本仍留在主機存檔。主機上仍啟用的動能輔助計時器用自己環境裡的舊版共用庫，不受影響，停用另排（進度頁 P5）。下面的盤查表保留當時的紀錄。共用程式庫仍認得 `momentum` 這個專案名稱。
- **2026-12-13 舊加密策略（`MYC.*`，15 條，ERR-026～032、042、059、062～067）整批退役**（進度頁 P7）：使用者確定不再上線，程式移出開發分支。條目移出 `entries` 進 `retired_codes`（帶原本的 `error_id`），兩頁登記冊不再列；歷史事件與帳本仍留在主機存檔。下面的盤查表保留當時的紀錄。共用程式庫仍認得 `mycrypto` 這個專案名稱。
- **2026-12-08 ETH雙均線組合（`ETH.*`，39 條，ERR-109～147）進目錄**（v0.30.58，進度頁 3.6b）：16 種安全暫停（含 `STATE_LOST`）、年度再平衡 11 條、帳本／錢包／收益／Google 表等 12 條。代碼就是策略之後要寫進事件日誌的裸名（`ETH.<代碼>`）。程式只在 my-crypto-bot 開發分支，**目前不會送出任何通知**（事件與匯出檔在 3.6c、維運通知在 3.6d）；條目步驟裡的指令起初只寫指令名稱。
- **2026-12-10 ETH 條目補上主機上可直接貼的完整指令**（v0.30.59，進度頁 3.6d-3）：開頭一律是 `cd /opt/eth-dual-ema && sudo -u eth-dual-ema .venv/bin/python -m eth_dual_ema --host-env`（策略的 `notices.COMMAND`；`--host-env` 讓人手打的指令也載入單元的環境檔），寫成真倉、28/55 這條線的例子並註明測試網與另一條線怎麼換；訂單編號等要人填的值用 `ORDER_ID`／`CLIENT_ID`／`BORN_MS`，訂單編號與時間沒換掉時指令直接拒絕。`STATE_LOST` 另附切下線與切回上線的寫法（改模式檔）。追查要求裡的 query／status 也附完整寫法。
- 條目的 `auto_action`／`human_action` 描述的是 v2 目標行為，落在 `lands_in_phase`（8＝v2 分級落實到各策略）；
  **某支策略實際做到了沒有，不在本目錄，而在全機隊一致性登記冊追蹤。**

## 3. 目錄總覽

Phase 2 之後存活、且會產生維運可見訊號的條件共 **30 條**（Phase 6 另補 3 條 momentum 修復機器人 條件，當時合計 **33 條**；
2026-09-18 補登 `SEY.VERIFIED_CLOSE_PROPOSED`——seykota 的 Phase 5c 修復機器人（只抓錯並提出修復建議） 從部署起就一直在發這個事件，卻從未登記進目錄，
導致一致性登記冊上這支策略的修復機器人 完全看不到對應紀錄，見下方 §3.1，當時合計 **34 條**；2026-09-22 v2-W2 共用修復執行器
補上它會發出的代碼：兩支策略各一條 `VERIFIED_CLOSE_REPAIR_FAILED`（R2，取代退役的 `*_PROPOSED`），seykota 另補
`VERIFIED_CLOSE_AUTO_REPAIRED`／`VERIFIED_CLOSE_REPAIR_BLOCKED` 與 momentum 對等，見 §4.9，當時合計 **38 條**；2026-09-24 v0.21.1 把 `MOM／SEY.VERIFIED_CLOSE_PROPOSED` 移出 entries（留在 `retired_codes`）剩 36 條；同日 h7 查核補上 `BTC.ORDER_STATUS_UNKNOWN`——競賽策略送單結果不明時改為查單、查不到就暫停，不再重新規劃重送，見 §3.3，目前合計 **37 條**；同日 h11 補上 `SEY.PROTECTION_MOVE_DEFERRED`、並把走不到的 `SEY.PROTECTION_ORPHAN_CANCEL_FAILED` 列進 `retired_codes`（ed-seykota PR #74 上正式機後移出 entries），合計 **38 條**；2026-09-25 g1 補上「帳本少記交易所成交」兩條（`UNRECORDED_FILL_CORRECTED` 趨勢／動能／競賽、`UNRECORDED_FILL_UNRESOLVED` 四支），見 §4.10，合計 **45 條**；同日 ed-seykota PR #74 上正式機，`SEY.PROTECTION_ORPHAN_CANCEL_FAILED` 移出 entries（留在 `retired_codes`），目前合計 **44 條**）（盤查原始的 57 條路徑裡，6 條是死碼已在
Phase 2c 刪除，其餘多條是同一個條件的重複呼叫點，本目錄以「條件」而非「呼叫點」為單位）。

| 判定 | 條數 | 佔比 |
|---|---|---|
| `MECHANICAL`（動作固定） | 12 | 27% |
| `JUDGEMENT`（真的要人判斷） | 32 | 73% |

| 風險等級（v2） | 條數 |
|---|---|
| R0 只記錄 | 9 |
| R1 自動、不通知 | 3 |
| R2 自動嘗試、失敗才通知 | 12 |
| R3 必須人工 | 20 |

下列各表的「等級」「落在」兩欄以 JSON 為準重新產生（v2）；「現況」欄描述 Phase 3 盤查時的程式行為。

### 3.1 ed-seykota（20 條＋2 條已退役，其中 1 條待移出）

| 錯誤碼 | 現況 | 判定 | 等級 | 落在 |
|---|---|---|---|---|
| `SEY.PROTECTION_PLACEMENT_FAILED_FLATTENED` | latch `protective_stop_failed` | MECHANICAL | R1 | P4 |
| `SEY.PROTECTION_PLACEMENT_FAILED_EXPOSED` | latch `protective_stop_failed` | JUDGEMENT | R3 | P4 |
| `SEY.PROTECTION_REPLACE_FAILED` | latch `protective_stop_replace_failed` | JUDGEMENT | R2 | P8（v2） |
| `SEY.PROTECTION_MOVE_DEFERRED` | 通知 only（h11 新增：舊停損取消不掉時保留舊停損；f-14：每 10 分鐘重試，連續第 3 次失敗通知一次） | JUDGEMENT | R2 | P8（v2） |
| `SEY.PROTECTION_CLOSE_CANCEL_FAILED` | 通知 only | JUDGEMENT | R2 | P8（v2） |
| `SEY.PROTECTION_UNVERIFIED` | latch | JUDGEMENT | R3 | P4 |
| `SEY.POSITION_AMBIGUOUS` | latch | JUDGEMENT | R3 | P4 |
| `SEY.RECONCILE_FAILED` | latch | JUDGEMENT | R2 | P4 |
| `SEY.EXCHANGE_TARGET_UNSAFE` | latch | JUDGEMENT | R3 | P4 |
| `SEY.FIXED_IDENTIFIER_CONTRACT_UNAVAILABLE` | latch | JUDGEMENT | R3 | P4 |
| `SEY.RUNTIME_CYCLE_FAILED` | latch（catch-all） | JUDGEMENT | R2 | P4 |
| `SEY.CLOSE_FILL_PENDING` | 誤標 critical | MECHANICAL | R0 | **P3** |
| `SEY.TRADE_EXIT` | 誤標 critical | MECHANICAL | R0 | **P3** |
| `SEY.ENTRY_SKIPPED_MIN_CAPITAL` | 誤標 critical | MECHANICAL | R0 | **P3** |
| `SEY.VERIFIED_CLOSE_PROPOSED` | 修復機器人 提案通知（2026-09-18 補登，見下方說明；v0.21.1 已退役、移出 entries） | JUDGEMENT | R2 | P8（v2） |
| `SEY.VERIFIED_CLOSE_AUTO_REPAIRED` | 未發出（共用修復執行器，v2-W4 接上） | MECHANICAL | R1 | P8（v2） |
| `SEY.VERIFIED_CLOSE_REPAIR_FAILED` | 未發出（共用修復執行器，v2-W4 接上） | JUDGEMENT | R2 | P8（v2） |
| `SEY.VERIFIED_CLOSE_REPAIR_BLOCKED` | 未發出（共用修復執行器，v2-W4 接上） | JUDGEMENT | R3 | P8（v2） |
| `SEY.VERIFIED_CLOSE_REPAIR_RECURRING` | 未發出（共用修復執行器 v0.25.0；7 天內自動補寫 ≥2 次通知一次，ERR-055） | JUDGEMENT | R3 | P8（v2） |
| `SEY.UNRECORDED_FILL_CORRECTED` | 未發出（共用 unrecorded_fill，g1 接上） | JUDGEMENT | R3 | P8（v2） |
| `SEY.UNRECORDED_FILL_UNRESOLVED` | 未發出（共用 unrecorded_fill，g1 接上） | JUDGEMENT | R3 | P8（v2） |
| `SEY.POSITION_ADOPTED_AFTER_INTERRUPTION` | 未發出（f-12 趨勢 PR 接上；重啟後接管或補停損，ERR-051） | JUDGEMENT | R3 | P8（v2） |

**`protective_stop_failed` 拆成兩碼**是本節最重要的改動。現行程式在「停損掛單失敗」之後會立刻
嘗試緊急市價平倉，但不論平倉成功或失敗，都收斂成同一個 latch 原因碼。這兩種結果的真倉風險相差
極大：平倉成功代表交易所上沒有任何未保護部位（動作固定 → R1 自動清 latch）；平倉也失敗代表真倉
有裸露部位而且程式的補救手段已經失敗過一次（→ R3，全機隊風險最高的一類）。

### 3.2 momentum（8 條＋1 條已退役）

| 錯誤碼 | 現況 | 判定 | 等級 | 落在 |
|---|---|---|---|---|
| `MOM.PROTECTION_UNVERIFIED` | latch dict，3 觸發點共用 | JUDGEMENT | R3 | P4 |
| `MOM.STATE_REPAIRED_SAFE_HALT` | 人工工具寫入的 latch | JUDGEMENT | R3 | P4 |
| `MOM.RUNTIME_CYCLE_FAILED` | 不 latch，ERROR heartbeat + 重試 | MECHANICAL | R0 | — |
| `MOM.VERIFIED_CLOSE_PROPOSED` | 修復機器人 提案通知（v0.21.1 已退役、移出 entries） | JUDGEMENT | R2 | P8（v2） |
| `MOM.VERIFIED_CLOSE_AUTO_REPAIRED` | 開關開啟 + 無歧義才自動寫帳本，事後稽核通知 | MECHANICAL | R1 | **P6** |
| `MOM.VERIFIED_CLOSE_REPAIR_BLOCKED` | 修復痕跡／寫入失敗 → 停手 critical 一次 | JUDGEMENT | R3 | **P6** |
| `MOM.VERIFIED_CLOSE_REPAIR_RECURRING` | 未發出（共用修復執行器 v0.25.0；7 天內自動補寫 ≥2 次通知一次，ERR-054） | JUDGEMENT | R3 | P8（v2） |
| `MOM.VERIFIED_CLOSE_REPAIR_FAILED` | 未發出（共用修復執行器，v2-W3 接上） | JUDGEMENT | R2 | P8（v2） |
| `MOM.UNRECORDED_FILL_CORRECTED` | 未發出（共用 unrecorded_fill，g1 接上） | JUDGEMENT | R3 | P8（v2） |
| `MOM.UNRECORDED_FILL_UNRESOLVED` | 未發出（共用 unrecorded_fill，g1 接上） | JUDGEMENT | R3 | P8（v2） |
| `MOM.POSITION_ADOPTED_AFTER_INTERRUPTION` | 未發出（f-12 動能 PR 接上；重啟後接管帳本沒記完的部位，ERR-050） | JUDGEMENT | R3 | P8（v2） |
| `FLEET.PROJECTION_ORPHAN_CLOSE_PARKED` | 無通知（共用庫 v0.25.1；Google 表同步佇列停放找不到開倉列的平倉，ERR-056） | MECHANICAL | R1 | P8（v2） |
| `SEY.FUNDING_SHEET_WRITE_FAILED` | 未發出（f-26a；資金費同步寫不進「帳戶餘額總表」分頁，結束碼 3＋事件日誌 R2 標記已重試用盡，ERR-057） | JUDGEMENT | R2 | P8（v2） |
| `SEY.CORRECTION_BASE_MISMATCH` | 未發出（f-57；改釘 v0.30.11 後趨勢兩筆舊單的第二次更正被接收端拒收並停放，ERR-068） | MECHANICAL | R1 | P8（v2） |
| `FLEET.PROJECTION_TRADE_ID_CONFLICT_PARKED` | 無通知（共用庫 v0.30.19；Google 表同步佇列停放編號衝突的開倉列或成交列，ERR-069） | MECHANICAL | R1 | P8（v2） |
| `MOM.FUNDING_SHEET_WRITE_FAILED` | 未發出（f-26a；同上，ERR-058） | JUDGEMENT | R2 | P8（v2） |
| `MYC.FUNDING_SHEET_WRITE_FAILED` | 未發出（f-26a；同上，但加密沒有事件日誌的通知管道，只有服務失敗一條路，ERR-059） | JUDGEMENT | R2 | P8（v2） |
| `MYC.VERIFIED_CLOSE_AUTO_REPAIRED` | 未發出（x3d；加密修復機器人自動補寫漏記平倉，ERR-062） | MECHANICAL | R1 | P8（v2） |
| `MYC.VERIFIED_CLOSE_REPAIR_BLOCKED` | 未發出（x3d；同上，帳本已有修復痕跡或整批寫入失敗而停手，ERR-063） | JUDGEMENT | R3 | P8（v2） |
| `MYC.VERIFIED_CLOSE_REPAIR_FAILED` | 未發出（x3d；同上，連續 3 次補不起來才升格，ERR-064） | JUDGEMENT | R2 | P8（v2） |
| `MYC.VERIFIED_CLOSE_REPAIR_RECURRING` | 未發出（x3d；同上，7 天內自動補寫達 2 次通知一次，ERR-065） | JUDGEMENT | R3 | P8（v2） |
| `MYC.POSITION_ADOPTED_AFTER_INTERRUPTION` | 未發出（x3d；加密重啟後接管開到一半的部位，現只寫稽核日誌，ERR-066） | JUDGEMENT | R3 | P8（v2） |

momentum 是全機隊唯一有完整 latch 模型的實作（dict 欄位 + 原因碼 + 帳本冪等 resume；當時還有 Telegram
中繼，已於 2026-10-12 停用），Phase 4 以它為統一基準，見 §4。它對 catch-all 的處置（`MOM.RUNTIME_CYCLE_FAILED`）也
正是 seykota 要改成的樣子。

`VERIFIED_CLOSE_*` 四條是 verified-close-backfill 修復機器人（Phase 6 的 `scripts/repair_bot.py`；v2 起由共用修復執行器發出，見 §4.9）。v2 起：無歧義 → R1 自動寫、不通知；
以交易所為準仍能對應 → 照交易所補寫；只有結構上對不上才重試並升格（R2，`MOM.VERIFIED_CLOSE_PROPOSED` 的呼叫點
由共用修復執行器取代時退役）；帳本已不乾淨 → R3 停手。v1 的過渡開關 `MOMENTUM_REPAIR_AUTO_APPLY`（只有 momentum
有、當時 33 條只管 1 條、沒有任何機制會評估並打開它）在 v2 移除；seykota 的修復機器人（只抓錯並提出修復建議）（§3.1 最後一條
`SEY.VERIFIED_CLOSE_PROPOSED`）發出這個事件從未登記進 v1 目錄，2026-09-18 補登進 v2 目錄——跟 momentum 對等的處置、
同一個理由、同樣列進 `retired_codes`，seykota 升到共用修復執行器（v2-W4）時一起取代退役。

### 3.3 btc-competition（7 條）

| 錯誤碼 | 現況 | 判定 | 等級 | 落在 |
|---|---|---|---|---|
| `BTC.BOOK_CORRUPT_NEGATIVE_BALANCE` | latch（4 個扁平欄位） | JUDGEMENT | R3 | P4 |
| `BTC.EXECUTION_BLOCKED_ZERO_FILLS` | latch | JUDGEMENT | R2 | P8（v2） |
| `BTC.ORDER_STATUS_UNKNOWN` | latch（h7 新增，PR #35） | JUDGEMENT | R3 | P4 |
| `BTC.UNRECORDED_FILL_CORRECTED` | 未發出（共用 unrecorded_fill，g1 接上） | JUDGEMENT | R3 | P8（v2） |
| `BTC.UNRECORDED_FILL_UNRESOLVED` | 未發出（共用 unrecorded_fill，g1 接上） | JUDGEMENT | R3 | P8（v2） |
| `BTC.REBALANCE_PENDING` | 不 latch，自動續做 | MECHANICAL | R0 | — |
| `BTC.RUNTIME_CYCLE_FAILED` | 不 latch，ERROR heartbeat + 重新拋出 | MECHANICAL | R0 | — |
| `BTC.ORDER_RECOVERED_AFTER_INTERRUPTION` | 未發出（f-12 競賽 PR 接上；被中斷的單照交易所補記，ERR-052） | JUDGEMENT | R3 | P8（v2） |
| `BTC.STATE_FILE_CORRUPT` | latch `STATE_FILE_CORRUPT`（f-12 競賽 PR 接上；ERR-053） | JUDGEMENT | R3 | P8（v2） |

btc 是唯一已經把「未完成」（`pending_target_weights`）跟「故障」分開的實作，這個區辨在 Phase 4
要推廣到其他三支。

`BTC.ORDER_STATUS_UNKNOWN`（2026-09-24，h7）：收斂迴圈原本把任何單腿例外都當成「沒成交」、下一輪用新鮮餘額重新規劃
並換新 client id 再送；單其實已成交而餘額還沒反映時，同一腿會被送兩次（查核時以模擬測試重現）。修正後只有交易所明確
拒絕才重新規劃；結果不明就用 client id 查單最多 60 秒，查不到就停止本輪、以此代碼暫停並保留目標比例，等人確認。
跟 `SEY.POSITION_AMBIGUOUS` 的 60 秒查證同一條機隊規則（一致性登記冊 `orders.single_send`）。

### 3.4 my-crypto（8 條）

| 錯誤碼 | 現行事件名 | 判定 | 等級 | 落在 |
|---|---|---|---|---|
| `MYC.RECONCILE_DELTA_EXCEEDED` | `SAFE_HALT`（誤導） | MECHANICAL | R0 | **P3** 改名 / **P4e** 定案不聚合 |
| `MYC.RUNTIME_CYCLE_FAILED` | `SAFE_HALT`（誤導） | JUDGEMENT | R2 | P8（v2） |
| `MYC.PROTECTION_PLACEMENT_REJECTED` | `PROTECTIVE_STOP_FAILED` | JUDGEMENT | R3 | **P3** 改名 / P5 |
| `MYC.PROTECTION_PLACEMENT_NO_POSITION` | `PROTECTIVE_STOP_FAILED` | JUDGEMENT | R2 | P8（v2） |
| `MYC.PROTECTION_PLACEMENT_ERROR` | `PROTECTIVE_STOP_FAILED` | JUDGEMENT | R3 | **P3** 改名 / P5 |
| `MYC.PROTECTION_REPLACE_FAILED` | `PROTECTIVE_STOP_FAILED` ×2 | JUDGEMENT | R2 | P8（v2） |
| `MYC.PROTECTION_ORPHAN_CANCEL_FAILED` | `PROTECTIVE_STOP_CANCEL_FAILED` | JUDGEMENT | R2 | P8（v2） |
| `MYC.UNRECORDED_FILL_CORRECTED` | 未發出（g1-6；加密換 Binance 後每張單帶自己的 mc- 編號，確定是自己重複送單才自動更正，ERR-067） | JUDGEMENT | R3 | P8（v2） |
| `MYC.UNRECORDED_FILL_UNRESOLVED` | 未發出（共用 unrecorded_fill，g1 接上；非 Binance 或不能確定來源時只通知，ERR-042） | JUDGEMENT | R3 | P8（v2） |

**my-crypto 不加 latch**（使用者 2026-09-12 定案）。兩個叫 `SAFE_HALT` 的事件名宣稱一個這支程式
根本沒有的安全暫停行為——bot 發完通知照常繼續交易。替一支目前沒有這個概念的 LIVE bot 新增安全暫停行為，
風險高於它解決的問題，而且其中一個（`RECONCILE_DELTA_EXCEEDED`）依判準根本不是錯誤。Phase 3 只
改名，讓事件名說實話。

五個共用 `PROTECTIVE_STOP_FAILED` 的呼叫點語意差異很大（明確被拒絕／查不到部位／拋例外／搬移
失敗），風險等級從 R2 到 R3 都有，看 log 的人目前分不出來，Phase 3 一併拆成各自的碼。

**v0.30.28（進度頁 f-88）更正四條「已照交易所自動更正」條目的文字（ERR-036 趨勢、ERR-038 動能、ERR-040 競賽、ERR-067 加密）：**原本寫「帳本、Google 表、LINE 查詢的數字已跟交易所一致」，但四支策略的 `after_trade_correction`（競賽是 `append_spot_fills`）只把 Google 表更正排進投影佇列（入隊也可能失敗，結果記在事件的 details.post；競賽記在 details.written），派送到 Google 與接收端確認由投影派送單元另外執行；LINE 查詢只有趨勢會另發一則公開事件（盡力而為），動能與加密沒有推送、持倉快照下次由帳本重算才套用更正。條目文字改成只講程式實際做的事，與 V11 的 ERR-076 一致。行為沒有改。

**v0.30.29（進度頁 1.5d5 的 5d-5）：登記冊 V11（`trend-meteor`）欄的預定關卡由 `v11-5d` 改成 `v11-p3`（開發機演練）與 `v11-google-reconcile`（V11 的 Google 對帳，U3 已定沿用舊趨勢的 ed-seykota「趨勢策略」，5d 之後做）。**V11 的 5d（單元、安裝腳本、解除暫停工具、帳本鎖，趨勢 repo PR #209～#217）已在開發分支完成，但沒有部署，所以 119 個格子仍是『未做』，只是理由寫明已在開發分支的內容；沒有任何格子改成已做。另有一支觀察區檢查 `dev-v11-cycle`（開發機 V11 完整日循環，覆蓋進度頁 phase-v10-p3）。

### 3.5 跨 repo（2 條）

| 錯誤碼 | 現況 | 判定 | 等級 | 落在 |
|---|---|---|---|---|
| `FLEET.LEDGER_DIVERGED_UNIT_EXIT` | 四支 `exit 2` | MECHANICAL | R0 | P4 |
| `FLEET.GOOGLE_DIVERGED_UNIT_EXIT` | 四支 `exit 3` | MECHANICAL | R0 | P4 |

這 8 條退出碼與 ops-notify 的 `ledger`／`google` 兩軸 LINE 告警**完全重複**：unit 變紅不提供
LINE 以外的任何決策，而且紅 unit 會在下次部署的健康檢查裡製造假訊號（Phase 2a 部署期間實際撞
到過）。Phase 4 把退出碼改回 0，偵測與狀態檔照舊寫出，升級與去抖交給 ops-notify。

**2026-09-30 退役（進度頁 f-8）：** Phase 4b 已把四支的退出碼全部改回 0 並上正式機，這兩條描述的情況已不存在，
從 JSON 條目移除、代碼移入 `retired_codes`（永不重用）。帳本／Google 表不一致仍由 ops-notify 的 `ledger`／`google` 兩軸偵測與通知。

### 3.6 競賽策略・流星版（原稱 V11，37 條：v0.30.25 起 7 條、v0.30.26 起再加 29 條；v0.30.27 更新 ERR-078；v0.30.32 加 ERR-108；v0.30.37 全部條目文字改用新名稱）

競賽策略・流星版（2026-11-15 前叫趨勢策略，原稱 V11）是全合約新版本（程式在 ed-seykota-systematic-trend-following repo 的 `src/trend_meteor`，專案代號 `trend-meteor`、代碼前綴 `MET.`）。v0.30.24 先把它註冊成事件專案（否則它寫的事件會被丟掉）；v0.30.25 起有登記冊欄位（35 項能力與 `FLEET.*` 條目逐格填未做／不適用，V11 還沒上線所以沒有「已做」），並補上共用處理器一啟動就需要的條目——缺了它們，修復機器人與未記帳處理器會在最開頭整輪擋下、什麼都不碰。V11 自己發出的其他事件與暫停原因碼留到下一塊（進度頁 1.6b）。

**v0.30.37（2026-11-15 使用者定名）：**名詞對照表把「趨勢策略（V11）」與原本獨立的競賽策略流星池版本合併成「競賽策略・流星版」；這 37 條條目文字裡的「趨勢策略」全改成新名稱（錯誤碼、代號、前綴 `MET.`、專案代號 `trend-meteor` 與 Google 表分頁名「趨勢策略」都不動）。

| 編號 | 錯誤碼 | 判定 | 等級 | 備註 |
|---|---|---|---|---|
| ERR-072 | `MET.VERIFIED_CLOSE_AUTO_REPAIRED` | MECHANICAL | R1 | 孤兒進場的平倉自動補寫；只修整筆交易沒有任何平倉列的 |
| ERR-073 | `MET.VERIFIED_CLOSE_REPAIR_FAILED` | JUDGEMENT | R2 | 連續失敗才升格；轉接層拒絕缺欄位或讀不懂的成交與持倉 |
| ERR-074 | `MET.VERIFIED_CLOSE_REPAIR_BLOCKED` | JUDGEMENT | R3 | 帳本已有修復痕跡或整批寫入失敗，停手 |
| ERR-075 | `MET.VERIFIED_CLOSE_REPAIR_RECURRING` | JUDGEMENT | R3 | 7 天內自動補寫 2 次以上，請追根因 |
| ERR-076 | `MET.UNRECORDED_FILL_CORRECTED` | JUDGEMENT | R3 | 確定是重複送單才更正；只重述恰好一筆整筆平倉列的交易 |
| ERR-077 | `MET.UNRECORDED_FILL_UNRESOLVED` | JUDGEMENT | R3 | 不能確定來源或不能重述（含有部分減碼的交易）一律不寫、開請求 |
| ERR-078 | `MET.LEDGER_DATA_QUALITY` | JUDGEMENT | R3 | 帳本稽核發現資料不完整或對不起來的列；偵測七類（含 v0.30.27 起的重複成交與逐筆進出場平衡） |

**v0.30.26（進度頁 1.6b）補上 V11 自己發的事件與暫停原因碼，共 29 條（ERR-079～107）**——六個事件（`DATA_UNAVAILABLE`、`RUNTIME_CYCLE_FAILED`、`LEDGER_ITEM_DROPPED`、`STOP_FILL_UNKNOWN`、`WINNER_NO_PERP`、`FUNDING_SHEET_WRITE_FAILED`）與 23 個執行器／主迴圈的安全暫停原因碼。分級依據：不暫停的事件，R3＝事件通知一次、R2＝重試用盡（或累計幾次）才升格通知、R0＝只記錄；所有安全暫停原因碼都是 R3（策略對部位、保護單或自己的記錄失去把握，停下來等人看交易所）。V11 程式原本把 `LEDGER_ITEM_DROPPED`、`STOP_FILL_UNKNOWN`（R2，沒有升格旗標＝不會通知）、`WINNER_NO_PERP`（R1，維運通知不通知 R1）、`EXECUTION_FAILED`（R2 附 escalated，實際一次就暫停＝R3）的記錄等級與目錄不同，V11 程式在改釘本版時一併改成目錄的等級，並有守門測試比對。不登記的：執行器只記錄的 R0 事件（`stale_stop_cancelled`、`entry_reconstructed`、`recovered_*`、`skipped:*` 等動態代碼；不是每個內部事件都會寫進事件日誌），它們不通知、人也沒有決定可做。解除暫停用的解除工具還沒做（5d），條目只說「兩段式解除工具（5d 建）」，不寫指令。條目文字的原則（PR #341、#343 審閱的教訓）：只寫程式實際做的事——入隊不等於送達、結果不明不等於確定失敗、備份只是嘗試、事件證據欄位依情境不同、計數與重試的界線以程式的旗標為準，不寫成比程式保證更寬的確定句。

**v0.30.27（進度頁 1.6d）更新 ERR-078（`MET.LEDGER_DATA_QUALITY`）：V11 的帳本稽核補上兩類偵測，條目文字同步改成實際偵測的七類。**新增的兩類——同一個交易對的同一張訂單編號出現在兩列以上（重複成交）；以交易編號為單位，進場量合計與平倉量合計對不上（平倉量超過進場量，或已有整筆平倉但進場量比平倉量多；差額在 1e-6 × max(1, 進場量, 平倉量) 以內不算；找不到對應進場的平倉（帳本欄位 orphan_close）自己的量不算；還沒平倉的交易不檢查）。仍不檢查：同一個交易編號在整筆平倉之後又被重用、再建立一組平衡的進出場。條目文字的原則同前：只寫稽核實際算出的事實，不預設另一個檢查或下游處理器的結果（例如不保證持倉總量一定有差；契約不過的列只有 Google 表投影會封鎖，共用庫對帳仍可能算進持倉；重複成交各下游的結果不同，不寫成一致的保證）（PR #345 審閱 BLOCK-345-01～03）。

| 編號 | 錯誤碼 | 等級 | 種類 | 標題 |
|---|---|---|---|---|
| ERR-079 | `MET.STATE_FILE_CORRUPT` | R3 | 暫停（latch） | 狀態檔讀不出來，策略安全暫停 |
| ERR-080 | `MET.MISSED_DAYS` | R3 | 暫停（latch） | 好幾個收盤日沒處理，超過允許補做的上限 |
| ERR-081 | `MET.HEDGE_MODE` | R3 | 暫停（latch） | 交易所帳戶是雙向持倉模式 |
| ERR-082 | `MET.NOT_ISOLATED` | R3 | 暫停（latch） | 某個交易對不是逐倉保證金 |
| ERR-083 | `MET.LEVERAGE_NOT_1` | R3 | 暫停（latch） | 某個交易對的槓桿不是 1 倍 |
| ERR-084 | `MET.UNEXPECTED_POSITION` | R3 | 暫停（latch） | 交易所出現策略不會開的持倉 |
| ERR-085 | `MET.BAD_EXCHANGE_DATA` | R3 | 暫停（latch） | 交易所回傳的數字欄位無法使用 |
| ERR-086 | `MET.ORDER_OUTCOME_UNKNOWN` | R3 | 暫停（latch） | 送出的市價單查不到有沒有成交 |
| ERR-087 | `MET.ORDER_NOT_TERMINAL` | R3 | 暫停（latch） | 市價單多次查詢後仍不是終態 |
| ERR-088 | `MET.PENDING_UNRESOLVED` | R3 | 暫停（latch） | 腿簿還有未結清的送單 |
| ERR-089 | `MET.STEP_OUTCOME_UNKNOWN` | R3 | 暫停（latch） | 某個執行步驟結果不明 |
| ERR-090 | `MET.STOP_OUTCOME_UNKNOWN` | R3 | 暫停（latch） | 送出強平條件單後結果不明 |
| ERR-091 | `MET.PROTECTION_UNVERIFIED` | R3 | 暫停（latch） | 有持倉的腿沒有強平條件單 |
| ERR-092 | `MET.STALE_STOP_CANCEL_FAILED` | R3 | 暫停（latch） | 舊的強平條件單取消失敗 |
| ERR-093 | `MET.STOP_STATE_UNKNOWN` | R3 | 暫停（latch） | 持倉消失、查不到它的強平條件單 |
| ERR-094 | `MET.STOP_STATUS_UNRECOGNIZED` | R3 | 暫停（latch） | 強平條件單回報了不認得的狀態 |
| ERR-095 | `MET.POSITION_GONE_STOP_NOT_TRIGGERED` | R3 | 暫停（latch） | 持倉消失，但強平條件單沒有觸發 |
| ERR-096 | `MET.STOP_TRIGGERED_UNREPORTED` | R3 | 暫停（latch） | 強平條件單已觸發，但還沒交給決策核心處理 |
| ERR-097 | `MET.MARGIN_BELOW_FLOOR` | R3 | 暫停（latch） | 逐倉保證金低於安全下限且補不起 |
| ERR-098 | `MET.RECOVERY_LOOKUP_FAILED` | R3 | 暫停（latch） | 重啟後結清中斷的單時查詢失敗 |
| ERR-099 | `MET.RECOVERY_STOP_STATE` | R3 | 暫停（latch） | 重啟後結清時，條件單狀態無法判定有沒有保護 |
| ERR-100 | `MET.UNKNOWN_STEP` | R3 | 暫停（latch） | 執行計畫裡出現程式不認得的步驟 |
| ERR-101 | `MET.EXECUTION_FAILED` | R3 | 暫停（latch） | 這一輪的下單步驟失敗，重試後仍未全部完成 |
| ERR-102 | `MET.DATA_UNAVAILABLE` | R2 | 暫停（latch） | 必要的輸入資料累計 3 個 UTC 日抓不到，策略安全暫停 |
| ERR-103 | `MET.RUNTIME_CYCLE_FAILED` | R0 | 事件 | 每日單元的未分類例外 |
| ERR-104 | `MET.LEDGER_ITEM_DROPPED` | R3 | 事件 | 有待記帳項目被丟棄，帳本會少記 |
| ERR-105 | `MET.STOP_FILL_UNKNOWN` | R3 | 事件 | 強平條件單已觸發，但查不到成交明細 |
| ERR-106 | `MET.WINNER_NO_PERP` | R3 | 事件 | 勝者幣在下單交易所沒有永續，維持原持倉（區段開始與結束各通知一次） |
| ERR-107 | `MET.FUNDING_SHEET_WRITE_FAILED` | R2 | 事件 | 資金費同步寫不進 Google 表的『帳戶餘額總表』分頁（重試用盡才通知） |
| ERR-108 | `MET.LEDGER_WRITE_STUCK` | R2 | 事件 | 待記帳項目累計 3 個 UTC 日沒能寫進帳本，只通知不暫停（v0.30.32，使用者 2026-11-10 定） |

與其他策略的差異：V11 的修復與更正轉接對交易所回傳的每個必要欄位明確驗證（缺失或讀不懂就拒絕，不靠共用庫預設值補洞）；未記帳更正只處理恰好一筆整筆平倉列的交易（共用庫的更正只替換第一筆平倉列，部分減碼會重複計算）；寫入前先試算且重讀、試算、追加在同一把帳本鎖內。啟用單元前還必須證明修復機器人與未記帳處理器不會並行改同一帳本（5d）。

## 4. 四支 latch 模型統一（Phase 4 落地規格）

### 4.1 目前的不一致

| 維度 | btc | momentum | seykota | my-crypto |
|---|---|---|---|---|
| latch 型別 | 4 個扁平欄位 | 單一 dict | **字串 `state.status`**（與其他狀態共用欄位） | 無 |
| 原因種類 | 2（自由字串） | 1 個 code，3 觸發點 | 8 種字串、無 code | 無 |
| resume | 本機 CLI | 本機 CLI（Telegram 遙控已於 2026-10-12 停用） | **無** | N/A |
| resume 帳本冪等 | ✗ | ✓ | N/A | N/A |
| catch-all → latch | ✗ | ✗ | **✓ 唯一一支** | ✗ |

seykota 的 `state.status` 同時裝著 `FLAT`／`LONG`／`SAFE_HALT`，所以「策略安全暫停了」跟「策略目前
空手」共用同一個欄位——這也是 2026-09-11 venv 競態事故當時只能手改 state 檔的原因。

### 4.2 統一後的 latch 記錄

以 momentum 的形狀為基準，四支（my-crypto 除外）採用同一個獨立欄位 `state.safe_halt`：

```json
{
  "active": true,
  "code": "PROTECTION_UNVERIFIED",
  "reason": "交易所存在部位，但沒有可唯一確認的原生保護單",
  "since": "2026-09-12T10:03:00Z",
  "evidence": {"symbol": "BTCUSDT", "side": "long", "quantity": 0.01},
  "details": {}
}
```

權威實作是 `trade_alerts.safe_halt_model`（Phase 4a，v0.15.0）：`build_safe_halt()` 寫出這個
dict，四支共用同一份程式而不是各自複製形狀。與本節初版（Phase 3 定稿）的三處差異，理由如下——

- `code` 取自本目錄，不再是自由字串，但**存的是不帶前綴的條件名**（`PROTECTION_UNVERIFIED`），
  不是目錄碼（`SEY.PROTECTION_UNVERIFIED`）。初版此處的範例與 §5 的命名規則互相矛盾，以 §5
  為準：state 檔本身是逐專案分開的，前綴在寫入端是多餘資訊，讀取端用
  `fleet_event_log.catalog_code(project, code)` 補上。`build_safe_halt()` 會**拒絕**帶點的
  code，所以同一個條件不會因為寫入的層不同而有兩種拼法。
- **`fingerprint` 不再是 state 的欄位。** 初版照 btc 現行做法把它存進 state，但存下來的副本會
  跟它聲稱描述的 latch 不一致（btc 現行就有這個形狀的風險：latch 內容改了、fingerprint 欄位沒
  跟著改，確認閘門就形同虛設）。改由 `safe_halt_fingerprint(halt)` 從 latch 本身動態算，
  每個讀取端算出來必然一致，沒有第二份可以走鐘的副本。
- **新增 `details`，與 `evidence` 分工明確。** `evidence` 是穩定事實，也是 fingerprint 的**唯一**
  輸入（連同 `code`／`reason`）；`details` 是每輪重新斷言同一個 latch 時可能變動的診斷資訊
  （重讀的保護單狀態、當時的標記價、重試次數）。混在一起會讓 fingerprint 每輪跳動，preview
  印出的 token 在操作者貼回來之前就過期——latch 會變成永遠無法解除。momentum 現行是靠
  `_halt_fingerprint()` 裡一份手維護的排除清單處理同一個問題（`updated_at`／
  `protection_status`／`expected_order_id`）；在寫入端就分開，是把這一整類 bug 消掉而不是繼續
  逐一列舉它的實例。
- **`state.status` 不再承載 `SAFE_HALT`**（seykota），部位狀態與安全暫停狀態徹底分家。
- btc 的 4 個扁平欄位（`safe_halt` / `safe_halt_reason` / `safe_halt_fingerprint` /
  `safe_halt_at`）折成同一個 dict。舊 state 檔的遷移：`state.py` 的 `load()` 以
  `k in cls.__dataclass_fields__` 過濾 raw dict，移除的欄位會被靜默忽略，不需要遷移腳本，但
  **一個正在 latch 的舊 state 會在升級時被讀成未 latch**，所以四支的部署前置條件是
  `safe_halt` 為空（比照 Phase 2c/2d 逐支確認 flat/null 的既有慣例）。

### 4.3 統一後的 resume 路徑

全部採用 momentum 現行的兩階段 fingerprint 閘門，它已經在真倉用過。三支共用
`trade_alerts.safe_halt_model` 的同一組函式，各專案只負責讀寫自己的 state 檔與帳本：

1. `resume_preview(halt, events)` 印出目前 latch 的 code、原因、`since`、evidence 與
   confirmation token（＝fingerprint），且保證 `state_file_touched: false`。
2. `check_confirmation(halt, token)`：`resume --confirm <token>` 必須與當下 latch 算出來的
   fingerprint 完全相符才執行——latch 的 evidence 在你讀完 preview 之後變了，舊 token 就失效
   （`details` 變動不會使它失效，見 §4.2）。
3. 解除時往帳本補一筆 `safe_halt_cleared`，欄位由 `safe_halt_cleared_fields()` 產生（三支
   逐欄位一致），並帶上同一個 fingerprint；`assert_not_already_cleared()` 以帳本裡既有的
   `halt_fingerprint` 為準拒絕第二次解除（**帳本冪等**，btc 目前缺這一段，Phase 4 補上）。

seykota 從「無 resume 路徑」直接進到這一套完整閘門。`SEY.EXCHANGE_TARGET_UNSAFE` 與
`SEY.FIXED_IDENTIFIER_CONTRACT_UNAVAILABLE` 兩條是例外（`resume: restart_after_config_fix`）：
它們擋的是設定／憑證層面的錯，改完設定重啟就該重新評估，提供一個「解除」動作反而會讓人誤以為
不改設定也能放行。

### 4.4 連續失敗計數器（2026-09-15 修正：範圍包含兩個原因碼，不是只有 catch-all）

`SEY.RUNTIME_CYCLE_FAILED`（`bot.py` `run_forever` 的 catch-all）是本專案的核心工作項。改法：

- 未分類例外 → 記事件 + 寫 `DEGRADED` heartbeat + 下一輪重試。
- **連續 N 次（預設 3）** 同類例外才 latch。任何一次成功的循環把計數歸零。
- latch 之後走 §4.3 的 resume 路徑。

`SEY.RECONCILE_FAILED`（`bot.py` `reconcile()` 排除暫時性網路錯誤後剩下的例外，主要是解析失敗、
交易所回傳非預期結構）**額外套用同一套計數器邏輯，兩碼各自獨立計數**——這條路徑正是 2026-09-11
venv 競態事故實際 latch 的地方（見 rationale），單次失敗就停真倉策略的代價，跟 catch-all 的論證
完全一樣。**其餘七個**原因碼在這兩處之前就已經各自 latch，不受計數器影響——計數器只作用在「連自己
都不知道是什麼」的 catch-all，以及「多半是一次性、但無法歸類成上面任何一個具體原因碼」的
`RECONCILE_FAILED`。（2026-09-15 之前的版本誤寫成「其餘八個」，把 `RECONCILE_FAILED` 也算進不受
影響的那組——JSON 目錄裡 `SEY.RECONCILE_FAILED` 的 `auto_action` 其實從一開始就寫著計數器語言，
兩處互相矛盾，Phase 4d 開工時拍板以此處修正為準。）

### 4.5 事件日誌（`trade_alerts.fleet_event_log`）

**所有偵測結果都進日誌，而且日誌不通知任何人。** 這是本目錄判準的直接結果：57 條路徑裡 25 條
（44%）不給人任何能做得不一樣的決定，那它們該有的紀錄是一行耐久的資料，不是一則告警。Phase 5
的修復機器人 讀這份日誌來回頭評估自己這段期間的判斷（「看一段時間的決策」取代「看每一筆」）。

- append-only JSONL，逐專案一個檔，放該策略的 `audit/`（跟帳本同一個目錄）。
- 形狀與鎖定機制照 `projection_outbox`：一行一個 JSON 物件、附加時取 `flock` 獨佔鎖、解鎖前
  `fsync`、讀取時取共享鎖。格式在 `schemas/fleet-event-log-v1.schema.json`。
- 因為檔案是逐專案的，`code` 存**不帶前綴的條件名**（同 §4.2）；跨機隊聚合或 join 回本目錄時
  由讀取端用 `catalog_code()` 補前綴。
- `evidence` / `details` 的分工同 §4.2。另有 `measurements` 放「這個條件本身只是一個指標」的
  數值：`reconciliation_delta` 寫在這裡、永遠不升級——**2026-09-15（Phase 4e）撤回「聚合偏離
  才開請求」的計畫**，見 §4.7，這個指標永久停在事件日誌這一層，不會有東西讀它去開 §4.6 的請求。
- `risk_tier` 是可選的稽核欄位，記錄寫入當下從本目錄查到的等級。**這個模組自己從不決定等級、
  也從不通知。**
- 讀取時遇到壞行會直接拋錯，不是跳過：這個檔案是證據，靜默丟掉一部分會讓稽核看起來完整而
  其實不是。

### 4.6 錯誤處理請求佇列（`trade_alerts.error_request_queue`）

跨過門檻的錯誤開一張「請求」——請求對錯誤，就像 PR 對 commit：它指名一個條件、帶著證據與本目錄
的風險等級，開著直到有一個 outcome 關掉它。**開請求此時仍然不通知**；Phase 5 的修復機器人 先算出
具體的修復內容；v2 起請求只在需要人時才開（R2 升格、R3），通知附白話步驟與給 AI 的根因追查指令
（只重述問題的通知，等於把機器能做的分析丟回給讀的人做）。

- 佇列放策略的 `audit/`，**刻意不放 `/var/lib/*-control`**——後者是 2770 setgid、ops-control
  可寫，放那裡等於讓 Telegram relay 能偽造待處理項目給修復機器人 去執行（ops-control 已於 2026-10-12
  停用，這條放置規則照舊保留）。
- **R0／R1 永遠不能開請求**，這條規則寫在函式裡而不是留給每個呼叫端自律。R0 的意思是偵測之後的動作
  是固定的、R1 是已經自動做完，所以沒有東西可以讓一張請求「關於」它——那些只進 §4.5 的事件日誌。這與本目錄
  「MECHANICAL 判定不得落在會通知的等級」是同一條判準的兩個執行點。
- 去重鍵是 `(project, code, evidence)` 的 fingerprint：一個條件連續成立 20 個輪詢週期產生
  **一張**請求，不是 20 張。請求被解決之後同一條件再發生，會開**新的一張**——策略確實第二次撞到
  這個問題，值得一張新請求，而不是靜默重開一張已關閉的。
- 關閉狀態四種：`RESOLVED_AUTO`（升格後的 R2 自動重試終於成功）、`RESOLVED_HUMAN`、`SUPERSEDED`
  （同條件帶著不同證據重開）、`WITHDRAWN`（條件自己不再成立）。已關閉的請求拒絕再關一次——
  outcome 是「實際發生了什麼」的稽核紀錄，第二筆會讓歷史對「哪個修復真的跑了」變得有歧義。
- 格式在 `schemas/error-request-queue-v1.schema.json`。

### 4.8 白話通知文字與匯出檔（Phase 7b，`trade_alerts.ops_export`）

**策略不自己推播，ops-notify 代送。** 策略的 env 維持 `ALERTS_ENABLED=false`（2026-08-30 方針），
所以修復機器人 以前呼叫 `publish` 的通知在兩台主機上其實都被靜默丟掉。Phase 7b 改成：策略把要讓人
知道的事整理成 `audit/ops_export.json`，擁有維運頻道的 ops-notify 讀它、每筆只送一次。

- **`operator_message`**（v2 起**每條 entry 必填**）：`{what, direction, steps[], ai_prompt}`＝發生什麼事、
  解決方向、處理步驟、給 AI 的根因追查指令，語氣比照機隊風險登記冊，不用術語。三段皆不得為空；
  `ai_prompt` 在 R2／R3 必填、R0／R1 不得有。v1 只寫了 3 條、「其餘接入時再補」——這正是 v2 要消除的
  「先做一部分、沒登記」，所以 v2 一次補齊 33 條，風險登記冊頁也由它產生。
- **`build_ops_export(fleet_event_log, request_queue, *, project, catalog=None, window_days=7)`**：
  - `notices`：近 `window_days` 天**需要人**的事件——所有 R3，以及 `details.escalated` 為真的 R2
    （R0／R1 永遠不在內，未升格的 R2 也不在內），以 `event_id` 為鍵讓讀取端每筆只送一次。等級以事件上
    記錄的為準，沒記錄才查目錄。`text` 是完整訊息本體：等級標頭 → 目錄標題 → 白話通知三段（發生什麼事／解決方向／處理步驟） → 「技術細節」
    （事件 `details.notice_text`，沒有就用 `summary`）→ 給 AI 的追查指令（目錄的 `ai_prompt`＋本次事件的
    錯誤碼、事件編號與 evidence，可整段貼給 AI）。`critical` 恰好在 R3 時為真。格式 `fleet-ops-export/v2`。
  - `open_requests`：所有未結案請求，附目錄的白話通知三段（發生什麼事／解決方向／處理步驟）與 `ai_prompt`；`handling_started_at` 本版恆為
    `null`，Phase 7e 的「開始處理」按鈕才會寫入。
  - 事件日誌或佇列有壞行時直接拋錯（同 §4.5），不輸出一份看起來完整其實缺一塊的匯出；呼叫端
    best-effort 寫檔，匯出停止更新時由 ops-notify 報 `STALE`。
- **`write_ops_export(path, export)`**：整份原子替換、`0644`。檔案由策略自己的服務帳號寫進
  `audit/`；ops-notify（與已停用的 ops-control）只有群組讀權限，relay 端無法偽造要送的項目（與 §4.6 佇列放
  `audit/` 同一個理由）。
- 格式在 `schemas/fleet-ops-export-v2.schema.json`。

### 4.7 `reconciliation_delta`：撤回聚合計畫（Phase 4e，2026-09-15）

§4.5/4.6 原本規劃 `reconciliation_delta` 是請求佇列的第一個生產者：每筆照存不觸發，只有**聚合
偏離**（連續同向 N 筆 / 移動平均偏離零）才開請求。Phase 4e 開工盤查 trading-main 真實帳本後
**撤回這個計畫**——不是實作方式的問題，是這個訊號本身已經不需要聚合邏輯。

**盤查發現**：拉出 momentum 連續 17 筆、my-crypto 唯一 1 筆有效資料的 `reconciliation_delta`，
每一筆都精確等於 `-(entry_fee + exit_fee)`，誤差在小數點第 6 位。原因：交易所回報的
`exchange_profit` 是手續費前的毛損益，本地 `net_pnl` 是手續費後的淨損益，兩者相減從定義上就
只會得到「負的手續費」——不是雜訊，是一個已知、良性、每筆都會出現、方向永遠一致的系統性偏差。
不管怎麼調整比較公式（比毛損益還是想辦法比淨損益），聚合起來永遠是同一個已知原因，不會有真正
需要人介入的訊號可抓。

**為什麼觀察不到殘留雜訊**：這個指標最初想抓的問題（my-crypto 程式碼開頭第 13 點）是「本地記錄
的進出場價格跟交易所現實脫節，錯誤會沿用進未來的移動停損計算」。這個問題已經被 my-crypto
2026-08-22 的另一個修正（第 14 點：`_fetch_order_info()` 改用交易所確認過的
`dealAvgPrice`/`totalFee` 入帳）從源頭堵住了——本地價格現在本來就是交易所確認過的數字，不會再
脫節，所以 `reconciliation_delta` 剩下的就只有手續費這個已知常數，不會再出現代表真實問題的
離群值。

**結論**：`reconciliation_delta` 永久停在 §4.5 事件日誌這一層，**不建聚合邏輯、不接 §4.6 請求
佇列**。my-crypto 端把原本呼叫的 `alerts.publish("RECONCILE_DELTA_EXCEEDED", ...)` 換成
`append_fleet_event(...)`——後者在 my-crypto 本來就已經是 2026-08-30 起的本地 no-op stub（見
`_LogOnlyAlerts`），這次替換是把稽核紀錄放進機隊統一格式，不是關掉一個正在發送的通知。momentum
維持現狀不動（本來就只寫帳本、完全沒有事件產生）。§4.6 的請求佇列基礎設施留著，等以後真的出現
需要它的訊號源再用。

### 4.9 共用修復執行器（v2-W2，`trade_alerts.repair_runner`，v0.21.0）

漏記平倉（交易所已平倉、帳本只有 `trade_open`）的自動修復，全機隊只有一份程式。策略只提供轉接器
`RepairAdapter`：怎麼從自己的交易所抓證據（`fetch_evidence`）、怎麼用自己的帳本寫入器 staging
（`staging_ledger`）、怎麼排 Google 投影（`queue_projection`）。v2 之前 momentum 與 seykota 各有一份複製。

`run_repair_round(adapter, paths)` 每輪：

| 情況 | 處置 | 等級／代碼 | 通知 |
|---|---|---|---|
| `<PROJECT>_REPAIR_PAUSED` 為真 | 不偵測、不查交易所、不寫帳本；仍刷新 `ops_export.json` | — | 無 |
| 交易所仍有部位（轉接器拋 `PositionStillOpen`） | 還不到修的時候，下一輪再看 | 不記 | 無 |
| 能對應 | 證據檔落地、staging 後整批原子寫入、排 Google 投影 | R1 `VERIFIED_CLOSE_AUTO_REPAIRED` | 無 |
| 損益與交易所差超過 0.01 | 照樣寫入，但 `gross_pnl` 用交易所已實現損益、`net_pnl`／`return_on_margin` 隨之重算；`reconciliation` 記 `pnl_source: "exchange_realized"`、本地數字與差額 | R1 | 無 |
| 多筆同時漏記 | 一輪最多寫一筆，其餘 `deferred`、下一輪依序補（v1 視為阻擋） | — | 無 |
| 查交易所失敗、或結構對不上（平倉方向與開倉不符、成交早於開倉、缺時間戳／trade_id／incident_id、數量加總不等於開倉量、已有 trade_close） | 記一次失敗；同一 trade_id 連續 `escalate_after`（3）次才開請求、事件標 `escalated` | R2 `VERIFIED_CLOSE_REPAIR_FAILED` | 升格時一次 |
| 升格後 | 每輪靜默重試（不再記事件）；成功 → 請求 `RESOLVED_AUTO` | — | 無 |
| 帳本已有這筆的修復痕跡、或整批寫入失敗 | 停手、開請求，永不重試 | R3 `VERIFIED_CLOSE_REPAIR_BLOCKED` | 一次（持續列在 `open_requests`） |
| 有請求開著，但帳本已出現這筆 `trade_close`（人工補好） | 請求 `WITHDRAWN` | — | 無 |

- 通知一律經 `ops_export` 由 ops-notify 代送，執行器本身不推播（策略的 `ALERTS_ENABLED` 關著）。
- 「連續」的計數：只有升格會歸零；「交易所仍有部位」那一輪不算成功也不算失敗。請求關閉後同一筆再出事，從 1 重新算。
- 平倉方向由 `trade_open.side` 推導（long→SELL、short→BUY），沒記方向的開倉用轉接器的 `default_position_side`。
- 加碼（同一 trade_id 多筆 `trade_open`，seykota）視為同一個部位：`find_open_event` 合併數量、加權平均進場價、加總手續費，
  以最早一筆的時間界定查詢範圍；`detect_repair_candidates` 也把它算成一筆交易（v0.21.0 前會被當成兩筆而略過）。
- 「以交易所為準」的判斷寫在 `build_repair_events` 裡，手動流程（`append_repair`）與執行器寫出的帳本列逐欄相同。
  轉接器拿不到某筆成交的已實現損益時，證據標 `exchange_profit_reported: false`，此時不以交易所為準。
- 執行器的三個代碼必須在目錄裡有該策略的條目，否則開跑前就拒絕（事件等級查不到＝沒辦法通知任何人）。

### 4.10 帳本少記交易所成交（g1，`trade_alerts.unrecorded_fill`）

對帳（`exchange_ledger_compare`）把帳本沒記到的交易所成交列在 `evidence.unmatched_exchange_fills` 並判 `DIVERGED`；
2026-09-21 趨勢策略重複送單就這樣在頁面上掛了三天沒人接手。`unrecorded_fill.run_unrecorded_fill_round` 是全機隊唯一的接手者，
跟著各策略的計時器每輪跑一次。使用者 2026-09-25 定案的規則：

- **只有確定是策略自己重複送單才自動更正**：向交易所唯讀查這張單的自訂編號（clientOrderId），跟帳本已記、前後 30 分鐘內同幣種的某張單相同，
  而且那筆交易已平倉、用交易所成交能完整重述（`build_trade_correction`，數量不平就拒絕）——才追加 `trade_correction`（期貨），
  或把那張單的成交補記成 `spot_fill`（競賽策略現貨）。寫完立刻發 `UNRECORDED_FILL_CORRECTED`（R3，不開請求：帳本已正確，要人追重送的根因）。
  同一筆交易在時段內的其他未記訂單（例如 9/21 那筆原生停損的出場單）一起納入重述，但**每一張都要各自證明是策略下的**（跟已記單同一個自訂編號，或帶策略自己的編號特徵），有任何一張查不出來源（例如 App 手動單剛好落在同時段）就整筆不寫（`UNATTRIBUTED_ORDERS`）。每輪最多寫一筆，寫前重讀帳本、寫後確認已涵蓋。
- **其他一律不寫帳本**，開一個請求（同一張單一次）＋發 `UNRECORDED_FILL_UNRESOLVED`（R3，附步驟）：來源不明（`ORIGIN_UNKNOWN`，例如 App 手動下單）、
  重複送單但部位還開著（`POSITION_OPEN`，減倉與否由人決定）、同一筆交易還有來源不明的未記單（`UNATTRIBUTED_ORDERS`）、重述不了（`NOT_RESTATABLE`）、查單持續失敗超過 2 小時（`LOOKUP_FAILED`，之前靜默重試）、
  更正寫入失敗（`WRITE_FAILED`，不重試）、這支策略下單不帶自訂編號（`NO_CLIENT_IDS`，加密策略）。帳本之後記到這張單時請求自動撤回（`WITHDRAWN`）。
- 不下單、不撤單；轉接器對交易所只做唯讀查詢。

## 5. Phase 3 實際落地的程式改動

本 Phase 以設計為主，程式改動限縮在「零風險的標記與命名修正」——不動任何 latch、resume 或交易
決策邏輯：

| repo | 改動 |
|---|---|
| `trade-alerts` | 新增本文件 + catalog JSON + schema + 不變式測試 |
| `ed-seykota-...` | `CLOSE_FILL_PENDING`／`EXIT`／`ENTRY_SKIPPED` 三處 `critical=True` → `False` |
| `my-crypto-bot` | 8 個 `critical=True` 事件名改成目錄碼；兩個誤導性的 `SAFE_HALT` 改成真實語意 |

兩支策略的 dispatcher 目前都是 log-only no-op（`_notify` / `_LogOnlyAlerts`），改動只影響本地
log 行的 `event=` 與 `severity=` 欄位，不影響任何推播、下單或狀態寫入。

**事件名的命名規則**：程式裡發出的事件名用**不帶前綴的條件名**（例如 `PROTECTION_REPLACE_FAILED`），
目錄代碼則是 `<專案前綴>.<條件名>`（`MYC.PROTECTION_REPLACE_FAILED`）。事件來自哪一支策略在
發出的當下一定已知——日誌行、heartbeat、Phase 4 的事件日誌都是逐專案分開的——所以前綴在程式端
是多餘的，join 回目錄只需要「專案 + 事件名」。前綴的用處在跨機隊聚合的場合，屆時由讀取端補上。

## 6. 修改本目錄

- 新增條件：加一筆 entry，`code` 一經發布就不得改指別的條件。
- 改風險等級：連同 `rationale` 一起改，說清楚為什麼判斷變了。
- 每次改動都要跑 `tests/test_fleet_error_catalog.py`；`MECHANICAL` 不得落進會通知的等級這條
  不變式是硬性的，測試擋下來時要改的是判定或等級，不是測試。
- Phase 4a 起另有三條會讀本目錄的不變式，同樣是硬性的：
  `test_fleet_event_log.py::test_prefix_table_reproduces_every_published_catalog_code`
  （`PROJECT_CODE_PREFIXES` 不得與已發布的 `code` 前綴 drift）、
  `test_safe_halt_model.py::test_every_catalog_resume_path_is_one_this_model_implements`
  （entry 不得規定沒有任何策略實作得出來的 resume 路徑）、
  `test_error_request_queue.py::test_r0_and_r1_conditions_can_never_open_a_request`
  （逐筆拿目錄裡的 R0／R1 條件去試開請求，必須全部被拒）。
- v2-W2 起：`test_repair_runner.py::test_the_runner_codes_are_catalogued_the_same_for_every_strategy_that_runs_it`
  要求每支用共用修復執行器的策略都有三個執行器代碼、等級與判定完全一致（R1／R2／R3）；新策略接上執行器前要先補目錄。
- v2 起的白話文字與分級不變式：每條都有 `operator_message` 且三段皆非空、R2／R3 必有 `ai_prompt`
  而 R0／R1 不得有、四級語意固定、只有 R2 帶 `escalate_after`、退役代碼不得重用。改通知文字就是改這份
  JSON——它隨套件發佈，策略重新釘選新版本才會生效。
