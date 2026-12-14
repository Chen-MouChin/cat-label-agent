"""Tool Use Agent：LLM 選工具、填參數，Python 算數字；需要解釋時先檢索知識庫再回答，回答附出處編號。

回答後由程式檢查：引用的編號是不是都出自這次工具或檢索的結果（不能憑空引用）。
"""
import json
import re

from . import llm, tools

SYSTEM = """你是「貓糧標籤助理」，幫飼主看懂已經確認過的標籤數字。規則：
1. 所有數字都要來自工具結果。不可以自己心算、估計或改寫數字；需要的數字沒有工具算，就說沒辦法算。
2. 換算標籤用 analyze_label；每天要吃多少熱量用 daily_energy；要換成克數用 feeding_plan（熱量範圍與每 100 克熱量都用前面工具的結果；飼主有提到零食才設 reserve_treats）；對照參考值用 reference_check（用 analyze_label 算出的乾物數字）。
3. 飼主問「為什麼」或觀念問題時，先用 search_guidelines 檢索。查詢用繁體中文，同時寫飼主的說法和指引用語（例：「牛奶 乳糖」「胖不胖 體態評分 脂肪」「零食 點心 總熱量」）；第一次沒有相關結果，就換一組詞再查一次。只能根據檢索到、而且真的回答到問題的內容說明；結果不相關，就回答「知識庫裡查不到」，不要自己補。
4. 回答用繁體中文，簡短條列。每一個數字或說法後面用〔編號〕標出處，編號只能用工具結果裡 claims 或 results 的 id；一句話只能寫那條出處真的有寫的內容，不加原因、後果或建議。查不到的時候不附任何編號。
5. 不下診斷，不評論某款食品適不適合某種疾病，不提品牌。不寫「足夠」「即可滿足」「應該吃」這類結論或指示：參考值只說高於或低於；份量寫成範圍，並說明要看體態調整。"""

CITE = re.compile(r"(?:C|F)-[A-Z]+-\d{2}")
DASH = re.compile(r"[\u2010-\u2015\u2212\ufe63\uff0d]")


def cited_ids(text: str) -> list:
    return sorted(set(CITE.findall(DASH.sub("-", text or ""))))


JUDGE = """你是引用核對員。下面是一段回答，以及回答引用的出處原文。逐句檢查。
先分類每一句：
- kind="claim"：對貓、食物、營養、數字、做法下判斷或給建議的句子（包括「建議…」「要…」「會造成…」）。這種句子的每個說法都要能在它引用的出處裡找到：
  - 數字必須和出處或工具結果一致。
  - 出處沒寫的原因、後果、建議、程度形容（例如「容易腹瀉」「足夠」「可以選…」）都算不支持。
  - 沒有附編號的 claim 一律不支持。
- kind="meta"：只描述助理自己做了什麼、查不到什麼、還缺哪些資料、可以幫忙算什麼，沒有對貓或食物下任何判斷。meta 句不需要出處，supported 填 true。
只輸出 JSON：{"sentences":[{"text":"句子","kind":"claim或meta","cited":["編號"],"supported":true/false,"why":"不支持的原因"}]}"""


def strip_unsupported(answer: str, bad: list):
    """把核對員判定不支持的句子從回答裡刪掉。以句為單位（。！？分句）；比對用去掉空白、標記與引用後的前 12 個字。"""
    key = lambda t: re.sub(r"[\s*\-•〔〕\[\]【】（）()]|(?:C|F)-[A-Z]+-\d{2}", "", DASH.sub("-", t))[:12]
    targets = [key(x.get("text", "")) for x in bad if x.get("text")]
    hit = lambda t: (k := key(t)) and any(x and (x in k or k in x) for x in targets)
    kept, removed = [], []
    for line in answer.splitlines():
        parts = re.split(r"(?<=[。！？])", line)
        keep = [p for p in parts if not hit(p)]
        removed += [p.strip() for p in parts if hit(p)]
        rest = "".join(keep)
        if len(keep) < len(parts) and not key(rest):
            continue          # 整行都被刪掉（只剩項目符號）
        kept.append(rest)
    text = "\n".join(kept).strip()
    if removed:
        text += f"\n\n（引用核對：已刪除 {len(removed)} 句沒有出處支持的說法）"
    return text, removed


def verify(answer: str, evidence: dict, tag="verify") -> dict:
    """LLM 當核對員：逐句檢查回答是否被引用的出處支持。evidence：編號 → 出處中文與原句／工具結果。"""
    ids = cited_ids(answer)
    ev = {i: evidence.get(i, "（這次的工具與檢索結果裡沒有這個編號）") for i in ids}
    msg = llm.chat([{"role": "system", "content": JUDGE},
                    {"role": "user", "content": f"回答：\n{answer}\n\n出處：\n{json.dumps(ev, ensure_ascii=False, indent=1)}"}],
                   model=llm.JUDGE_MODEL, max_tokens=2000, tag=tag)
    m = re.search(r"\{.*\}", msg.get("content") or "", re.S)
    try:
        sents = json.loads(m.group(0))["sentences"] if m else []
    except (json.JSONDecodeError, KeyError):
        sents = []
    bad = [x for x in sents if not x.get("supported", True)]
    return {"sentences": sents, "unsupported": bad}


def run(question: str, label: dict = None, cat: dict = None, max_steps: int = 8, tag="agent") -> dict:
    ctx = {"已確認的標籤數字（每 100 克，百分比）": label or {}, "貓的資料": cat or {}}
    messages = [{"role": "system", "content": SYSTEM},
                {"role": "user", "content": f"{question}\n\n資料：{json.dumps(ctx, ensure_ascii=False)}"}]
    trace, allowed, evidence = [], set(), {}
    claim_text = {k: f"{v['zh']}（原句：{v['quote']}）" for k, v in tools.CLAIMS["claims"].items()}
    revised, first_draft = False, None
    for step in range(max_steps):
        msg = llm.chat(messages, tools=tools.SCHEMAS, tag=f"{tag}:step{step + 1}")
        calls = msg.get("tool_calls") or []
        messages.append({"role": "assistant", "content": msg.get("content") or "", "_raw": msg.get("_raw"),
                         **({"tool_calls": calls} if calls else {})})
        if not calls:
            answer = msg.get("content") or ""
            nothing = not cited_ids(answer) and len(answer) < 120 and any(w in answer for w in ("查不到", "無法", "沒辦法"))
            check = {"sentences": [], "unsupported": [], "skipped": "回答查不到，沒有引用，不用核對"} if nothing else verify(answer, evidence, tag=f"{tag}:verify")
            if check["unsupported"] and not revised:
                first_draft = {"answer": answer, "check": check}
                revised = True
                fb = "\n".join(f"- {x['text']}（{x.get('why', '')}）" for x in check["unsupported"])
                messages.append({"role": "user", "content": "（系統訊息，不是飼主）引用核對發現這些句子沒有被出處支持。請重寫完整的回答：刪掉這些句子，或改成出處真的有寫的內容，不要新增說法。"
                                 f"重寫的回答會直接給飼主看，不要提到核對、改寫或這則訊息。\n{fb}"})
                continue
            removed = []
            if check.get("unsupported") and revised:
                # 改寫過一次還有不支持的句子：程式直接刪掉那幾句（最後給飼主的每一句都要有出處）
                answer, removed = strip_unsupported(answer, check["unsupported"])
            cited = cited_ids(answer)
            return {"answer": answer, "removed": removed, "trace": trace, "cited": cited, "not_from_tools": [c for c in cited if c not in allowed],
                    "check": check, "first_draft": first_draft, "steps": step + 1}
        for c in calls:
            name = c["function"]["name"]
            try:
                args = json.loads(c["function"].get("arguments") or "{}")
                result = tools.FUNCS[name](**args) if name in tools.FUNCS else {"error": f"沒有這個工具：{name}"}
            except Exception as e:     # 參數錯誤也回給模型，讓它修正
                args, result = c["function"].get("arguments"), {"error": f"{type(e).__name__}: {e}"}
            got = result.get("claims", []) if isinstance(result, dict) else []
            allowed.update(got)
            for i in got:
                evidence.setdefault(i, claim_text.get(i, ""))
            if name != "search_guidelines" and isinstance(result, dict):
                for i in got:     # 計算工具的編號：核對時連同計算結果一起給；同一工具呼叫多次，每次的結果都保留
                    evidence[i] += f"；工具 {name} 的結果：{json.dumps({k: v for k, v in result.items() if k != 'claims'}, ensure_ascii=False)[:600]}"
            trace.append({"tool": name, "args": args, "result": result})
            messages.append({"role": "tool", "tool_call_id": c["id"], "name": name, "content": json.dumps(result, ensure_ascii=False)})
    return {"answer": "（超過步數上限，沒有完成）", "trace": trace, "cited": [], "not_from_tools": [], "check": None,
            "first_draft": first_draft, "steps": max_steps}


DIRECT = "你是貓營養助理。請直接回答，需要的計算請自己算出數字。用繁體中文、簡短條列。"


def direct(question: str, label: dict = None, cat: dict = None, tag="direct") -> str:
    """對照組：同樣的問題直接問 LLM（沒有工具、沒有檢索）。"""
    ctx = {"標籤數字（每 100 克，百分比）": label or {}, "貓的資料": cat or {}}
    msg = llm.chat([{"role": "system", "content": DIRECT},
                    {"role": "user", "content": f"{question}\n\n資料：{json.dumps(ctx, ensure_ascii=False)}"}], tag=tag)
    return msg.get("content") or ""
