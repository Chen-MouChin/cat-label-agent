"""Agent 可以呼叫的工具。數字一律由這裡的 Python 計算，LLM 只負責選工具、填參數。

每個工具的結果都附 claims（出處編號，對應 data/claims.json），回答時要照實引用。
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CLAIMS = json.loads((ROOT / "data" / "claims.json").read_text(encoding="utf-8"))


def r(x, d=1):
    return None if x is None else round(x, d)


# ---------------------------------------------------------------- 1. 標籤換算
def analyze_label(protein, fat, moisture, fiber=None, ash=None, calcium=None, phosphorus=None, kcal_per_100g=None):
    p, f, m = float(protein), float(fat), float(moisture)
    fib = None if fiber is None else float(fiber)
    if not 0 <= m < 100:
        return {"error": "水分要在 0–100% 之間"}
    s = p + f + (fib or 0) + m + (float(ash) if ash is not None else 0)
    if s > 110:
        return {"error": f"加總 {s:.1f}% 超過 110%，請先確認標籤數字"}
    dm = 100 - m
    on_dm = lambda x: None if x is None else float(x) / dm * 100
    out = {"dry_matter_pct": r(dm), "on_dry_matter_pct": {"protein": r(on_dm(p)), "fat": r(on_dm(f)), "fiber": r(on_dm(fib)),
           "ash": r(on_dm(ash)), "calcium": r(on_dm(calcium), 2), "phosphorus": r(on_dm(phosphorus), 2)},
           "claims": ["C-DM-01", "C-DM-02"]}
    nfe, missing = None, []
    if fib is None:
        missing.append("粗纖維")
    if ash is None:
        missing.append("灰分")
    if s > 100.5:
        missing.append("（加總超過 100%）")
    if missing:
        out["cannot_estimate"] = f"標籤沒有{'、'.join(missing)}，無法用差值估算碳水（無氮抽出物），也無法用 NRC 公式估算代謝能"
        out["claims"].append("C-CARB-02")
    if not missing:
        nfe = max(0.0, 100 - (p + f + fib + float(ash) + m))
        out["nfe_pct_as_fed"] = r(nfe)
        out["nfe_pct_dm"] = r(on_dm(nfe))
        out["claims"] += ["C-CARB-02", "C-CARB-03"]
    me = None
    if nfe is not None:
        ge = 5.7 * p + 9.4 * f + 4.1 * (nfe + fib)
        dig = 87.9 - 0.88 * on_dm(fib)
        de = ge * dig / 100
        me = de - 0.77 * p
        out["me_nrc_kcal_per_100g"] = r(me)
        out["me_steps"] = {"GE": r(ge), "digestibility_pct": r(dig), "DE": r(de), "ME": r(me)}
        out["claims"] += ["F-ME-05", "F-ME-01", "F-ME-02", "F-ME-03", "F-ME-04"]
    kcal = float(kcal_per_100g) if kcal_per_100g else me
    out["kcal_per_100g_used"] = r(kcal)
    out["kcal_source"] = "標籤" if kcal_per_100g else ("NRC 預估" if me is not None else None)
    if kcal:
        per1000 = lambda x: None if x is None else float(x) / kcal * 1000
        out["per_1000_kcal_g"] = {"protein": r(per1000(p)), "fat": r(per1000(f)),
                                  "phosphorus": r(per1000(phosphorus), 2), "calcium": r(per1000(calcium), 2)}
    if calcium and phosphorus:
        out["ca_p_ratio"] = r(float(calcium) / float(phosphorus), 2)
    if not kcal_per_100g:
        out["claims"].append("C-KCAL-01")
    return out


# ---------------------------------------------------------------- 2. 每日熱量（與 HW11 計算器相同）
KITTEN = [(4, 2.0, 2.5), (9, 1.75, 2.0), (12, 1.5, 1.5)]
OVER = {6: (0.10, 0.15), 7: (0.20, 0.30), 8: (0.30, 0.40), 9: (0.40, None)}


def daily_energy(weight_kg, life_stage="adult", activity="indoor", age_months=None, ideal_weight_kg=None, bcs=None):
    w = float(weight_kg)
    if not 0.5 <= w <= 15:
        return {"error": "體重請在 0.5–15 公斤之間"}
    mw = w ** 0.67
    rows, claims = [], []
    if life_stage == "kitten":
        if age_months is None:
            return {"error": "幼貓要提供月齡"}
        band = next((b for b in KITTEN if float(age_months) < b[0]), None)
        if not band:
            return {"error": "12 個月以上請用成貓"}
        rows.append({"method": "FEDIAF 幼貓", "low": round(band[1] * 100 * mw), "high": round(band[2] * 100 * mw),
                     "note": "倍數乘在 100 × 體重^0.67 上（原表沒指定基準，這是假設）"})
        claims += ["C-CALC-03", "C-KCAL-08"]
    else:
        if activity == "active":
            rows.append({"method": "FEDIAF 活動的成貓", "low": round(100 * mw), "high": round(100 * mw)})
            claims += ["C-CALC-02", "C-KCAL-08"]
        else:
            rows.append({"method": "FEDIAF 結紮或住室內的成貓", "low": round(52 * mw), "high": round(75 * mw)})
            claims += ["C-CALC-01"]
        a, b = 100 * mw, 130 * w ** 0.4
        rows.append({"method": "WSAVA 理想體態成貓", "low": round(min(a, b)), "high": round(max(a, b))})
        claims += ["C-KCAL-09", "C-CALC-07"]
    out = {"kcal_per_day": rows, "claims": claims}
    if bcs is not None and int(bcs) in OVER:
        lo, hi = OVER[int(bcs)]
        out["ideal_weight_estimate_kg"] = {"high": round(w / (1 + lo), 1), "low": None if hi is None else round(w / (1 + hi), 1),
                                           "note": "依 FEDIAF 體態表的超重比例估計；9 分沒有上限"}
        out["claims"] += ["C-CALC-14", "C-CALC-15"]
    if ideal_weight_kg:
        t = float(ideal_weight_kg)
        if not 0.5 <= t < w:
            return {"error": "理想體重要小於目前體重"}
        rer = 70 * t ** 0.75
        out["weight_loss"] = {"rer": round(rer), "kcal_per_day": round(rer * 0.8), "ideal_weight_kg": t}
        out["note"] = "減重時用理想體重算的減重熱量；上面的維持量用目前體重算，只供對照"
        out["claims"] += ["C-CALC-04", "C-CALC-05", "C-CALC-06"]
    return out


# ---------------------------------------------------------------- 3. 每日份量
def feeding_plan(kcal_per_day_low, kcal_per_day_high, kcal_per_100g, reserve_treats=False, meals=3):
    lo, hi, k = float(kcal_per_day_low), float(kcal_per_day_high), float(kcal_per_100g)
    if k <= 0:
        return {"error": "每 100 克熱量要大於 0"}
    factor = 0.9 if reserve_treats else 1.0
    g = lambda kcal: round(kcal * factor / k * 100)
    out = {"grams_per_day": [g(lo), g(hi)], "grams_per_meal": [round(g(lo) / meals), round(g(hi) / meals)], "meals": meals,
           "claims": ["C-FEED-01", "C-FEED-08"]}
    if reserve_treats:
        out["treat_kcal_max"] = [round(lo * 0.1), round(hi * 0.1)]
        out["claims"].append("C-TRT-01")
    return out


# ---------------------------------------------------------------- 4. 對照參考值
def reference_check(protein_dm=None, fat_dm=None, calcium_dm=None, ca_p_ratio=None, purpose="complete"):
    """對照 FEDIAF 成貓完整食品的最低建議量（每 100 克乾物）。只陳述高於或低於，不評論食品好壞。"""
    out, claims = [], []
    if protein_dm is not None:
        out.append({"item": "蛋白質（每 100 克乾物）", "value": protein_dm, "fediaf_min": {"75 大卡": 33.3, "100 大卡": 25.0},
                    "compare": "高於兩個最低值" if protein_dm >= 33.3 else ("介於兩個最低值之間" if protein_dm >= 25.0 else "低於兩個最低值")})
        claims.append("F-REF-01")
    if fat_dm is not None:
        out.append({"item": "脂肪（每 100 克乾物）", "value": fat_dm, "fediaf_min": 9.0,
                    "compare": "不低於最低值" if fat_dm >= 9.0 else "低於最低值"})
        claims.append("F-REF-02")
    if calcium_dm is not None:
        out.append({"item": "鈣（每 100 克乾物）", "value": calcium_dm, "fediaf_min": {"75 大卡": 0.53, "100 大卡": 0.40},
                    "compare": "高於兩個最低值" if calcium_dm >= 0.53 else ("介於兩個最低值之間" if calcium_dm >= 0.40 else "低於兩個最低值")})
        claims.append("F-REF-03")
    if ca_p_ratio is not None:
        out.append({"item": "鈣磷比", "value": ca_p_ratio, "fediaf_range": "1/1 到 2/1（成貓營養上限）",
                    "compare": "在範圍內" if 1 <= ca_p_ratio <= 2 else "在範圍外"})
        claims.append("F-REF-04")
    res = {"comparisons": out, "claims": claims,
           "note": "這是完整食品的最低建議量；不代表適不適合某一隻貓或某種疾病"}
    if purpose != "complete":
        res["note"] = "這款不是完整食品（副食或點心），最低建議量不適用；副食只能佔飲食的一小部分"
        res["claims"].append("C-ADQ-04")
    return res


# ---------------------------------------------------------------- 5. 查指引（RAG 的檢索）
def search_guidelines(query, k=5):
    from . import rag
    hits = rag.retrieve(query, k=int(k))
    return {"results": [{"id": h["id"], "text": h["zh"], "source": h["source"], "page": h["page"], "score": h["score"]} for h in hits],
            "found": bool(hits), "claims": [h["id"] for h in hits]}


FUNCS = {f.__name__: f for f in (analyze_label, daily_energy, feeding_plan, reference_check, search_guidelines)}

SCHEMAS = [
    {"type": "function", "function": {"name": "analyze_label", "description": "把標籤的保證分析值換算成乾物基礎、碳水（無氮抽出物）、代謝能（NRC 2006 四步驟）、每 1000 大卡含量、鈣磷比。",
     "parameters": {"type": "object", "properties": {k: {"type": "number"} for k in ["protein", "fat", "fiber", "moisture", "ash", "calcium", "phosphorus", "kcal_per_100g"]},
                    "required": ["protein", "fat", "moisture"]}}},
    {"type": "function", "function": {"name": "daily_energy", "description": "算貓每天需要的熱量範圍（FEDIAF、WSAVA）；需要減重時提供理想體重（AAHA）；提供體態評分（6–9）可估計理想體重範圍。",
     "parameters": {"type": "object", "properties": {"weight_kg": {"type": "number"}, "life_stage": {"type": "string", "enum": ["adult", "kitten"]},
                    "activity": {"type": "string", "enum": ["indoor", "active"], "description": "indoor＝結紮或住室內；active＝沒結紮、會外出"},
                    "age_months": {"type": "number"}, "ideal_weight_kg": {"type": "number"}, "bcs": {"type": "integer", "description": "9 分制體態評分"}},
                    "required": ["weight_kg"]}}},
    {"type": "function", "function": {"name": "feeding_plan", "description": "把每日熱量範圍換成每天幾克、每餐幾克；可以先留 10% 熱量給零食。",
     "parameters": {"type": "object", "properties": {"kcal_per_day_low": {"type": "number"}, "kcal_per_day_high": {"type": "number"},
                    "kcal_per_100g": {"type": "number"}, "reserve_treats": {"type": "boolean"}, "meals": {"type": "integer"}},
                    "required": ["kcal_per_day_low", "kcal_per_day_high", "kcal_per_100g"]}}},
    {"type": "function", "function": {"name": "reference_check", "description": "把乾物基礎的蛋白質、脂肪、鈣、鈣磷比，對照 FEDIAF 成貓完整食品的最低建議量。數值要先用 analyze_label 算出來。",
     "parameters": {"type": "object", "properties": {"protein_dm": {"type": "number"}, "fat_dm": {"type": "number"}, "calcium_dm": {"type": "number"},
                    "ca_p_ratio": {"type": "number"}, "purpose": {"type": "string", "enum": ["complete", "complementary"]}}}}},
    {"type": "function", "function": {"name": "search_guidelines", "description": "從貓糧知識庫（指引與論文的主張，每條附原文頁碼）檢索相關段落，用來解釋『為什麼』或回答觀念問題。",
     "parameters": {"type": "object", "properties": {"query": {"type": "string"}, "k": {"type": "integer"}}, "required": ["query"]}}},
]
