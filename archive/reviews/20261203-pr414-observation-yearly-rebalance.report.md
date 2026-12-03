# 審閱歸檔：PR #414 觀察區偵測：每年各半調回的到期提醒（yearly-rebalance，f-103）

- PR：bcup02/trade-alerts #414，squash 946d5a403fa1509a6ea665bd4f208e18eeb651ad（最後 head 9cc35f356971f7dfcb1ffbe9b0eb98a8681a1f67，base 726f60a45fbea9911fa9987778339df56ca98807）。
- 審閱者：ChatGPT，5 輪。第 1～4 輪 BLOCK；第 5 輪 PASS。
- 內容：scripts/observation_watch.py（+55／−6）、tests/test_observation_watch.py（+78／−0）、docs/observation-watch.md（+9）。對 base 沒有刪改任何既有測試；可讀路徑白名單與 base 相同。
- 行為：每年 1/1 00:30 UTC（台北 08:30）起提醒年度各半調回到期，每 7 天一次，直到 `confirm yearly-rebalance --key <state:key>`；不讀任何檔案、不判斷能否轉帳、不算金額。
- CI：最後 run 47141558755（1722 passed；原始 base 1715 passed）。
- BLOCK 歷程：第 1～4 輪的檢查會判定「可以轉帳」，審閱者接連擋在判定依據（執行前快照、型別與缺值、競賽與流星版快照產生程式的寬鬆處理、通知送達後的撤銷）。第 4 輪後使用者選 A：只提醒到期，所有判定、撤銷邏輯與新增可讀路徑移除。
- 非阻斷提醒（未做）：NB-414-R5-01 通知標題仍是「條件已到，需要你確認」；NB-414-R5-02 confirm 比對最後保存的週次；NB-414-R5-03 confirm 遇狀態鎖錯誤仍回 0，要看有沒有「已確認」輸出，狀態檔故障告警可另改善。
- 另案：流星版合約帳戶快照對異常回應的寬鬆處理仍在（進度頁 f-106）。重新加入任何放行或金額判斷都要重新審閱。
- 教訓：功能擴到「程式授權動真錢」之前，先拿簡單版讓使用者選。
- 審閱者未做：沒有本地重跑測試或故障注入；沒有實測 LINE／Telegram 傳送。
- 部署：合併後只換開發機 /opt/observation-watch 單檔；正式機不需部署。
- 隔離：審閱期間不接觸 /opt、/etc、/var/lib、systemd、交易所、Google、實機帳本、主機 SSH。
