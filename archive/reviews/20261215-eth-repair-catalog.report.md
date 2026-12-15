# PR #468 審閱歸檔：ETH雙均線組合修復機器人條目與共用小函式公開（v0.30.68）

- PR：bcup02/trade-alerts #468；squash `7e8bedb`（base main `4029e60`）；tag `v0.30.68`；審閱 AI：ChatGPT；共 2 輪；11 檔。
- 第 1 輪 BLOCK（head `804be85`，run 49524454344，2110 passed）：ERR-151、ERR-152 寫「帳本出現那筆交易的平倉就撤回請求」，但 ETH 帳本允許部分平倉，部分平倉不代表補好。
- 第 2 輪 PASS（head `8e34a3f`，run 49525149702，2110 passed）：撤回條件改為前次初始化補到剛好歸零且整份帳本重播與品質檢查通過；審閱者核對了 my-crypto-bot 的 backfill 驗證，未 checkout、未重跑 pytest、未跑完整 anchor checker。
- 內容：ERR-150～153（ETH.VERIFIED_CLOSE_AUTO_REPAIRED R1／FAILED R2／BLOCKED R3／RECURRING R3）、登記冊 4 列（pending）、`repair_runner` 的 `failures_since_last_escalation`／`notice_text`／`replayed_notice` 公開、重複補寫判斷抽成 `plan_recurring_notice`（執行器行為不變）。
- 教訓：條目文字（尤其撤回／結案條件）要對照該策略自己的帳本語意（ETH 有部分平倉），不能照抄其他策略的簡化條件；審閱者點出 3b 要注意的契約：失敗計次先依線別與帳戶篩事件、部分平倉保留請求、被修復的前次初始化歸零不是要求目前部位為零。
- 未做：ETH 自動回補本體（3b）、單元與計時器（3c）；兩個登記冊頁面尚未重發（合併後才發）；ETH 條目的策略端來源行號等 3b 補。
