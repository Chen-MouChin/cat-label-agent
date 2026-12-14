"""產生 Demo 影片（3 分鐘內）：Windows 中文語音旁白＋Playwright 錄下即時模式的真實操作＋ffmpeg 剪掉等待模型的時間。

流程：
1. 每段旁白用 Windows 內建語音（Microsoft Hanhan，zh-TW）轉成 wav，量出長度。
2. 啟動本機 server.py（真的呼叫 Claude），用 Edge 錄影；字幕直接疊在網頁上。標籤照片模糊處理（有品牌）。
3. 記下每段的起訖時間；等待模型回應的時間不保留（旁白會說明）。
4. ffmpeg：裁出保留的片段接起來，配上對應的旁白，輸出 video/out/demo.mp4。
用法：python video/make_video.py
"""
import json
import subprocess
import sys
import time
import urllib.request
import wave
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "video" / "out"
FFMPEG = Path(__file__).resolve().parents[4] / "BiliYT-Downloader" / "bin" / "ffmpeg.exe"
PHOTOS = json.loads((ROOT / "eval" / "private" / "photos.json").read_text(encoding="utf-8"))
LIVE, PAGES = "http://127.0.0.1:8790/", "https://chen-mouchin.github.io/cat-label-agent/"
W, H = 1280, 720

N = {
    "title": "這是生成式 AI 期末專案：貓糧標籤助理。拍下貓食包裝上的保證分析，讓 Agent 讀數字、算份量，而且每一句話都附上出處。",
    "upload": "這是本機的即時模式，後端是 Claude Opus 5.5。先上傳一張乾糧的標籤照片。照片上有品牌，所以影片裡做了模糊處理。",
    "read": "按下讀標籤，視覺 LLM 和 OCR 會各讀一次。等待模型的時間，影片都剪掉了。",
    "table": "讀完了。表格左邊是視覺 LLM，中間是 OCR，兩邊一致就標成一致。只有 OCR 讀到的值不採用；不一致的欄位，會請飼主對照包裝修改。下面是加總檢查。",
    "ask": "接著問：這包乾糧，我的貓一天要餵多少克？貓的資料是四公斤、結紮、住在室內。",
    "answer": "Agent 先呼叫工具算每天的熱量，再換成克數。所有數字都是 Python 算的，模型只負責選工具、填參數，再寫說明。",
    "cite": "每個說法後面都有出處編號。點下去，可以看到指引的英文原句和頁碼；這些原句都回到原文逐頁比對過。",
    "verify": "回答寫完以後，還有另一次呼叫逐句核對引用。沒有出處支持的句子會被退回改寫；改寫後還是不行，程式直接刪掉。",
    "hard": "再看一個比較難的：凍乾零食，標示的是每二十二克的含量，而且印刷模糊。",
    # 同一張模糊的標籤，每次讀的結果不一定一樣：錄影時看實際結果選一段旁白
    "stop_missing": "這次模型沒有亂猜，把看不清楚的蛋白質和脂肪留空；程式發現缺少必要的數字，就停下來，請飼主照包裝補上。",
    "stop_kcal": "這次模型把模糊的數字讀錯了，加總看起來正常；但熱量交叉檢查發現，用讀到的成分算出來的熱量和標籤差太多，程式就停下來，請飼主逐欄對照包裝。",
    "stop_ok": "這次數字讀對了：程式把每份克數換算成百分比，加總和熱量交叉檢查都通過；OCR 沒讀到的欄位仍然標黃，請飼主對照包裝確認。",
    "kpi": "公開網頁重播評估時的真實紀錄。八款實拍標籤，視覺 LLM 讀對百分之九十三點八，讀錯的四格全部被標出來。十二題問答，計算題六題全對；同樣的題目直接問 LLM，只有一題和出處的算法一致。",
    "fip": "問到疾病治療，Agent 查不到就說查不到。初稿多加了一句沒有出處的建議，被引用核對退回，最後的回答裡就沒有這句。",
    "end": "程式碼、評估結果和開發紀錄都放在 GitHub。謝謝觀看。",
}

CSS = """
#__cap{position:fixed;left:50%;bottom:18px;transform:translateX(-50%);max-width:1120px;width:calc(100% - 80px);
 background:rgba(20,32,26,.86);color:#fff;font:600 24px/1.5 "Microsoft JhengHei",sans-serif;padding:10px 18px;border-radius:12px;z-index:99;text-align:center}
#__card{position:fixed;inset:0;background:#f9f6f0;z-index:98;display:flex;flex-direction:column;align-items:center;justify-content:center;
 font-family:"Microsoft JhengHei",sans-serif;color:#2a4c39;text-align:center}
#__card h1{font-size:54px;margin:0 0 12px}#__card p{font-size:26px;color:#636368;margin:6px}
#preview{filter:blur(18px)}
#claimBox{inset:16px 16px auto auto!important}
"""


def tts(key, text):
    wav = OUT / f"n_{key}.wav"
    ps = ("Add-Type -AssemblyName System.Speech; $s=New-Object System.Speech.Synthesis.SpeechSynthesizer; "
          "$s.SelectVoice('Microsoft Hanhan Desktop'); $s.Rate=1; "
          f"$s.SetOutputToWaveFile('{wav}'); $s.Speak([IO.File]::ReadAllText('{OUT / f'n_{key}.txt'}')); $s.Dispose()")
    (OUT / f"n_{key}.txt").write_text(text, encoding="utf-8-sig")
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True)
    with wave.open(str(wav)) as w:
        return w.getnframes() / w.getframerate()


class Rec:
    def __init__(self, page, dur):
        self.page, self.dur, self.t0, self.segs = page, dur, time.monotonic(), []

    def now(self):
        return time.monotonic() - self.t0

    def cap(self, text):
        self.page.evaluate("""t => { let c = document.getElementById('__cap');
            if (!c) { c = document.createElement('div'); c.id = '__cap'; document.body.appendChild(c); }
            c.textContent = t; c.hidden = !t; }""", text)

    def say(self, key, action=None, extra=0.6):
        """一段旁白：顯示字幕、做動作、停到旁白講完。這段保留在影片裡。"""
        start = self.now()
        self.cap(N[key])
        if action:
            action()
        rest = self.dur[key] + extra - (self.now() - start)
        if rest > 0:
            self.page.wait_for_timeout(rest * 1000)
        self.segs.append({"key": key, "start": start, "end": self.now()})

    def card(self, title, lines):
        self.page.evaluate("""([t, ls]) => { let c = document.getElementById('__card');
            if (!c) { c = document.createElement('div'); c.id = '__card'; document.body.appendChild(c); }
            c.innerHTML = '<h1>' + t + '</h1>' + ls.map(l => '<p>' + l + '</p>').join(''); c.hidden = false; }""", [title, lines])

    def uncard(self):
        self.page.evaluate("() => { const c = document.getElementById('__card'); if (c) c.hidden = true; }")


def wait_server():
    for _ in range(120):
        try:
            if json.load(urllib.request.urlopen(LIVE + "api/health", timeout=2)).get("ok"):
                return
        except OSError:
            time.sleep(1)
    raise RuntimeError("server 沒有起來")


def record(dur):
    srv = subprocess.Popen([sys.executable, str(ROOT / "server.py")], cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        wait_server()
        with sync_playwright() as p:
            b = p.chromium.launch(channel="msedge")
            ctx = b.new_context(viewport={"width": W, "height": H}, record_video_dir=str(OUT / "raw"), record_video_size={"width": W, "height": H})
            pg = ctx.new_page()
            r = Rec(pg, dur)
            pg.goto(LIVE)
            pg.add_style_tag(content=CSS)
            pg.wait_for_selector("#mode:has-text('即時模式')")
            # 1 標題
            r.card("貓糧標籤助理", ["拍標籤 → 視覺 LLM＋OCR 讀數字 → Tool Use Agent 換算 → 回答附出處、逐句核對", "生成式 AI 期末專案 Demo"])
            r.say("title")
            r.uncard()
            # 2 讀乾糧標籤
            r.say("upload", lambda: pg.set_input_files("#photo", PHOTOS["D"]["photo"]))
            r.say("read", lambda: pg.click("#readBtn"), extra=0.2)
            pg.wait_for_selector("#readTable:not([hidden])", timeout=300000)
            r.say("table", lambda: pg.locator("#readTable").scroll_into_view_if_needed())
            # 3 問 Agent
            def ask():
                pg.fill("#w", "4")
                pg.fill("#q", "這包乾糧，我的貓一天要餵多少克？")
                pg.locator("#q").scroll_into_view_if_needed()
            r.say("ask", ask)
            pg.click("#askBtn")
            pg.wait_for_selector("#answer .answer", timeout=600000)
            r.say("answer", lambda: pg.locator("#answer").scroll_into_view_if_needed())
            r.say("cite", lambda: pg.locator("#answer .cite").first.click())
            def details():
                pg.mouse.click(5, 5)
                for d in pg.locator("#answer details").all():
                    d.evaluate("e => e.open = true")
                pg.locator("#answer details").last.scroll_into_view_if_needed()
            r.say("verify", details)
            # 4 難的標籤
            def hard():
                pg.evaluate("window.scrollTo(0, 0)")
                pg.set_input_files("#photo", PHOTOS["B"]["photo"])
                pg.click("#readBtn")
            r.say("hard", hard)
            pg.wait_for_function("document.querySelector('#readInfo').textContent.startsWith('讀的是') || document.querySelector('#readInfo').textContent.startsWith('失敗')", timeout=300000)
            txt = pg.locator("#checks").inner_text()
            key = "stop_missing" if "缺少" in txt else "stop_kcal" if "熱量交叉檢查" in txt and "差太多" in txt else "stop_ok"
            print("標籤 B 這次的結果：", key, txt.replace("\n", " / "))
            r.say(key, lambda: pg.locator("#checks").scroll_into_view_if_needed())
            # 5 公開重播網頁
            pg.goto(PAGES)
            pg.add_style_tag(content=CSS)
            pg.wait_for_selector("#kpi div")
            r.say("kpi")
            def fip():
                pg.click("text=Q10 ")
                pg.locator("#answer").scroll_into_view_if_needed()
            r.say("fip", fip)
            r.card("貓糧標籤助理", ["github.com/Chen-MouChin/cat-label-agent", "重播網頁：chen-mouchin.github.io/cat-label-agent"])
            r.say("end", extra=1.5)
            video = pg.video.path()
            ctx.close()
            b.close()
        return Path(video), r.segs
    finally:
        srv.terminate()


def build(video, segs):
    parts, inputs = [], ["-i", str(video)]
    for i, s in enumerate(segs):
        inputs += ["-i", str(OUT / f"n_{s['key']}.wav")]
        d = s["end"] - s["start"]
        parts.append(f"[0:v]trim=start={s['start']:.3f}:end={s['end']:.3f},setpts=PTS-STARTPTS,fps=30[v{i}];"
                     f"[{i + 1}:a]aresample=44100,apad,atrim=0:{d:.3f},asetpts=PTS-STARTPTS[a{i}];")
    n = len(segs)
    fc = "".join(parts) + "".join(f"[v{i}][a{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=1[v][a]"
    out = OUT / "demo.mp4"
    subprocess.run([str(FFMPEG), "-y", "-hide_banner", "-loglevel", "error", *inputs, "-filter_complex", fc, "-map", "[v]", "-map", "[a]",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "20", "-c:a", "aac", "-b:a", "160k", str(out)], check=True)
    return out


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    OUT.mkdir(parents=True, exist_ok=True)
    dur = {k: tts(k, t) for k, t in N.items()}
    print("旁白總長（最長的 B 版本）", round(sum(v for k, v in dur.items() if not k.startswith("stop_")) + max(v for k, v in dur.items() if k.startswith("stop_")), 1), "秒")
    video, segs = record(dur)
    (OUT / "segments.json").write_text(json.dumps(segs, ensure_ascii=False, indent=1), encoding="utf-8")
    out = build(video, segs)
    total = sum(s["end"] - s["start"] for s in segs)
    print("影片", out, "長度", round(total, 1), "秒")


if __name__ == "__main__":
    main()
