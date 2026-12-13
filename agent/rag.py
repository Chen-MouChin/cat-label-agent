"""檢索：multilingual-e5 向量 ＋ BM25 關鍵字，用 RRF 合併（沿用 HW7 的做法）。

知識庫是 data/claims.json 的主張（HW10 貓糧 Wiki、HW11 計算器、本專案的公式），每條都已回原文比對過。
低於門檻就回傳空的，讓 Agent 說「查不到」。
"""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODEL_NAME = "intfloat/multilingual-e5-large"
MIN_COS = 0.0           # 不用分數門檻：e5 分數擠在一起分不開，相關與否交給 Agent 判斷（見 DEVLOG）
_state = {}


def _tokens(text: str) -> list:
    text = text.lower()
    words = re.findall(r"[a-z0-9]+(?:\.[0-9]+)?", text)
    han = re.findall(r"[一-鿿]", text)
    return words + ["".join(han[i:i + 2]) for i in range(len(han) - 1)] + han


def _load():
    if _state:
        return _state
    from rank_bm25 import BM25Okapi
    from sentence_transformers import SentenceTransformer
    data = json.loads((ROOT / "data" / "claims.json").read_text(encoding="utf-8"))
    docs = []
    for cid, c in data["claims"].items():
        src = data["sources"].get(c["src"], {})
        docs.append({"id": cid, "zh": c["zh"], "quote": c["quote"], "source": src.get("short", c["src"]), "page": c["page"],
                     "text": f"{c['zh']} {c['quote']}"})
    model = SentenceTransformer(MODEL_NAME)
    emb = model.encode(["passage: " + d["text"] for d in docs], normalize_embeddings=True)
    _state.update(docs=docs, model=model, emb=emb, bm25=BM25Okapi([_tokens(d["text"]) for d in docs]))
    return _state


def retrieve(query: str, k: int = 5, rrf_k: int = 60, min_cos: float = MIN_COS) -> list:
    s = _load()
    q = s["model"].encode(["query: " + query], normalize_embeddings=True)[0]
    cos = s["emb"] @ q
    bm = s["bm25"].get_scores(_tokens(query))
    rank_v = {i: r for r, i in enumerate(sorted(range(len(cos)), key=lambda i: -cos[i]))}
    rank_b = {i: r for r, i in enumerate(sorted(range(len(bm)), key=lambda i: -bm[i]))}
    # 候選＝向量前 k 名 ∪ 關鍵字前 k 名（關鍵字分數大於 0），再用 RRF 排序：避免只在一邊排很前面的被擠掉
    cand = {i for i, rk in rank_v.items() if rk < k} | {i for i, rk in rank_b.items() if rk < k and bm[i] > 0}
    fused = sorted(cand, key=lambda i: -(1 / (rrf_k + rank_v[i]) + 1 / (rrf_k + rank_b[i])))
    out = []
    for i in fused:
        if cos[i] < min_cos:
            continue
        d = s["docs"][i]
        out.append({**{x: d[x] for x in ("id", "zh", "quote", "source", "page")}, "score": round(float(cos[i]), 3), "bm25": round(float(bm[i]), 2)})
        if len(out) >= k:
            break
    return out
