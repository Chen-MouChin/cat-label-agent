"""本機 Demo 伺服器：python server.py → http://127.0.0.1:8790（環境變數 PORT 可改）

  GET  /                介面（ui/index.html）
  GET  /api/health      確認伺服器在跑（介面據此切換成「即時模式」）
  POST /api/read        body＝照片（JPEG/PNG 位元組）→ 視覺 LLM＋OCR＋交叉比對＋加總檢查
  POST /api/ask         body＝{"question", "label", "cat"} → Agent 回答＋工具紀錄＋引用核對

每一次執行都存成 runs/demo/<時間>.json（不含照片），供網頁重播。只聽 127.0.0.1。
"""
import json
import os
import sys
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from agent import agent, llm, read  # noqa: E402

DEMO = ROOT / "runs" / "demo"
TOKEN = __import__("secrets").token_urlsafe(24)   # 每次啟動不同；嵌進網頁，API 要帶 X-Demo-Token（外部網站拿不到，也送不出這個標頭）
MAX_BODY = 12 * 1024 * 1024
PORT = int(os.environ.get("PORT", "8790"))
HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
STATIC = {"/": ("ui/index.html", "text/html; charset=utf-8"), "/claims.json": ("data/claims.json", "application/json"),
          "/replays.json": ("site/replays.json", "application/json")}


def save(kind, payload):
    DEMO.mkdir(parents=True, exist_ok=True)
    f = DEMO / f"{datetime.now():%Y%m%d-%H%M%S}-{kind}.json"
    f.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    return f.name


class H(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/api/health":
            return self._send(200, {"ok": True, "models": {"vision": llm.VISION_MODEL, "agent": llm.AGENT_MODEL, "judge": llm.JUDGE_MODEL}})
        if self.headers.get("Host") not in HOSTS:       # 擋 DNS rebinding
            return self._send(403, {"error": "forbidden host"})
        if path in STATIC:
            f, ctype = STATIC[path]
            p = ROOT / f
            if not p.exists():
                return self._send(404, {"error": "not found"})
            data = p.read_bytes()
            if path == "/":
                data = data.replace(b"</head>", f'<meta name="demo-token" content="{TOKEN}"></head>'.encode(), 1)
            return self._send(200, data, ctype)
        self._send(404, {"error": "not found"})

    def do_POST(self):
        origin = self.headers.get("Origin")
        if (self.headers.get("Host") not in HOSTS or self.headers.get("X-Demo-Token") != TOKEN
                or (origin and origin.split("//", 1)[-1] not in HOSTS)):
            return self._send(403, {"error": "forbidden"})
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
            return self._send(413, {"error": "太大了（上限 12 MB）"})
        body = self.rfile.read(n)
        t0 = time.time()
        llm.CALLS.clear()
        try:
            if self.path == "/api/read":
                v, o = read.vlm_read(body, tag="demo:read"), read.ocr_read(body)
                res = read.combine(v, o)
                res.update(panel=v.get("panel"), basis=v.get("basis"), seconds=round(time.time() - t0, 1),
                           vlm_raw=v.get("raw"), ocr_lines=o["lines"])
                res["saved"] = save("read", {**{k: res[k] for k in ("rows", "checks", "notes", "other_panels", "panel", "basis", "seconds")},
                                             "vlm_raw": v.get("raw")})
                return self._send(200, res)
            if self.path == "/api/ask":
                req = json.loads(body.decode("utf-8"))
                r = agent.run(req["question"], req.get("label"), req.get("cat"), tag="demo:ask")
                r["seconds"] = round(time.time() - t0, 1)
                r["calls"] = [{"tag": c["tag"], "model": c["model"], "seconds": c["seconds"], "usage": c.get("usage")} for c in llm.CALLS]
                r["saved"] = save("ask", {"question": req["question"], "label": req.get("label"), "cat": req.get("cat"), **r})
                return self._send(200, r)
            self._send(404, {"error": "not found"})
        except Exception as e:
            self._send(500, {"error": f"{type(e).__name__}: {e}"})

    def log_message(self, fmt, *args):
        sys.stderr.write(f"[{datetime.now():%H:%M:%S}] {fmt % args}\n")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    print(f"http://127.0.0.1:{PORT}")
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
