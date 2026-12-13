"""合成出處清單 data/claims.json：HW10 貓糧 Wiki 的主張 ＋ HW11 計算器的熱量公式 ＋ 本專案新增的公式與參考值。

每條：id、來源 key、頁碼、中文、英文原句（figure: true 表示原文是圖，人工對照）。
用法：python scripts/build_claims.py
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HW = ROOT.parent.parent / "HW"
WIKI = HW / "HW10" / "cat-food-wiki"
CALC = HW / "HW11" / "cat-feeding-calculator" / "index.html"


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sources = {k: v for k, v in json.loads((WIKI / "data" / "sources.json").read_text(encoding="utf-8")).items()
               if not k.startswith("_")}
    claims = {}
    for f in sorted((WIKI / "wiki" / "sources").glob("*.md")):
        for m in re.finditer(r"^- \[(C-[A-Z]+-\d{2})\] (.*?) ｜ 「(.*)」 p\.(\d+)\s*$", f.read_text(encoding="utf-8"), re.M):
            claims[m.group(1)] = {"src": f.stem, "page": int(m.group(4)), "zh": m.group(2).strip(), "quote": m.group(3), "from": "HW10 Wiki"}
    calc = json.loads(re.search(r'<script id="claims" type="application/json">(.*?)</script>', CALC.read_text(encoding="utf-8"), re.S).group(1))
    for cid, c in calc["claims"].items():
        if cid.startswith("C-CALC-"):
            claims[cid] = {**c, "from": "HW11 計算器"}
    for k, v in calc["sources"].items():
        sources.setdefault(k, {"short": v["short"], "title": v["title"], "year": v["year"], "url": v["url"]})
    own = json.loads((ROOT / "data" / "formula_claims.json").read_text(encoding="utf-8"))["claims"]
    for cid, c in own.items():
        claims[cid] = {**c, "from": "本專案"}
    out = {"sources": {k: {x: v[x] for x in ("short", "title", "year", "url") if x in v} for k, v in sources.items()},
           "claims": claims}
    (ROOT / "data" / "claims.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    by = {}
    for c in claims.values():
        by[c["from"]] = by.get(c["from"], 0) + 1
    print(f"data/claims.json：{len(claims)} 條（{by}），來源 {len(sources)} 份")


if __name__ == "__main__":
    main()
