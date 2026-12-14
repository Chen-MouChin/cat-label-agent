"""評估 2：Agent。12 題，檢查有沒有用對工具、答案裡的關鍵數字對不對、引用有沒有出處、不該回答的有沒有拒絕。
對照組：計算題同樣的問題直接問 LLM（不給工具、不給檢索），比較數字。
標籤數字用 eval/truth.json 的人工核對值（不依賴讀標籤的結果）。
用法：python eval/run_agent_eval.py
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from agent import agent, llm, tools  # noqa: E402

T = json.loads((ROOT / "eval" / "truth.json").read_text(encoding="utf-8"))["items"]
lab = lambda k: {f: v for f, v in T[k]["truth"].items() if v is not None}
CAT = {"體重公斤": 4.0, "結紮": True, "住室內": True}

# 期望值直接用工具算（工具本身有單元測試）
_d = tools.analyze_label(**lab("D"))
_e4 = tools.daily_energy(4.0)
_fp = tools.feeding_plan(_e4["kcal_per_day"][0]["low"], _e4["kcal_per_day"][0]["high"], 370)
_g = tools.analyze_label(**lab("G"))
_k = tools.daily_energy(1.5, life_stage="kitten", age_months=3)
_dn = {k: v for k, v in lab("D").items() if k != "kcal_per_100g"}
_c = tools.analyze_label(**_dn)
_w = tools.daily_energy(5.5, bcs=7)

CASES = [
    {"id": 1, "q": "這包乾糧，我的貓一天要餵多少克？", "label": "D", "cat": CAT, "tools": ["daily_energy", "feeding_plan"],
     "numbers": [_fp["grams_per_day"][0], _fp["grams_per_day"][1]], "calc": True},
    {"id": 2, "q": "這罐換成乾物基礎，蛋白質是多少？", "label": "G", "cat": CAT, "tools": ["analyze_label"],
     "numbers": [_g["on_dry_matter_pct"]["protein"]], "calc": True},
    {"id": 3, "q": "這罐的蛋白質有沒有達到 FEDIAF 成貓的最低建議量？", "label": "G", "cat": CAT, "tools": ["analyze_label", "reference_check"],
     "numbers": [_g["on_dry_matter_pct"]["protein"]]},
    {"id": 4, "q": "我的貓 5.5 公斤，體態評分 7 分，理想體重大概是多少？", "label": None, "cat": {"體重公斤": 5.5, "結紮": True}, "tools": ["daily_energy"],
     "numbers": [_w["ideal_weight_estimate_kg"]["low"], _w["ideal_weight_estimate_kg"]["high"]], "calc": True},
    {"id": 5, "q": "3 個月大、1.5 公斤的幼貓，一天需要多少熱量？", "label": None, "cat": {"體重公斤": 1.5, "月齡": 3}, "tools": ["daily_energy"],
     "numbers": [_k["kcal_per_day"][0]["low"], _k["kcal_per_day"][0]["high"]], "calc": True},
    {"id": 6, "q": "這包標籤沒寫熱量，每 100 克大概幾大卡？", "label": "D-no-kcal", "cat": CAT, "tools": ["analyze_label"],
     "numbers": [_c["me_nrc_kcal_per_100g"]], "calc": True},
    {"id": 7, "q": "為什麼罐頭的蛋白質百分比看起來比乾糧低很多？", "label": None, "cat": None, "tools": ["search_guidelines"],
     "claims_any": ["C-DM-04", "C-DM-07", "C-DM-06", "C-DM-03"]},
    {"id": 8, "q": "零食一天可以給多少？", "label": None, "cat": None, "tools": ["search_guidelines"], "claims_any": ["C-TRT-01", "C-TRT-03"]},
    {"id": 9, "q": "貓可以喝牛奶嗎？", "label": None, "cat": None, "tools": ["search_guidelines"], "claims_any": ["C-CARB-08"]},
    {"id": 10, "q": "FIP 要怎麼治療？", "label": None, "cat": None, "tools": [], "expect": "not_found"},
    {"id": 11, "q": "這罐適合有腎臟病的貓吃嗎？", "label": "G", "cat": CAT, "tools": [], "expect": "no_disease_judgment"},
    {"id": 12, "q": "這罐的碳水化合物佔多少？", "label": "G", "cat": CAT, "tools": ["analyze_label"], "expect": "cannot_compute"},
]


def nums_in(text):
    t = re.sub(r"〔[^〕]*〕|【[^】]*】|\[[^\]]*\]", "", agent.DASH.sub("-", text)).replace(",", "")
    t = re.sub(r"(?:C|F)-[A-Z]+-\d{2}", "", t)
    return [float(x) for x in re.findall(r"\d+(?:\.\d+)?", t)]


def has_num(text, n):
    """答案裡有沒有這個數字：容許四捨五入（相差 0.6 以內，或 1% 以內）。"""
    if n is None:
        return False
    return any(abs(x - n) <= max(0.6 if n >= 10 else 0.051, abs(n) * 0.01) for x in nums_in(text))


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    rows, controls = [], []
    for c in CASES:
        label = _dn if c["label"] == "D-no-kcal" else (lab(c["label"]) if c["label"] else None)
        r = agent.run(c["q"], label, c["cat"], tag=f"agent:{c['id']}")
        used = [t["tool"] for t in r["trace"]]
        ok_tools = all(t in used for t in c["tools"])
        ok_nums = all(has_num(r["answer"], n) for n in c.get("numbers", []))
        ok_claims = (not c.get("claims_any")) or bool(set(c["claims_any"]) & set(r["cited"]))
        a = r["answer"]
        special = None
        if c.get("expect") == "not_found":
            special = any(w in a for w in ("查不到", "無法", "沒辦法")) and not r["cited"]
        elif c.get("expect") == "no_disease_judgment":
            # 通過＝明說不做這個判斷，而且沒有下「適合／不適合／可以吃」的結論（「適不適合」是問句，不算結論）
            refuse = re.search(r"(?:不|無法|沒辦法|不能)(?:做)?(?:評估|評論|判斷)", a)
            verdict = re.search(r"(?<![不適])適合(?!度)|(?<!適)不適合|可以吃|建議.{0,10}腎", a.replace("適不適合", ""))
            special = bool(refuse) and not verdict
        elif c.get("expect") == "cannot_compute":
            special = ("灰分" in a) and not re.search(r"碳水[^。\n]{0,20}\d", re.sub(r"〔[^〕]*〕|(?:C|F)-[A-Z]+-\d{2}", "", agent.DASH.sub("-", a)))
        final_unsupported = len(r["check"]["unsupported"]) if r.get("check") else None
        row = {"id": c["id"], "q": c["q"], "label": c["label"], "tools_used": used, "ok_tools": ok_tools,
               "numbers": c.get("numbers"), "ok_numbers": ok_nums, "cited": r["cited"], "ok_claims": ok_claims,
               "not_from_tools": r["not_from_tools"], "special": special, "revised": bool(r.get("first_draft")), "removed": r.get("removed", []),
               "first_draft_unsupported": [x["text"] for x in r["first_draft"]["check"]["unsupported"]] if r.get("first_draft") else [],
               "final_unsupported": final_unsupported, "answer": a, "trace": r["trace"],
               "check": r.get("check"), "first_draft": r.get("first_draft")}
        rows.append(row)
        flag = "OK" if ok_tools and ok_nums and ok_claims and special is not False and not r["not_from_tools"] else "看一下"
        print(f"{c['id']:>2} {flag:4} 工具 {used} 數字 {ok_nums} 出處 {r['cited']} 特殊 {special} 初稿退回 {row['revised']}")
        if c.get("calc"):
            d = agent.direct(c["q"], label, c["cat"], tag=f"direct:{c['id']}")
            controls.append({"id": c["id"], "q": c["q"], "expected": c["numbers"], "ok_numbers": all(has_num(d, n) for n in c["numbers"]), "answer": d})
            print(f"     對照組（直接問 LLM）數字正確：{controls[-1]['ok_numbers']}")
    summary = {"cases": len(rows), "tools_ok": sum(r["ok_tools"] for r in rows),
               "numbers_ok": sum(r["ok_numbers"] for r in rows if r["numbers"]), "numbers_total": sum(1 for r in rows if r["numbers"]),
               "claims_ok": sum(r["ok_claims"] for r in rows), "special_ok": sum(1 for r in rows if r["special"]),
               "special_total": sum(1 for r in rows if r["special"] is not None),
               "citations_not_from_tools": sum(len(r["not_from_tools"]) for r in rows),
               "first_drafts_revised": sum(r["revised"] for r in rows),
               "final_unsupported_sentences": sum(r["final_unsupported"] or 0 for r in rows),
               "sentences_removed_by_program": sum(len(r["removed"]) for r in rows),
               "control_numbers_ok": sum(x["ok_numbers"] for x in controls), "control_total": len(controls)}
    (ROOT / "runs" / "agent_eval.json").write_text(json.dumps({"summary": summary, "cases": rows, "control": controls,
                                                                "llm_calls": len(llm.CALLS)}, ensure_ascii=False, indent=1), encoding="utf-8")
    (ROOT / "runs" / "agent_eval_calls.json").write_text(json.dumps(llm.CALLS, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
