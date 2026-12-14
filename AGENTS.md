# 給 AI 助理的工作說明

這個 repo 是「貓糧標籤讀取 Agent」（生成式 AI 課程期末專案）。改東西之前先讀 README.md 和 DEVLOG.md。

## 規則

- 一律用繁體中文寫說明與回覆。
- **數字只能由 Python 算。** LLM 只負責讀標籤、選工具、填參數、寫說明。不要讓 LLM 直接回答熱量、克數、百分比。
- **每個數字和說法都要有出處編號**（`data/claims.json`）。新增出處後執行：
  - `python scripts/build_claims.py`
  - `python scripts/check_claims.py`，結果要 FAIL 0。
- **公開的檔案不放品牌與照片。** 實拍標籤照片路徑在 `eval/private/`（不進版控）。評估與重播只用 A～H 代號。
- **金鑰不印出、不寫進檔案、不 commit。** Claude 金鑰讀環境變數 `ANTHROPIC_API_KEY`；Groq 金鑰讀 `GROQ_KEY_FILE` 指到的檔案。
- 不寫醫療判斷（例如「適合腎病貓」），也不寫「應該吃」「足夠」這種結論。
- 本機伺服器只綁 127.0.0.1；改 server.py 時保留 Host／Origin 檢查與 token。
- 改了提示或工具，要重跑兩個評估，結果寫進 DEVLOG.md：
  - `python eval/run_read_eval.py 3`
  - `python eval/run_agent_eval.py`
- Git：commit 前先 `git fetch`，落後就 `git pull --rebase`，有衝突就停下來問。

## 檔案

| 路徑 | 內容 |
|---|---|
| `agent/llm.py` | LLM 後端（Claude 預設；Groq、Ollama 保留），記錄每次呼叫 |
| `agent/read.py` | 視覺 LLM 讀標籤、OCR 交叉比對、加總檢查 |
| `agent/tools.py` | 五個工具（計算與檢索），Agent 只能透過它們拿數字 |
| `agent/rag.py` | e5-large 向量檢索＋BM25，用 RRF 合併 |
| `agent/agent.py` | 工具迴圈、引用核對、退回改寫、刪除不支持的句子 |
| `server.py`、`ui/` | 本機示範介面（即時模式） |
| `docs/` | GitHub Pages：重播真實執行紀錄 |
| `eval/` | 兩個評估與標準答案 |
