"""把評估的真實執行紀錄整理成網頁重播用的 site/replays.json，並把介面與出處複製到 site/。

來源：runs/read_eval_v3.json（讀標籤，Claude）、runs/agent_eval.json（Agent 12 題，Claude）、
runs/groq/read_eval_v3.json（對照）。不放照片、不放模型原始輸出（可能有品牌），標籤只用 A～H 代號。
用法：python scripts/build_replays.py
"""
import json
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "site"
ZH = {"protein": "粗蛋白", "fat": "粗脂肪", "fiber": "粗纖維", "moisture": "水分", "ash": "灰分",
      "calcium": "鈣", "phosphorus": "磷", "kcal_per_100g": "每 100 克熱量"}
FORM = {"dry": "乾糧", "wet": "罐頭／主食罐", "freeze_dried": "凍乾"}


def load(p):
    return json.loads((ROOT / p).read_text(encoding="utf-8"))


def panel_of(raw):
    """從模型輸出取 basis；panel 原文可能含品名，公開版只給通用說明。"""
    m = re.search(r"\{.*\}", raw or "", re.S)
    try:
        d = json.loads(m.group(0)) if m else {}
    except json.JSONDecodeError:
        d = {}
    basis = d.get("basis")
    return ("中文營養標示" if basis == "per_serving" else "繁體中文保證分析"), basis


CAT = {"4.0": "4 公斤、結紮、住室內"}
CASE_CAT = {4: "5.5 公斤、結紮", 5: "1.5 公斤、3 個月大"}


def context(c, truth):
    """重播時顯示這題給 Agent 的資料（和 eval/run_agent_eval.py 的 CASES 一致）。"""
    out = {}
    if c["label"]:
        code = c["label"].split("-")[0]
        vals = {k: v for k, v in truth[code]["truth"].items() if v is not None}
        if c["label"] == "D-no-kcal":
            vals.pop("kcal_per_100g", None)
        out["標籤"] = f"{code}（" + "、".join(f"{ZH[k]} {v}{'' if k == 'kcal_per_100g' else '%'}" for k, v in vals.items()) + "）"
    if c["id"] in CASE_CAT:
        out["貓"] = CASE_CAT[c["id"]]
    elif c["label"]:
        out["貓"] = CAT["4.0"]
    return out


def parse_judge(text):
    m = re.search(r"\{.*\}", text or "", re.S)
    try:
        sents = json.loads(m.group(0))["sentences"] if m else []
    except (json.JSONDecodeError, KeyError):
        sents = []
    return {"sentences": sents, "unsupported": [x for x in sents if not x.get("supported", True)]}


def from_calls(calls, cid):
    """runs/agent_eval_calls.json 裡第 cid 題的核對呼叫：第一次＝初稿（若被退回），最後一次＝最終答案的核對。"""
    v = [x for x in calls if x["tag"] == f"agent:{cid}:verify"]
    if not v:
        return None, None
    checks = [parse_judge(x["response"]["content"]) for x in v]
    draft = v[0]["messages"][1]["content"].split("\n\n出處：")[0].removeprefix("回答：\n")
    first = {"answer": draft, "check": checks[0]} if len(v) > 1 else None
    return checks[-1], first


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    read, agent, groq = load("runs/read_eval_v3.json"), load("runs/agent_eval.json"), load("runs/groq/read_eval_v3.json")
    truth = load("eval/truth.json")["items"]
    raw = {x["item"]: x for x in load("eval/private/read_eval_raw_v3_anthropic.json")}
    reads = []
    for it in read["items"]:
        panel, basis = panel_of(raw[it["item"]]["vlm_raw"])
        ok = sum(f["ok_vlm"] for f in it["fields"])
        reads.append({"title": f"標籤 {it['item']}（{FORM.get(truth[it['item']]['form'], '')}）：{ok}/8 欄正確",
                      "rows": [{k: f[k] for k in ("field", "vlm", "ocr", "value", "status")} for f in it["fields"]],
                      "checks": it["checks"], "notes": [], "panel": panel, "basis": basis})
    calls = load("runs/agent_eval_calls.json")
    for c in agent["cases"]:
        if "check" not in c:
            c["check"], c["first_draft"] = from_calls(calls, c["id"])
    asks = [{"title": f"Q{c['id']} {c['q']}", "question": c["q"],
             **{k: c[k] for k in ("answer", "trace", "cited", "not_from_tools", "removed")},
             "check": c.get("check"), "first_draft": c.get("first_draft"), "context": context(c, truth)} for c in agent["cases"]]
    s, g, a = read["summary"], groq["summary"], agent["summary"]
    kpi = [
        {"label": "讀標籤：視覺 LLM 正確", "value": f"{s['accuracy']['vlm']:.1%}", "note": f"64 格；Groq 對照 {g['accuracy']['vlm']:.1%}，OCR {s['accuracy']['ocr']:.1%}"},
        {"label": "讀錯的格子有被標出來", "value": f"{s['wrong_flagged_for_owner']}/{s['wrong_after_combine']}", "note": "交給飼主對照包裝確認"},
        {"label": "計算題數字和出處的算法一致", "value": f"{a['numbers_ok']}/{a['numbers_total']}",
         "note": f"直接問 LLM（不給工具）只有 {a['control_numbers_ok']}/{a['control_total']}：其餘自選公式、沒說來源"},
        {"label": "工具選對", "value": f"{a['tools_ok']}/{a['cases']}", "note": "LLM 選工具，Python 算數字"},
        {"label": "最後答案裡沒有出處的句子", "value": str(a["final_unsupported_sentences"]),
         "note": f"初稿退回改寫 {a['first_drafts_revised']} 題；程式刪掉 {a['sentences_removed_by_program']} 句"},
    ]
    SITE.mkdir(exist_ok=True)
    (SITE / "replays.json").write_text(json.dumps({"summary": {"kpi": kpi, "model": "claude-opus-5-5"}, "reads": reads, "asks": asks},
                                                  ensure_ascii=False, indent=1), encoding="utf-8")
    shutil.copy(ROOT / "ui" / "index.html", SITE / "index.html")
    shutil.copy(ROOT / "data" / "claims.json", SITE / "claims.json")
    (SITE / ".nojekyll").write_text("", encoding="utf-8")
    print(json.dumps(kpi, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
