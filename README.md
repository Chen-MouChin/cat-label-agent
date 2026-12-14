# 貓糧標籤助理：拍標籤、算清楚、附出處

生成式 AI 課程期末專案。拍下貓食包裝的保證分析，讓 Agent 讀出數字、換算、回答飼主的問題。每個數字都由程式計算，每句說法都附指引出處與頁碼。

- **重播網頁（真實執行紀錄）**：https://chen-mouchin.github.io/cat-label-agent/
- 開發紀錄：[DEVLOG.md](DEVLOG.md)（每一輪改了什麼、為什麼、改完的數字）

## 流程

1. **讀標籤**：視覺 LLM 讀照片，OCR（RapidOCR）同時讀一次，兩邊交叉比對。
   - 多語標籤只讀繁體中文面板；標示「每份幾克」的，由 Python 換算成百分比。
   - **原文自我一致檢查**：模型填的每個數字，都必須出現在它自己抄下的原文裡，否則不採用。
   - 只有 OCR 讀到的值不採用，只用來比對。不一致、只有一邊讀到的欄位，交給飼主對照包裝確認。
   - 加總檢查：超過 110% 停下來，100.5%～110% 提醒（標示值是最少／最多）。
   - 熱量交叉檢查：標籤有寫熱量時，用讀到的成分代入 NRC 公式估算，差超過 30% 停下來（同一張模糊照片，模型有時留空、有時硬猜）。
2. **Tool Use Agent**：LLM 只選工具、填參數；數字一律由 Python 算。

   | 工具 | 做什麼 |
   |---|---|
   | `analyze_label` | 乾物換算、碳水推估、NRC 代謝能公式（缺纖維或灰分就回報算不出來） |
   | `daily_energy` | 每天熱量範圍（FEDIAF、WSAVA、幼貓、依體態評分估理想體重） |
   | `feeding_plan` | 熱量換成每天、每餐的克數範圍 |
   | `reference_check` | 對照 FEDIAF 成貓最低建議量 |
   | `search_guidelines` | 檢索 95 條有出處的說法（e5-large 向量＋BM25，RRF 合併） |

3. **引用核對**：另一次 LLM 呼叫逐句檢查回答。
   - 對貓或食物下判斷的句子，都要被它引用的出處支持；只描述助理做了什麼的句子不用。
   - 有不支持的句子就退回改寫一次；還是不支持，程式直接刪掉並註明刪了幾句。
   - 每一條出處都拿英文原句回原文逐頁比對過（`scripts/check_claims.py`）。

## 結果（Claude Opus 5.5）

| 評估 | 結果 |
|---|---|
| 讀標籤：8 款實拍標籤 × 8 欄 | 視覺 LLM 93.8%（Groq qwen3.8-27b 89.1%、OCR 56.2%）；讀錯的 4 格全部被標出來 |
| Agent：12 題 | 工具 12／12、計算題數字 6／6、出處 12／12、該拒答的 3／3 |
| 最後答案裡沒有出處的句子 | 1 句（程式已刪除）；9 份初稿被退回改寫 |
| 對照組：同樣的計算題直接問 LLM | 1／5 和出處的算法一致，其餘自選公式、沒說來源 |

## 執行

```
python -m venv .venv --system-site-packages
.venv\Scripts\pip install -r requirements.txt
set ANTHROPIC_API_KEY=...        # 或先 ant auth login
.venv\Scripts\python server.py   # http://127.0.0.1:8790（即時模式）
```

- 評估：`python eval/run_read_eval.py 3`、`python eval/run_agent_eval.py`。實拍照片不公開，讀標籤評估需要 `eval/private/photos.json`。
- 重播網頁：`python scripts/build_replays.py` 產生 `docs/`（GitHub Pages 從 main 的 /docs）。
- 換後端：環境變數 `LLM_BACKEND=groq`（需 `GROQ_KEY_FILE`）或 `ollama`。

## 限制

- 只處理「保證分析」的數字。營養標示的「膳食纖維」和保證分析的「粗纖維」不同，程式目前分不出來。
- 模型可能連抄寫原文都編造（Groq 曾在原文裡編出包裝沒有的纖維和磷），只能靠 OCR 比對和飼主確認擋下。
- 參考值只說高於或低於；不下診斷，不評論某款食品適不適合某種疾病。
- 標籤照片含品牌，不公開；評估與重播只用 A～H 代號。
