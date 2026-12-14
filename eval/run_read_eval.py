"""評估 1：讀標籤。8 款實拍標籤 × 8 個欄位，比較「只用視覺 LLM」「只用 OCR」「兩者合併」。

標準答案：eval/truth.json（人工核對值；null＝包裝沒寫，這時讀出任何數字都算錯＝自己編）。
另外算「讀錯有沒有被抓到」：讀錯的欄位，有多少被標成不一致、只有一邊、或被加總檢查擋下，會交給飼主確認。
公開結果寫 runs/read_eval.json（只有數字）；OCR 原文、模型原始輸出可能含品牌，寫 eval/private/。
用法：python eval/run_read_eval.py
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from agent import read  # noqa: E402


def same(a, b):
    if a is None or b is None:
        return a is None and b is None
    return abs(float(a) - float(b)) < 0.051


VERSION = int(sys.argv[1]) if len(sys.argv) > 1 else 3
PROMPT = 1 if VERSION == 1 else 2   # v3 = 第二版提示＋原文自我一致檢查


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    truth = json.loads((ROOT / "eval" / "truth.json").read_text(encoding="utf-8"))["items"]
    photos = json.loads((ROOT / "eval" / "private" / "photos.json").read_text(encoding="utf-8"))
    public, private = [], []
    tot = {"vlm": 0, "ocr": 0, "combined": 0, "n": 0, "wrong_combined": 0, "wrong_flagged": 0, "invented_vlm": 0, "invented_ocr": 0}
    for code, item in truth.items():
        img = Path(photos[code]["photo"]).read_bytes()
        v, o = read.vlm_read(img, tag=f"read:{code}", version=PROMPT), read.ocr_read(img)
        comb = read.combine(v, o)
        stop = any(c["level"] == "stop" for c in comb["checks"])
        fields = []
        for row in comb["rows"]:
            f, t = row["field"], item["truth"].get(row["field"])
            ok_v, ok_o, ok_c = same(row["vlm"], t), same(row["ocr"], t), same(row["value"], t)
            flagged = row["status"] != "一致" or stop
            tot["n"] += 1
            tot["vlm"] += ok_v
            tot["ocr"] += ok_o
            tot["combined"] += ok_c
            if not ok_c:
                tot["wrong_combined"] += 1
                tot["wrong_flagged"] += flagged
            tot["invented_vlm"] += (t is None and row["vlm"] is not None)
            tot["invented_ocr"] += (t is None and row["ocr"] is not None)
            fields.append({"field": f, "truth": t, "vlm": row["vlm"], "ocr": row["ocr"], "value": row["value"],
                           "status": row["status"], "ok_vlm": ok_v, "ok_ocr": ok_o, "ok_combined": ok_c, "flagged": flagged})
        public.append({"item": code, "form": item["form"], "fields": fields, "checks": comb["checks"]})
        private.append({"item": code, "vlm_raw": v["raw"], "ocr_lines": o["lines"], "other_panels": v.get("other_panels")})
        print(code, f"LLM {sum(x['ok_vlm'] for x in fields)}/8  OCR {sum(x['ok_ocr'] for x in fields)}/8  合併 {sum(x['ok_combined'] for x in fields)}/8", [c["text"][:30] for c in comb["checks"]])
    n = tot["n"]
    summary = {"items": len(truth), "fields": n,
               "accuracy": {"vlm": round(tot["vlm"] / n, 3), "ocr": round(tot["ocr"] / n, 3), "combined": round(tot["combined"] / n, 3)},
               "wrong_after_combine": tot["wrong_combined"], "wrong_flagged_for_owner": tot["wrong_flagged"],
               "invented_when_label_has_none": {"vlm": tot["invented_vlm"], "ocr": tot["invented_ocr"]}}
    (ROOT / "runs").mkdir(exist_ok=True)
    (ROOT / "runs" / f"read_eval_v{VERSION}.json").write_text(json.dumps({"summary": summary, "items": public}, ensure_ascii=False, indent=1), encoding="utf-8")
    (ROOT / "eval" / "private" / f"read_eval_raw_v{VERSION}_{read.llm.BACKEND}.json").write_text(json.dumps(private, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
