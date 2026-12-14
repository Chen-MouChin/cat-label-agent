"""讀標籤：視覺 LLM 與 OCR 各讀一次，交叉比對，再做加總檢查。最後由飼主確認（在介面上）。"""
import io
import json
import re
import unicodedata

from . import llm

FIELDS = ["protein", "fat", "fiber", "moisture", "ash", "calcium", "phosphorus", "kcal_per_100g"]
NAMES = {"protein": "粗蛋白", "fat": "粗脂肪", "fiber": "粗纖維", "moisture": "水分", "ash": "灰分",
         "calcium": "鈣", "phosphorus": "磷", "kcal_per_100g": "熱量（大卡／100 克）"}

VLM_PROMPT_V1 = """這是一張貓食包裝的照片。請找出「保證分析值」（營養成分、Guaranteed Analysis、成分分析值）那一區，逐字讀出數字。
只輸出一個 JSON 物件，不要其他文字：
{"protein": 數字, "fat": 數字, "fiber": 數字, "moisture": 數字, "ash": 數字, "calcium": 數字, "phosphorus": 數字,
 "kcal_per_100g": 數字, "kcal_raw": "熱量那一段原文", "ga_text": "保證分析值那一區的原文，照抄"}
規則：
- 百分比只填數字（16.5% 填 16.5）。
- 熱量換成「每 100 克幾大卡」：寫 3800 kcal/kg 就填 380；寫每 100g 66kcal 就填 66；只寫每罐或看不出單位就填 null，原文放 kcal_raw。
- 照片上看不到或看不清楚的欄位一律填 null，不要猜，不要用常識補。"""

# 第二版（評估第 1 輪後）：多語言包裝以中文標示為準；每份幾克的標示照抄，由程式換算；模型不做任何換算
VLM_PROMPT = """這是一張在台灣販售的貓食包裝照片。請讀「保證分析值／營養成分」的數字，照標示原樣抄下，不要換算。
包裝上常有好幾種語言的成分表，數字可能不一樣：以「繁體中文」的那一段為準；中文沒有寫的欄位填 null，其他語言看到的不同數字寫在 other_panels。
只輸出一個 JSON 物件，不要其他文字：
{"panel": "你讀的是哪一段（例如：中文貼紙）",
 "basis": "percent 或 per_serving（每份幾克）",
 "serving_g": 每份重量克數（basis 是 percent 就填 null）,
 "protein": 數字, "fat": 數字, "fiber": 數字, "moisture": 數字, "ash": 數字, "calcium": 數字, "phosphorus": 數字,
 "kcal": {"value": 數字, "per": "100g、kg、serving 或 null"},
 "other_panels": "其他語言區和中文不同的數字，原文照抄；沒有就填空字串",
 "ga_text": "你讀的那一段原文，照抄"}
規則：
- basis 是 percent：填百分比的數字（16.5% 填 16.5）。basis 是 per_serving：填每份的克數（12g 填 12）。
- 看不到、看不清楚、或中文段沒寫的欄位一律填 null，不要猜，不要用常識或其他語言補。"""


def _resize(image_bytes: bytes, side=1600) -> bytes:
    from PIL import Image, ImageOps
    im = ImageOps.exif_transpose(Image.open(io.BytesIO(image_bytes))).convert("RGB")   # 轉正，並丟掉 EXIF（含 GPS）
    im.thumbnail((side, side))
    b = io.BytesIO()
    im.save(b, "JPEG", quality=88)
    return b.getvalue()


def _json(text: str) -> dict:
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return {}
    try:
        return json.loads(m.group(0))
    except json.JSONDecodeError:
        return {}


def _num(v):
    try:
        return None if v is None or v == "" else float(v)
    except (TypeError, ValueError):
        return None


def vlm_read(image_bytes: bytes, tag="vlm", version=2) -> dict:
    prompt = VLM_PROMPT if version == 2 else VLM_PROMPT_V1
    msg = llm.chat([{"role": "user", "content": [{"type": "text", "text": prompt}, llm.image_part(_resize(image_bytes, 2000))]}],
                   model=llm.VISION_MODEL, max_tokens=1500, tag=tag)
    d = _json(msg.get("content"))
    if version == 1:
        return {"values": {f: _num(d.get(f)) for f in FIELDS}, "kcal_raw": d.get("kcal_raw"), "ga_text": d.get("ga_text"),
                "raw": msg.get("content")}
    vals = {f: _num(d.get(f)) for f in FIELDS[:-1]}
    # 自我一致檢查：模型填的每個數字，都要出現在它自己抄下的原文（ga_text）裡，否則不採用
    text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(d.get("ga_text") or "")))
    def in_text(v):
        if v is None:
            return True
        reps = {f"{v:g}", f"{v:.1f}", f"{v:.2f}"}
        # 前面不能緊接數字或「數字.」（避免 18.0 裡的 8.0 算數），但可以接「......」這種引導點
        return any(re.search(r"(?<!\d)(?<!\d\.)" + re.escape(x) + r"(?![\d])", text) for x in reps)
    not_in_text = [f for f, v in vals.items() if not in_text(v)]
    for f in not_in_text:
        vals[f] = None
    note = [f"{'、'.join(NAMES[f] for f in not_in_text)}：模型填了數字，但它抄的原文裡沒有，未採用"] if not_in_text else []
    serving = _num(d.get("serving_g"))
    if d.get("basis") == "per_serving":
        if serving:   # 每份幾克 → 每 100 克的百分比（程式換算，不讓模型算）
            vals = {f: None if v is None else round(v / serving * 100, 2) for f, v in vals.items()}
            note.append(f"標示是每份 {serving:g} 克的含量，已換算成百分比")
        else:
            vals = {f: None for f in vals}
            note.append("標示是每份含量，但讀不到每份重量，無法換算")
    k = d.get("kcal") or {}
    kv, per = _num(k.get("value")), k.get("per")
    kcal = None
    if kv is not None:
        if per == "100g":
            kcal = kv
        elif per == "kg":
            kcal = round(kv / 10, 1)
        elif per == "serving" and serving:
            kcal = round(kv / serving * 100, 1)
    vals["kcal_per_100g"] = kcal
    return {"values": vals, "not_in_text": not_in_text, "panel": d.get("panel"), "basis": d.get("basis"), "serving_g": serving,
            "other_panels": d.get("other_panels") or "", "notes": note, "ga_text": d.get("ga_text"), "raw": msg.get("content")}


# ---------------------------------------------------------------- OCR
_OCR = None
KEYS = {
    "protein": r"蛋白|protein",
    "fat": r"脂肪(?!酸)|(?<![a-z])fat(?! acid)",
    "fiber": r"纖維|纤维|fib(?:er|re)",
    "moisture": r"水分|水份|moisture",
    "ash": r"灰分|灰份|(?<![a-z])ash",
    "calcium": r"鈣|钙|calcium",
    "phosphorus": r"(?<!磺)磷|phosph",
}


def ocr_lines(image_bytes: bytes) -> list:
    """RapidOCR 讀出文字框，依高度分列、每列由左到右接起來。"""
    global _OCR
    if _OCR is None:
        from rapidocr_onnxruntime import RapidOCR
        _OCR = RapidOCR()
    import numpy as np
    from PIL import Image
    img = np.array(Image.open(io.BytesIO(_resize(image_bytes, 2000))).convert("RGB"))
    res, _ = _OCR(img)
    boxes = []
    for pts, text, score in (res or []):
        ys = [p[1] for p in pts]
        boxes.append({"y": sum(ys) / 4, "h": max(ys) - min(ys), "x": min(p[0] for p in pts), "t": text})
    boxes.sort(key=lambda b: b["y"])
    rows = []
    for b in boxes:
        if rows and abs(rows[-1][0]["y"] - b["y"]) < 0.6 * max(b["h"], 8):
            rows[-1].append(b)
        else:
            rows.append([b])
    return [" ".join(x["t"] for x in sorted(r, key=lambda b: b["x"])) for r in rows]


def parse_ga(lines: list) -> dict:
    """從文字列找「關鍵字 … 數字%」。一列裡有好幾個欄位時，每個關鍵字取它後面最近的百分比。"""
    vals = {f: None for f in FIELDS}
    for line in lines:
        low = line.lower().replace("％", "%").replace("，", ".").replace(",", ".")
        for f, pat in KEYS.items():
            if vals[f] is not None:
                continue
            m = re.search(pat, low)
            if not m:
                continue
            n = re.search(r"(\d+(?:\.\d+)?)\s*%", low[m.end(): m.end() + 30])
            if n:
                vals[f] = float(n.group(1))
        if vals["kcal_per_100g"] is None:
            m = re.search(r"(\d[\d.]*)\s*kcal", low)
            if m:
                try:
                    v = float(m.group(1).rstrip("."))
                except ValueError:
                    v = None
                if v is not None:
                    if re.search(r"/\s*kg|每公斤|kcal/kg|kcal\s*/\s*kg", low):
                        vals["kcal_per_100g"] = round(v / 10, 1)
                    elif re.search(r"100\s*g|100克|每100", low):
                        vals["kcal_per_100g"] = v
    return vals


def ocr_read(image_bytes: bytes) -> dict:
    lines = ocr_lines(image_bytes)
    return {"values": parse_ga(lines), "lines": lines}


# ---------------------------------------------------------------- 合併與檢查
def combine(vlm: dict, ocr: dict) -> dict:
    """逐欄比對：一致 → 採用；只有一邊讀到 → 採用但標「只有一邊」；不一致 → 先放 LLM 的值，標「不一致，請確認」。"""
    rows = []
    for f in FIELDS:
        a, b = vlm["values"].get(f), ocr["values"].get(f)
        if a is not None and b is not None:
            status = "一致" if abs(a - b) < 0.051 else "不一致"
        elif a is None and b is None:
            status = "都沒讀到"
        else:
            status = "只有 LLM" if b is None else "只有 OCR（未採用）"
        if a is None and f in vlm.get("not_in_text", []):
            status = "LLM 原文裡沒有（未採用）" if b is None else "LLM 原文裡沒有；只有 OCR（未採用）"
        value = a     # OCR 分不出是哪個語言區：只用來比對，不單獨採用
        rows.append({"field": f, "name": NAMES[f], "vlm": a, "ocr": b, "value": value, "status": status})
    return {"rows": rows, "notes": vlm.get("notes", []), "other_panels": vlm.get("other_panels", ""),
            "checks": checks({r["field"]: r["value"] for r in rows})}


def checks(v: dict) -> list:
    out = []
    core = ["protein", "fat", "moisture"]
    missing = [NAMES[f] for f in core if v.get(f) is None]
    if missing:
        out.append({"level": "stop", "text": f"缺少 {'、'.join(missing)}，不能換算，請照包裝補上"})
    if v.get("fiber") is None or v.get("ash") is None:
        out.append({"level": "warn", "text": "沒有粗纖維或灰分：乾物可以換算，但碳水和代謝能估不出來"})
    parts = [v.get(f) for f in core + ["fiber", "ash"] if v.get(f) is not None]
    s = sum(parts)
    if s > 110:
        out.append({"level": "stop", "text": f"蛋白＋脂肪＋纖維＋水分＋灰分＝{s:.1f}%，超過 110%，一定有讀錯，請對照包裝"})
    elif s > 100.5:
        out.append({"level": "warn", "text": f"加總 {s:.1f}%：標示值是「最少／最多」，略超過 100% 可能是正常的；請對照包裝確認，碳水不估算"})
    bad = [NAMES[f] for f in FIELDS[:-1] if v.get(f) is not None and not 0 <= v[f] <= 100]
    if bad:
        out.append({"level": "stop", "text": f"{'、'.join(bad)} 不在 0–100% 之間"})
    k = v.get("kcal_per_100g")
    if k is not None and not 20 <= k <= 800:
        out.append({"level": "warn", "text": f"熱量 {k} 大卡／100 克不太合理，可能是單位讀錯（每公斤還是每 100 克？）"})
    kcal_check(v, out)
    if not any(c["level"] == "stop" for c in out):
        out.append({"level": "ok", "text": f"加總 {s:.1f}%，可以換算（請先逐欄核對）"})
    return out


def kcal_check(v: dict, out: list):
    """熱量交叉檢查：標籤有寫熱量時，用讀到的成分代入 NRC 四步驟公式（F-ME-01～05）估一次，兩者差太多就是有數字讀錯。
    門檻依實拍標籤定：標準答案 D 差 -4%、B（沒標纖維，當 0）差 +19%；B 被讀成蛋白 1 g 時差 -63%。"""
    from . import tools
    k = v.get("kcal_per_100g")
    need = ["protein", "fat", "moisture", "ash"]
    if k is None or any(v.get(f) is None for f in need) or not 20 <= k <= 800:
        return
    args = {f: v[f] for f in need}
    args["fiber"] = v.get("fiber") or 0
    try:
        est = tools.analyze_label(**args).get("me_nrc_kcal_per_100g")
    except Exception:     # 數字本身不合理（例如加總超過 100%），前面的檢查已經處理
        return
    if not est:
        return
    diff = est / k - 1
    note = "（纖維沒寫，當 0 算）" if v.get("fiber") is None else ""
    text = f"熱量交叉檢查：用讀到的成分估算每 100 克約 {est:.0f} 大卡{note}，標籤寫 {k:.0f} 大卡，差 {diff:+.0%}"
    if abs(diff) > 0.30:
        out.append({"level": "stop", "text": text + "，差太多，一定有數字讀錯，請逐欄對照包裝"})
    elif abs(diff) > 0.15:
        out.append({"level": "warn", "text": text + "，請對照包裝確認"})
