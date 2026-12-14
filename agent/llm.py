"""呼叫 LLM，每一次呼叫都記錄下來，供評估與網頁重播。

後端（環境變數 LLM_BACKEND）：
  anthropic（預設）：Claude API，claude-opus-5-5。金鑰讀 ANTHROPIC_API_KEY；Windows 上優先讀
             使用者環境變數（登錄檔），因為換過金鑰後父行程的環境可能還是舊的。金鑰不印出、不寫進任何紀錄。
  groq：第一版用的雲端後端（qwen3.8-27b、gpt-oss-120b），保留作對照。
  ollama：本機 qwen3-vl:8b（試過，輸出不穩定，沒有採用；見 DEVLOG）。

顯示卡記憶體估算（RTX 5070 Ti 12 GB）：qwen3-vl:8b Q4 權重 6.2 GB；num_ctx 8192 的 KV cache
＝36 層 × 8 KV head × 128 維 × 2（K、V）× 2 bytes × 8192 ≈ 1.2 GB；加視覺編碼器約 7.5 GB，低於上限。
"""
import base64
import json
import os
import time
import urllib.error
import urllib.request

BACKEND = os.environ.get("LLM_BACKEND", "anthropic")
URL = "https://api.groq.com/openai/v1/chat/completions"
OLLAMA = os.environ.get("OLLAMA_URL", "http://localhost:11434")
NUM_CTX = 8192        # 原估 16384；實測其他程式也在用顯示卡，降到 8192（KV cache 約 1.2 GB）
CLAUDE_MODEL = "claude-opus-5-5"
EFFORT = "medium"
if BACKEND == "groq":
    VISION_MODEL, AGENT_MODEL, JUDGE_MODEL = "qwen/qwen3.8-27b", "openai/gpt-oss-120b", "openai/gpt-oss-20b"
elif BACKEND == "anthropic":
    VISION_MODEL = AGENT_MODEL = JUDGE_MODEL = CLAUDE_MODEL
else:
    VISION_MODEL = AGENT_MODEL = JUDGE_MODEL = "qwen3-vl:8b"   # 同一個模型，顯示卡只載入一次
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


def _ollama(messages, model, tools, temperature, max_tokens, think):
    """Ollama 原生 /api/chat：圖片放 images 欄位、可設 num_ctx；回傳轉成 OpenAI 格式的 message。"""
    msgs = []
    for m in messages:
        c = m.get("content")
        out = {"role": m["role"]}
        if isinstance(c, list):
            out["content"] = "".join(p.get("text", "") for p in c if p.get("type") == "text")
            out["images"] = [p["image_url"]["url"].split(",", 1)[1] for p in c if p.get("type") == "image_url"]
        else:
            out["content"] = c or ""
        if m.get("tool_calls"):
            out["tool_calls"] = [{"function": {"name": t["function"]["name"],
                                               "arguments": json.loads(t["function"]["arguments"] or "{}")}} for t in m["tool_calls"]]
        if m["role"] == "tool":
            out["tool_name"] = m.get("name", "")
        msgs.append(out)
    body = {"model": model, "messages": msgs, "stream": False, "think": think,
            "options": {"temperature": temperature, "num_ctx": NUM_CTX, "num_predict": max_tokens}}
    if tools:
        body["tools"] = tools
    req = urllib.request.Request(OLLAMA + "/api/chat", data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    resp = json.load(urllib.request.urlopen(req, timeout=600))
    m = resp["message"]
    calls = [{"id": f"call_{i}", "type": "function",
              "function": {"name": t["function"]["name"], "arguments": json.dumps(t["function"].get("arguments") or {}, ensure_ascii=False)}}
             for i, t in enumerate(m.get("tool_calls") or [])]
    msg = {"role": "assistant", "content": m.get("content") or ""}
    if calls:
        msg["tool_calls"] = calls
    usage = {"prompt_tokens": resp.get("prompt_eval_count"), "completion_tokens": resp.get("eval_count")}
    return msg, usage


_CLIENT = None


def _anthropic_client():
    global _CLIENT
    if _CLIENT is None:
        import anthropic
        if os.name == "nt":
            # 先讀登錄檔裡的使用者環境變數（set-anthropic-env.ps1 設的）：換過金鑰後，
            # 早就開著的父行程（終端機、編輯器）環境裡還是舊的那把。只放進這個行程，不印出。
            import winreg
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
                    os.environ["ANTHROPIC_API_KEY"] = winreg.QueryValueEx(k, "ANTHROPIC_API_KEY")[0]
            except OSError:
                pass
        _CLIENT = anthropic.Anthropic(max_retries=4, timeout=300)
    return _CLIENT


def _to_claude(messages):
    """這個專案的訊息格式（OpenAI 形狀）→ Claude Messages API。assistant 有 _raw 就原封不動送回（含思考區塊）。"""
    system, out = [], []
    for m in messages:
        r = m["role"]
        if r == "system":
            system.append(m["content"])
            continue
        if r == "tool":
            block = {"type": "tool_result", "tool_use_id": m["tool_call_id"], "content": m.get("content") or ""}
            if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list) and out[-1]["content"] \
                    and out[-1]["content"][0].get("type") == "tool_result":
                out[-1]["content"].append(block)      # 同一輪的工具結果放在同一則 user 訊息
            else:
                out.append({"role": "user", "content": [block]})
            continue
        if r == "assistant":
            out.append({"role": "assistant", "content": m.get("_raw") or [{"type": "text", "text": m.get("content") or ""}]})
            continue
        c = m.get("content")
        if isinstance(c, list):
            blocks = []
            for part in c:
                if part.get("type") == "image_url":
                    head, data = part["image_url"]["url"].split(",", 1)
                    blocks.append({"type": "image", "source": {"type": "base64", "media_type": head[5:].split(";")[0], "data": data}})
                else:
                    blocks.append({"type": "text", "text": part.get("text", "")})
            out.append({"role": "user", "content": blocks})
        else:
            out.append({"role": "user", "content": c or ""})
    return "\n\n".join(system), out


def _claude(messages, tools, max_tokens):
    system, msgs = _to_claude(messages)
    kw = dict(model=CLAUDE_MODEL, max_tokens=max(max_tokens, 8000), messages=msgs,
              output_config={"effort": EFFORT},
              betas=["server-side-fallback-2026-07-01"], fallbacks="default")   # 安全分類拒答時，伺服器端改用備援模型
    if system:
        kw["system"] = system
    if tools:
        kw["tools"] = [{"name": t["function"]["name"], "description": t["function"]["description"],
                        "input_schema": t["function"]["parameters"]} for t in tools]
    resp = _anthropic_client().beta.messages.create(**kw)
    if resp.stop_reason == "refusal":
        return {"role": "assistant", "content": "（模型拒絕回答這個問題）", "_raw": None}, {"refusal": True}
    text = "".join(b.text for b in resp.content if b.type == "text")
    calls = [{"id": b.id, "type": "function", "function": {"name": b.name, "arguments": json.dumps(b.input, ensure_ascii=False)}}
             for b in resp.content if b.type == "tool_use"]
    msg = {"role": "assistant", "content": text, "_raw": [b.to_dict() for b in resp.content]}
    if calls:
        msg["tool_calls"] = calls
    u = resp.usage
    return msg, {"input_tokens": u.input_tokens, "output_tokens": u.output_tokens, "model": resp.model, "stop_reason": resp.stop_reason}


def chat(messages, model=AGENT_MODEL, tools=None, temperature=0, max_tokens=1500, tag="", think=False):
    if BACKEND == "anthropic":
        t0 = time.time()
        msg, usage = _claude(messages, tools, max_tokens)
        CALLS.append({"tag": tag, "model": model, "backend": "anthropic", "seconds": round(time.time() - t0, 2),
                      "messages": _redact(messages), "response": {k: v for k, v in msg.items() if k != "_raw"}, "usage": usage})
        return msg
    if BACKEND != "groq":
        t0 = time.time()
        msg, usage = _ollama(messages, model, tools, temperature, max(max_tokens, 2048), think)
        CALLS.append({"tag": tag, "model": model, "backend": "ollama", "seconds": round(time.time() - t0, 2),
                      "messages": _redact(messages), "response": msg, "usage": usage})
        return msg
    messages = [{k: v for k, v in m.items() if k != "_raw"} for m in messages]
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
