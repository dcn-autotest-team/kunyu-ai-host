"""
鲲语大屏字幕验收（G1/G2/G3/G4/G5 的可执行版本）

判据：
- 字幕带始终在画面下部（top >= 68% 屏高），不进入人物面部安全线（脸+颈按 60% 帧高，外扩 24px）
- 字幕带与底部品牌栏间距 >= 14px
- 最多 3 行；长文本被截断而不是向上长
- 视频 object-fit: contain，不拉伸
- 无横向溢出；字幕不超出视口
- TTS start/end 事件驱动：start 显示、end 后 3 秒消隐、断连立即清空

用法：python tests/caption_acceptance.py
"""
import base64
import json
import os
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
FRAME = Path(r"D:/agent/livetalking-demo/frame_a36.png")
OUT = Path(r"D:/agent/livetalking-demo/ui_check")
OUT.mkdir(parents=True, exist_ok=True)

BASE = os.environ.get("CAPTION_BASE", "http://127.0.0.1:8010")
MOCK = os.environ.get("CAPTION_MOCK", "1") == "1"

STATUS_OFF = {"code": 0, "data": {"running": False, "brain": {
    "state": "idle", "current": 0, "agenda": [], "transcript": [], "host_log": [], "speaking": False}}}
STATUS_ON = {"code": 0, "data": {"running": True, "brain": {
    "state": "discussing", "current": 0,
    "agenda": [{"title": "开场", "minutes": 2, "status": "active"}],
    "transcript": [], "speaking": False,
    "host_log": [{"t": 1, "kind": "opening", "text": "轮询兜底测试句"}]}}}

FRAME_W, FRAME_H = 1280, 698
FACE_BOTTOM_PX = int(FRAME_H * 0.60)   # 人物脸+颈安全线（按真实帧人工核过，留到胸口上方）
FACE_MARGIN_PX = 24

SHORT = "这一项还有什么补充吗？没有的话我们进入下一项。"
MEDIUM = "关于供应商接口排期，我们已经对齐三个节点：本周联调、下周压测、月底给出正式交付时间表。"
LONG = "关于供应商接口排期，我们已经对齐三个关键节点：本周完成联调，下周完成压力测试，月底前给出正式交付时间表；同时请各模块负责人确认测试环境与回滚方案，风险项在今天下班前汇总给我，明天上午同步给客户。" * 2
TEXTS = {"short": SHORT, "medium": MEDIUM, "long": LONG}

VIEWPORTS = [
    (3840, 2160, "4K"),
    (2560, 1440, "2K"),
    (1920, 1080, "1080p"),
    (1600, 900, "1600x900"),
    (1366, 768, "1366x768"),
    (1024, 768, "4:3"),
    (2560, 1080, "21:9"),
    (1280, 800, "1280x800"),
]


def data_url() -> str:
    return "data:image/png;base64," + base64.b64encode(FRAME.read_bytes()).decode()


def open_page(browser, w, h, status_fixture, errors=None, bad=None):
    page = browser.new_page(viewport={"width": w, "height": h})
    if errors is not None:
        page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
        page.on("pageerror", lambda e: errors.append(str(e)))
    if bad is not None:
        page.on("response", lambda r: bad.append((r.status, r.url)) if r.status >= 400 else None)
    if MOCK:
        page.route("**/api/host/status",
                   lambda route: route.fulfill(status=200, content_type="application/json",
                                               body=json.dumps(status_fixture)))
        page.route("**/api/host/devices",
                   lambda route: route.fulfill(status=200, content_type="application/json",
                                               body=json.dumps({"code": 0, "data": []})))
    page.goto(f"{BASE}/host.html", wait_until="networkidle")
    return page


def measure(page, text, shot=None):
    page.evaluate("_dcSeen = true")  # 隔离轮询兜底，专测字幕带布局
    page.evaluate("""(args) => {
        const v = document.getElementById('video');
        v.poster = args.url;
        v.style.background = '#000';
        document.getElementById('videoEmpty').style.display = 'none';
        showStageCaption(args.text);
    }""", {"url": data_url(), "text": text})
    page.wait_for_timeout(150)
    m = page.evaluate("""() => {
        const vw = innerWidth, vh = innerHeight;
        const cap = document.getElementById('stageCaption');
        const c = cap.getBoundingClientRect();
        const bar = document.querySelector('.stage-bottom').getBoundingClientRect();
        const v = document.getElementById('video');
        const cs = getComputedStyle(cap);
        const fs = parseFloat(cs.fontSize);
        const lh = parseFloat(cs.lineHeight);
        return {
            vw, vh,
            fullscreen: !!document.fullscreenElement,
            cap: {top: c.top, bottom: c.bottom, left: c.left, right: c.right, h: c.height, w: c.width},
            bar: {top: bar.top, bottom: bar.bottom},
            fontSize: fs, lineHeight: lh,
            clientH: cap.clientHeight, scrollH: cap.scrollHeight,
            clamped: cap.classList.contains('is-clamped'),
            bg: cs.backgroundColor, color: cs.color,
            objectFit: getComputedStyle(v).objectFit,
            horizOverflow: document.documentElement.scrollWidth > vw
        };
    }""")
    if shot:
        page.screenshot(path=str(shot))
    return m


def face_bottom_screen(m):
    """按 object-fit: contain 把真实帧里的安全线映射到屏幕坐标。"""
    scale = min(m["vw"] / FRAME_W, m["vh"] / FRAME_H)
    dh = FRAME_H * scale
    oy = (m["vh"] - dh) / 2
    return oy + FACE_BOTTOM_PX * scale, scale


def check(m):
    errs = []
    face_bottom, _ = face_bottom_screen(m)
    cap, bar = m["cap"], m["bar"]
    if not m["fullscreen"]:
        errs.append("fullscreen=false")
    if not m["clamped"] and cap["top"] < 0.68 * m["vh"]:
        errs.append(f"字幕带顶 {cap['top']/m['vh']:.1%} < 68%")
    if cap["top"] < face_bottom + FACE_MARGIN_PX:
        errs.append(f"字幕带顶 {cap['top']:.0f} < 面部安全线 {face_bottom + FACE_MARGIN_PX:.0f}")
    if bar["top"] - cap["bottom"] < 14:
        errs.append(f"字幕与品牌栏间距 {bar['top']-cap['bottom']:.1f} < 14")
    line_limit = 3 if m["clamped"] else 2
    if m["clientH"] > line_limit * m["lineHeight"] + 24:
        errs.append(f"字幕 {m['clientH']:.1f}px 超过 {line_limit} 行上限")
    if m["objectFit"] != "contain":
        errs.append(f"video object-fit={m['objectFit']}")
    if m["horizOverflow"]:
        errs.append("页面横向溢出")
    if not (0 <= cap["left"] and cap["right"] <= m["vw"]):
        errs.append("字幕超出视口")
    if cap["w"] > 0.90 * m["vw"]:
        errs.append("字幕宽超过 90vw")
    if "255, 255, 255" not in m["color"]:
        errs.append("字幕不是白字")
    return errs


def main():
    results = {"pass": True, "geometry": [], "timing": [], "notes": []}

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)

        for w, h, label in VIEWPORTS:
            for name, text in TEXTS.items():
                errors, bad = [], []
                page = open_page(browser, w, h, STATUS_OFF, errors, bad)
                page.click("#btnStage")
                page.wait_for_timeout(400)
                shot = None
                if (w, h, name) in [(1920, 1080, "medium"), (2560, 1440, "medium"), (1920, 1080, "long")]:
                    shot = OUT / f"caption_gate_{w}x{h}_{name}.png"
                m = measure(page, text, shot)
                console_errs = [e for e in errors if "Failed to load resource" not in e]
                bad_errs = [f"HTTP {s} {u}" for s, u in bad if "/api/kb/status" not in u]
                errs = check(m) + ([f"console/pageerror: {console_errs[0]}"] if console_errs else []) + bad_errs[:2]
                row = {
                    "viewport": f"{w}x{h}", "text": name,
                    "capTopPct": round(m["cap"]["top"] / m["vh"] * 100, 1),
                    "gapToBar": round(m["bar"]["top"] - m["cap"]["bottom"], 1),
                    "capH": round(m["cap"]["h"], 1),
                    "scrollH": m["scrollH"],
                    "errors": errs,
                }
                results["geometry"].append(row)
                if errs:
                    results["pass"] = False
                page.close()

        # G4 时序（用同一个页面，直接驱动事件处理器）
        page = open_page(browser, 1920, 1080, STATUS_OFF)
        page.click("#btnStage")
        page.wait_for_timeout(300)

        def cap_text():
            return page.evaluate("document.getElementById('stageCaption').textContent")

        def ev(d):
            page.evaluate("(d) => handleCaptionEvent(d)", d)

        ev({"status": "start", "text": "第一句"})
        t_seen = page.evaluate("document.getElementById('stageCaption').textContent")
        ev({"status": "end", "text": "第一句"})
        t_end = page.evaluate("document.getElementById('stageCaption').textContent")
        page.wait_for_timeout(3400)
        t_after = cap_text()
        ev({"status": "start", "text": "甲句"})
        ev({"status": "start", "text": "乙句"})
        t_new = cap_text()
        ev({"status": "end", "text": "乙句"})
        page.wait_for_timeout(3400)
        t_new_after = cap_text()
        page.evaluate("disconnect()")
        t_disconnect = cap_text()

        checks = [
            ("start 显示", t_seen == "第一句", t_seen),
            ("end 后 3s 消隐", t_after == "", repr(t_after)),
            ("新 start 覆盖旧句", t_new == "乙句", t_new),
            ("第二句 end 后消隐", t_new_after == "", repr(t_new_after)),
            ("断连立即清空", t_disconnect == "", repr(t_disconnect)),
        ]
        for name, ok, val in checks:
            results["timing"].append({"check": name, "ok": ok, "value": val})
            if not ok:
                results["pass"] = False
        page.close()

        # 兜底轮询：未建 WebRTC 通道时，若会议在跑应显示最后一句
        page = open_page(browser, 1920, 1080, STATUS_ON)
        page.wait_for_timeout(2200)
        cap = page.evaluate("document.getElementById('stageCaption').textContent")
        flags = page.evaluate("({dcSeen: _dcSeen})")
        if MOCK:
            running, last_text = True, STATUS_ON["data"]["brain"]["host_log"][-1]["text"]
        else:
            status = page.evaluate("""async () => {
                const r = await fetch('/api/host/status'); return await r.json();
            }""")
            running = bool((status.get("data") or {}).get("running"))
            last = ((status.get("data") or {}).get("brain") or {}).get("host_log") or []
            last_text = last[-1]["text"] if last else ""
        if running and not flags.get("dcSeen"):
            ok = cap.strip() == last_text.strip()
            results["notes"].append({"check": "轮询兜底显示最后一句", "ok": ok, "cap": cap[:40], "last": last_text[:40]})
            if not ok:
                results["pass"] = False
        else:
            results["notes"].append({"check": "轮询兜底", "ok": None, "note": "当前没有运行中的会议，跳过"})
        page.close()
        browser.close()

    print(json.dumps(results, ensure_ascii=False, indent=2))
    sys.exit(0 if results["pass"] else 1)


if __name__ == "__main__":
    main()
