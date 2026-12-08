# 第 8 步 測試與交付

啟動方式見 [主 README](README.md#本機前後端與-gemini)。以下紀錄涵蓋 2026-12-08 的真實 Gemini 驗收、可重跑的離線測試，以及 A、C 的共同展示流程。

## 測試對照

| 待辦目標 | 驗收證據 |
| --- | --- |
| 一般照片與明確需求 | 使用 [Nono cocon 的公開書桌照片（CC0）](https://commons.wikimedia.org/wiki/File:Full_view_of_desk.jpg) 走 FastAPI 上傳、分析、確認與首次規劃。Gemini 回傳 `plan_ready`，SQLite 保存 v1。以 Python 驗證配置符合指定桌面及禁止進抽屜兩項限制，容量仍標示 `unknown`。固定案例另見 [test_planning.py](tests/test_planning.py)。 |
| 封閉抽屜與遮擋 | 同一張照片中的三個封閉抽屜保留未知可用性、空尺寸及待確認問題，沒有物品被觀察在抽屜裡。右上角僅部分入鏡的小物也標為待確認。[test_scene.py](tests/test_scene.py) 驗證未知值保留，[test_app.py](front_end/test_app.py) 驗證前端允許保留未知區域並送出規劃。 |
| 修正名稱、沿用 ID | 用實際分析結果把相框改為「展示用金框相片」，確認回應保留原 `item_id`，保存的計畫步驟使用新名稱。另見 [test_main.py](backend/test_main.py)、[test_storage.py](backend/test_storage.py)。 |
| 回報放不下、保留無關進度 | [test_gemini.py](backend/test_gemini.py) 驗證課本改放書架中層，計畫只增加一版，計算機已完成步驟保留原 ID 與完成時間。 |
| 需求衝突 | [test_planning.py](tests/test_planning.py) 與 [test_agent.py](tests/test_agent.py) 驗證互斥要求回 `needs_input`，原計畫和進度保留。 |
| 未登錄物品與僅建議位置 | [test_agent.py](tests/test_agent.py) 和 [test_gemini.py](backend/test_gemini.py) 驗證未知物品回覆查無紀錄。有建議時保留 `location: null` 並另列建議。 |
| 更新位置與歷史 | [test_storage.py](backend/test_storage.py) 驗證改放後查詢回傳最新確認位置，SQLite 保留兩次確認紀錄。 |
| 工具／模型逾時、錯誤與重送 | [test_agent.py](tests/test_agent.py) 驗證有限重試、重複工具中止及寫入結果不明時先重讀。[test_main.py](backend/test_main.py) 驗證相同 `request_id` 重播與不同 payload 衝突。 |
| 重新載入 | [test_storage.py](backend/test_storage.py) 重新開啟 SQLite 並驗證已保存進度；[test_main.py](backend/test_main.py) 確認重啟後仍可取回照片，其他工作階段查不到。[test_app.py](front_end/test_app.py) 確認缺少本機備份時還原照片和待答問題。 |

## 重跑離線測試

在專案根目錄依 README 安裝三份套件清單。離線測試不需要 API 金鑰。以下命令可避免本機 `.env` 設定選用其他模型供應商。

```powershell
$env:PYTHON_DOTENV_DISABLED = '1'
$env:GRADIO_ANALYTICS_ENABLED = 'False'
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s backend -t .
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s front_end
Remove-Item Env:PYTHON_DOTENV_DISABLED
```

2026-12-08 通過 96 項測試，包含 62 項核心、32 項後端及 2 項前端測試。

離線固定案例可執行下面兩個命令。`plan` 輸出應可解析為 JSON，並將計算機留在桌面可用側。`feedback-demo` 輸出 `result.status = "plan_ready"` 和 `result.plan.plan_version = 2`。

```powershell
.\.venv\Scripts\python.exe -X utf8 -m help_me_tidy plan examples/planning_scene.json --message '計算機每天用，不要放進抽屜，桌面左邊要留空'
.\.venv\Scripts\python.exe -X utf8 -m help_me_tidy feedback-demo
```

## A、C 共同展示

1. 啟動 FastAPI 與 Gradio。選用一張可交付給模型處理的照片，畫面需包含至少兩件可移動物品、抽屜與另一個備用收納區。先說明物品及明確限制，例如「計算機每天用，不要放抽屜。課本優先放第一層抽屜」。
2. 到「辨識結果」核對物品、區域和未知尺寸。把課本改名為「微積分課本」，依現況確認必要的區域，其餘可保留未知。確認後查看版本 1，並核對計算機未放抽屜。
3. 在「待辦清單」完成計算機的步驟，再回報「第一層抽屜放不下微積分課本，書架中層可用」。檢查新版只調整課本，原計算機步驟保留已完成狀態。
4. 先問「微積分課本在哪裡？」確認回覆為僅建議位置。再到「物品位置」明確保存實際位置，重新查詢。調整一次位置，確認查詢回傳最近一次確認。
5. 保留 SQLite 與後端照片目錄並重啟後端。從同一瀏覽器的對話紀錄開啟該工作階段，核對照片、計畫版本、進度和最後確認位置。若要驗證無快取時的下載，在重啟前端前將 `TIDY_CACHE_DIR` 指向新目錄。

共同展示待 A、C 實際參與。展示後記錄日期、參與者、模型版本、各步驟結果，以及需要重現的 `request_id`。

## 交付物與版本

- Python 模組在 [help_me_tidy/](help_me_tidy/)，FastAPI 與 SQLite 在 [backend/](backend/)，Gradio 在 [front_end/](front_end/)。
- 資料格式與範例回應見 [FRONTEND_API.md](FRONTEND_API.md) 及 [BACKEND_API.md](BACKEND_API.md)，Agent 工具契約見 [TOOLS_API.md](TOOLS_API.md)。
- 離線範例包含 [辨識場景](examples/scene.json)、[規劃輸入](examples/planning_scene.json)及[規劃輸出](examples/planning_result.json)。
- Windows 驗證環境為 Python 3.10.11、google-genai 2.33.0、Pydantic 2.14.4、Pillow 12.3.0、python-dotenv 1.2.4、FastAPI 0.162.5、Uvicorn 0.54.0、python-multipart 0.0.32、httpx2 2.14.0、Gradio 6.33.0、requests 2.34.2。真實照片測試要求的模型與 Gemini 回報版本均為 `gemini-3.6-flash`。

## 已知限制與選配功能

- 收納容量和實際尺寸需要使用者確認。二次規劃與位置查詢已有離線整合驗證，本次真實 Gemini 測試執行到首次規劃。
- 展示採本機單使用者流程。瀏覽器保存工作階段清單，跨瀏覽器清單、登入與權限隔離待實作；照片取回依工作階段與圖片 ID。
- 常用勾選畫面在重新載入後仍待還原。位置歷史保存在 SQLite，目前界面查詢顯示最近一筆。
- 本輪驗證使用 Windows 本機 Python。Docker 引擎未啟動，後端映像尚未重建驗證。可選的 OpenAI 相容規劃與對話服務也未驗收。
- 多 Agent、向量資料庫、自行訓練模型與圖片生成不在第一版範圍。
