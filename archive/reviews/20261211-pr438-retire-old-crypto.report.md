# PR #438 審閱歸檔：舊加密策略標為已停用，觀察區偵測撤掉它的檢查（新加密策略 P5 5.2）

- PR：bcup02/trade-alerts #438
- base：`8a718531f5fd4b451c1d53f4190bb32480268e1b`；最終 head：`19a229aa6b0cc54b847ec0dcd46073ec272a949f`
- squash：`57d7a60`，tag `v0.30.61`
- 審閱：ChatGPT 1 輪 **PASS**（非阻斷建議 4 項）
- CI：run 48760043898，1795 passed

## 內容
- 登記冊 `lifecycle.mycrypto = retired（2026-12-11）`，projects 名稱「加密策略（已停用）」；兩個登記冊頁面重新產生（一致性登記冊已完成 43→28 項）。
- `observation_watch.py`：`_RETIRED_A1_STRATEGIES` 加 mycrypto；a1-stable 必要讀數 11→6（競賽策略 5 軸＋主機時鐘）；撤掉 dev-crypto-x5b、crypto-one-entry-a-day、crypto-stop 與專用函式常數；白名單少 `/opt/my-crypto-bot/state/state.json`；`REPOS` 保留 mycrypto（sources 比對、ETH雙均線組合同 repo）。
- 測試把「運作中策略」範例從 mycrypto 換成競賽策略；−47 測試＝撤掉的三個檢查專屬測試＋必要讀數參數化少 5 個。

## 審閱者列明的非阻斷建議
| 編號 | 內容 |
|---|---|
| FU-438-01 | 分頁名檢查仍寫「兩支策略」，實際只看競賽策略（文案） |
| FU-438-02 | a1-stable 說明仍有「資金費同步、停損查證」等舊加密時代文字 |
| FU-438-03 | 升級、殘留讀數、零通知的回歸測試仍用 momentum／seykota 範例，可補 mycrypto 專屬案例 |
| FU-438-04 | `--only` 會把已撤除檢查的舊 state 合併回來；部署後第一次用正常全量執行，日後讓 `--only` 也過濾 known_ids |

## 教訓
- 撤掉策略時，拿它當「一般範例」的測試很多（分頁名延續、穩定檢查、提醒）；退役前先 grep 測試裡的範例策略，送審時說明哪些是機械替換、哪些改了情境。
- 參數化在常數上的測試，常數變小會讓收集數下降；送審說明測試數變化時要把這部分算進去。

## 部署
開發機 `/opt/observation-watch` 換單檔，必須早於 A1 維運通知關掉舊加密目標；部署後第一次用正常全量執行（不用 `--only`）。登記冊重發一致性登記冊與風險登記冊。
