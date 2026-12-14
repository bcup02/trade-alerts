# 審閱歸檔：bcup02/trade-alerts#460 — 錯誤目錄 sources 行號改回指到正確的程式，並加檢查（f-114）

- 審閱者：ChatGPT（使用者貼回）
- 合併：b524eb6c93c9281820f292fe94237510a571d2eb（squash）
- 通過的 head：67ca7575fb13841f68c49d9cda52929e3c5e1a58（base 1ef90b4dc1e3149613998bce52de80999dc22dc8）
- CI：run 49285261398，2095 passed（base 2077）
- 部署：不需要；沒有升版、沒有 tag。
- 隔離：審閱者全程 GitHub 唯讀，未接觸 /opt /etc /var/lib systemd 交易所 Google 實機帳本。開發端只在 A1 做唯讀查詢（各部署複本的 commit），沒有改任何主機。

## 三輪結果
| 輪 | head | 結論 | 內容 |
|---|---|---|---|
| 1 | 6dcf65b | BLOCK | 01 同函式相同行的分支互換假通過；02 --record 會認證被改錯的引用；03 搬移撞號遺失錨點、失敗後檔案已被改寫 |
| 2 | 20f9fad | BLOCK | 04 單用 --recertify 會順手認證其他條目的新增引用 |
| 3 | 67ca757 | PASS | 四項全部關閉 |

## 重點
- 175 個引用中 146 個改行號，目錄其他欄位零變更；約 20 筆對不上原意、人工判斷（清單在 PR 描述）。
- 換登記冊 sources 版本時：`python scripts/verify_catalog_sources.py --repin <repo>=<SHA>`；認不出的自己改行號後 `--recertify ERR-NNN`。
- CI 讀不到策略與 ops-notify 私有 repo，那部分要在工作機L 手動跑整支腳本。

## 教訓
- 「行文字＋第幾個」認不出分支，要連整個函式一起比。
- 工具的每個「接受」參數都要問：沒被指定的東西會不會順便被接受；參數組合要各寫一個拒絕測試。
- 改檔工具先在記憶體算完、整份通過才寫。

## 非阻斷限制
- 函式指紋忽略空白行與行尾空白；目錄與錨點兩個檔案的寫入不是原子交易。
- 登記冊 eth-dual-ema 的 sources 仍是 93039e5（沒有 eth_dual_ema/），本 PR 不處理。
