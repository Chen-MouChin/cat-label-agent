"""檢查 data/claims.json：每條英文原句真的在原文那一頁、中文的數字都在原句裡。

原文逐頁文字有著作權，不在這個 repo；預設讀 HW10 貓糧 Wiki 的 raw/。規則與 HW10、HW11 相同。
用法：python scripts/check_claims.py [raw 資料夾]
"""
import json
import re
import sys
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT.parent.parent / "HW" / "HW10" / "cat-food-wiki" / "raw"


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", s).replace("­", "")
    s = re.sub(r"[‘’´`]", "'", s)
    s = re.sub(r"[“”]", '"', s)
    s = re.sub(r"[–—]", "-", s)
    s = re.sub(r"(\w)-\s+(\w)", r"\1\2", s)
    return re.sub(r"\s+", " ", s).strip().lower()


def numbers(s: str) -> set:
    return {float(n) for n in re.findall(r"\d+(?:\.\d+)?", s)}


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    data = json.loads((ROOT / "data" / "claims.json").read_text(encoding="utf-8"))
    cache, fails, manual = {}, 0, 0
    for cid, c in data["claims"].items():
        if c.get("figure"):
            manual += 1
            continue
        if c["src"] not in cache:
            f = RAW / f"{c['src']}.txt"
            t = f.read_text(encoding="utf-8") if f.exists() else ""
            cache[c["src"]] = {int(m.group(1)): norm(m.group(2)) for m in re.finditer(r"=== p\.(\d+) ===\n(.*?)(?==== p\.|\Z)", t, re.S)}
        page = cache[c["src"]].get(c["page"], "")
        pos, ok = 0, True
        for part in (norm(x) for x in c["quote"].split("…")):
            k = page.find(part, pos)
            if k < 0:
                ok = False
                break
            pos = k + len(part)
        if not ok:
            print(f"FAIL  {cid}：原句不在 {c['src']} p.{c['page']}")
            fails += 1
            continue
        extra = numbers(c["zh"]) - numbers(c["quote"])
        if extra:
            print(f"FAIL  {cid}：中文的數字 {sorted(extra)} 不在原句裡")
            fails += 1
    print(f"{len(data['claims'])} 條，FAIL {fails}，人工對照 {manual}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
