# 審閱歸檔：bcup02/trade-alerts#457 — 錯誤遮蔽保留拒單原因、堆疊追蹤不帶原文（f-113，v0.30.65）

- 審閱者：ChatGPT（使用者貼回）
- 合併：e654f38a238f4bc525f826c9edddecafaa45847c（squash），tag v0.30.65；2026-12-14
- 通過的 head：a3d65604e965dcd155f1ce2987cd43056b269ad5（base 2c9f95388e595c6f1a318f75f52407577d4c41ef）
- CI：run 49205590152，2077 passed（base 2045）
- 部署：本 PR 不需部署；競賽策略、流星版、維運通知另開改釘 PR。

## 三輪結果
| 輪 | head | 結論 | 內容 |
|---|---|---|---|
| 1 | f9a615e | BLOCK | DB-01 回應 msg 用字元白名單仍可帶出機密；DB-02 堆疊印原始碼行；DB-03 例外群組原文照印；DB-04 格式器自身可能拋例外 |
| 2 | c428a99 | BLOCK | DB-04A：降級只攔 Exception，KeyboardInterrupt 等會穿出 |
| 3 | a3d6560 | PASS | 四項全部關閉 |

## 教訓
- 外部文字不能用「字元長得安全」判斷，只能和固定清單整句比對。
- 安全渲染本身要能在任何失敗下不印原文：不只最後的訊息，整條路徑都要有降級，且要攔 BaseException。
- traceback.format_list 會印原始碼行；測試用變數引用機密抓不到，要用字面值。

## 下游改釘時要查（審閱提醒）
- 只涵蓋安裝時已存在的 root handler 與主執行緒／threading 未攔截例外；訊息或參數裡直接放例外物件的地方要改用 describe_error。
- 依賴 record.exc_info 的自訂結構化 formatter 會拿不到它。
