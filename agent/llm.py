"""呼叫 Groq（OpenAI 相容 API），每一次呼叫都記錄下來，供評估與網頁重播。

金鑰讀取順序：環境變數 GROQ_API_KEY → 環境變數 GROQ_KEY_FILE 指的檔案。金鑰不寫進任何紀錄。
"""
import base64
import json
import os
import time
import urllib.error
import urllib.request

URL = "https://api.groq.com/openai/v1/chat/completions"
VISION_MODEL = "qwen/qwen3.8-27b"
AGENT_MODEL = "openai/gpt-oss-120b"
JUDGE_MODEL = "openai/gpt-oss-20b"     # 引用核對用小模型（有自己的每日額度）
CALLS = []          # 這個行程裡的所有呼叫（給 trace 用）


def _key() -> str:
    k = os.environ.get("GROQ_API_KEY", "").strip()
    if not k and os.environ.get("GROQ_KEY_FILE"):
        k = open(os.environ["GROQ_KEY_FILE"], encoding="utf-8").read().strip().split()[0]
    if not k:
        raise RuntimeError("沒有 Groq 金鑰：設定 GROQ_API_KEY 或 GROQ_KEY_FILE")
    return k


def _redact(messages):
    """紀錄裡不放圖片位元組，只留大小。"""
    out = []
    for m in messages:
        c = m.get("content")
        if isinstance(c, list):
            c = [({"type": "image_url", "image_url": f"<image {len(p['image_url']['url'])} chars>"} if p.get("type") == "image_url" else p) for p in c]
        out.append({**m, "content": c})
    return out


def chat(messages, model=AGENT_MODEL, tools=None, temperature=0, max_tokens=1500, tag=""):
    body = {"model": model, "messages": messages, "temperature": temperature, "max_tokens": max_tokens}
    if tools:
        body["tools"] = tools
        body["tool_choice"] = "auto"
    req = urllib.request.Request(URL, data=json.dumps(body).encode("utf-8"),
                                 headers={"Authorization": "Bearer " + _key(), "Content-Type": "application/json",
                                          "User-Agent": "cat-label-agent"})
    t0 = time.time()
    for attempt in range(4):
        try:
            resp = json.load(urllib.request.urlopen(req, timeout=120))
            break
        except urllib.error.HTTPError as e:
            body_txt = e.read().decode("utf-8", "ignore")
            if e.code == 429 and "per day" in body_txt:
                raise RuntimeError(f"Groq 每日額度用完（{model}），請明天再跑：{body_txt[:160]}") from None
            if e.code == 429 and attempt < 3:
                wait = float(e.headers.get("retry-after") or 5 * (attempt + 1))
                time.sleep(min(wait, 60))
                continue
            raise RuntimeError(f"Groq HTTP {e.code}: {body_txt[:300]}") from None
    msg = resp["choices"][0]["message"]
    CALLS.append({"tag": tag, "model": model, "seconds": round(time.time() - t0, 2),
                  "messages": _redact(messages), "response": msg, "usage": resp.get("usage")})
    return msg


def image_part(image_bytes: bytes, mime="image/jpeg"):
    return {"type": "image_url", "image_url": {"url": f"data:{mime};base64," + base64.b64encode(image_bytes).decode()}}
