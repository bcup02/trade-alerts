# 審閱歸檔：PR #412 名詞對照表：動能策略進入封存、加密策略定案新舊稱呼（P0 0.5）

- PR：bcup02/trade-alerts #412，squash 5aa08ab30e0d12290d9825166d08ec89badb4d88（最後 head e0f42b6ac8df1ed7c798b2439fab194bd1859504，base 451f7beeeee6ad3e4d7ebc726fcefdacffc20f47）。
- 審閱者：ChatGPT，2 輪。head 2a3183d2 → BLOCK（412-01）；head e0f42b6a → PASS。
- 內容：fleet-glossary.json 的 strategy.momentum（definition、note）與 strategy.mycrypto（definition、note）；重新產生 docs/guides/fleet-rollout-register.html。zh、id、retired、en 零變更。
- CI：首輪 run 46925437108（1715 passed）；最後 run 46930598049（1715 passed）。
- BLOCK-412-01：definition 寫「機隊回測報告網站已不再顯示」，但對應的 fleet-backtest PR #225 當時還沒合併。已改成「機隊回測報告網站隱藏動能策略，見 fleet-backtest 的 PR #225」。
- 審閱者未做：沒有重新核實停用的歷史原始紀錄（動能 11/06、加密 11/21）；沒有本地重跑 render_guides.py。
- 教訓：文件裡寫「已完成」的跨 repo 狀態，要等對應 PR 合併並發布後才寫，或寫成指向 PR 的說法。
- 部署：不用；合併後已重發一致性登記冊（第 114 版，版本碼 0289298585ca3e93）。
- 隔離：不接觸 /opt、/etc、/var/lib、systemd、交易所、Google、實機帳本。
