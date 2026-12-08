# Help Me Tidy 前端

Gradio 6 介面位於 `front_end/`，透過 FastAPI 查詢工作階段並送出整理操作。安裝及啟動命令見 [專案 README](../README.md#本機前後端與-gemini)，展示流程見 [第 8 步驗收](../STEP8_ACCEPTANCE.md)。

## 本機執行

前端預設連到 `http://127.0.0.1:8000/api/v1`，可透過 `TIDY_API_BASE` 調整。埠號被占用時可設定 `GRADIO_SERVER_PORT`。介面預設在本機開啟，`GRADIO_SHARE=true` 可為公開展示資料建立分享連結。

## API 與恢復工作階段

前後端以 [FRONTEND_API.md](../FRONTEND_API.md) 為準。寫入帶 `request_id` 與 `expected_revision`，逾時／429／503 重送時沿用原 `request_id`。

重新載入依 `SessionState` 還原對話、最新位置與計畫。照片優先讀取 `.tidy_cache/` 的備份，缺少時呼叫 `GET /sessions/{sid}/images/{image_id}`。快取位置可用 `TIDY_CACHE_DIR` 調整。

瀏覽器 localStorage 保存工作階段清單。移除清單中的對話會清除該項的本機備份，資料仍保存在伺服器的 SQLite 與圖片目錄。常用物品的勾選狀態與跨裝置列出工作階段仍待實作。
