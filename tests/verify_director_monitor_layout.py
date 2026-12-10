"""Monitor hierarchy, stage feedback and preview isolation on the actual director page.

CHROMIUM_BIN=/path/to/chromium python tests/verify_director_monitor_layout.py
Starts a loopback show server with ephemeral state and simulated stage telemetry.
No live media, external host, persisted meeting, screenshots or new dependencies.
"""
import argparse
import asyncio
import os
import re
import sys
from pathlib import Path

from aiohttp import web
from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright, expect


# Composite translucent surfaces before calculating relative luminance. Tested
# controls have opaque foreground and element opacity 1 (not disabled).
CONTRAST = r"""el => {
  function rgba(css) {
    const c=css.match(/(?:\d*\.)?\d+/g).map(Number);
    return c.length===3 ? [...c,1] : c;
  }
  const over=(top,bg)=>top.slice(0,3).map((v,i)=>v*top[3]+bg[i]*(1-top[3]));
  const chain=[];
  for(let n=el;n;n=n.parentElement) chain.unshift(n);
  let bg=[255,255,255];
  for(const n of chain) bg=over(rgba(getComputedStyle(n).backgroundColor),bg);
  const lum=c=>c.map(v=>v/255).map(v=>v<=.04045?v/12.92:((v+.055)/1.055)**2.4)
                .reduce((sum,v,i)=>sum+v*[.2126,.7152,.0722][i],0);
  const a=lum(over(rgba(getComputedStyle(el).color),bg)), b=lum(bg);
  return (Math.max(a,b)+.05)/(Math.min(a,b)+.05);
}"""


async def check(browser, root, width, height, theme):
    from server.show_routes import setup_show_routes

    app = web.Application()
    state = setup_show_routes(app, state_path="", audit_path="")
    app.router.add_static("/", root / "web")
    async with TestServer(app, host="127.0.0.1") as server:
        ctx = await browser.new_context(viewport={"width": width, "height": height}, locale="zh-CN")
        try:
            page = await ctx.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            url = server.make_url("/console-next.html").with_query(rehearsal="1", remote="1", theme=theme)
            await page.goto(str(url))
            d = page.locator
            await d("#takeoverConfirm").click()
            await expect(d("#rbLease")).to_have_text("已接管")
            await d("#avatarLater").click()
            await expect(d("#take")).to_be_disabled()
            live = page.get_by_role("region", name="播出", exact=True)
            preview = page.get_by_role("region", name="待播", exact=True)
            await expect(live).to_be_visible()
            await expect(preview.get_by_text("仅编导可见")).to_be_visible()
            assert await live.locator(".output-name:visible").all_text_contents() == ["声音","字幕","大屏","录制"]
            for label in ("舞台声音", "字幕", "舞台大屏", "录制"):
                await expect(live.get_by_role("button", name=label, exact=True)).to_be_visible()

            hint = live.get_by_role("status")
            await expect(hint).to_have_text("舞台未连接")
            # Report stage telemetry to the actual state machine; refresh only
            # replaces waiting for its normal three-second polling interval.
            async def status(visible, presented):
                state.update_stage_status({"page":"index.html", "conn":"connected",
                    "viewport":{"width":1280,"height":720,"visible":visible},
                    "video":{"width":160 if presented else 0, "height":90 if presented else 0,
                             "frames":1 if presented else 0, "presented":presented}})
                await page.evaluate("KunyuRehearsal.refresh()")
            await status(True, False)
            await expect(hint).to_have_text("数字人未连接")
            snap = state.snapshot()
            await state.execute({"action":"avatar_start", "command_id":"monitor-visual-start",
                "actor":snap["lease"]["actor"], "lease_id":snap["lease"]["id"],
                "expected_revision":snap["revision"], "args":{}})
            await page.evaluate("KunyuRehearsal.refresh()")
            await expect(hint).to_have_text("等待首页出画")
            await status(False, False)
            await expect(hint).to_have_text("舞台在后台 · 监看暂停")
            # Containment plus pairwise intersection: no clipping by .panel or
            # collision between the warning, monitor name and output group.
            bar = live.locator(".bar")
            assert await bar.evaluate("""bar=>{
              const box=bar.getBoundingClientRect(), rs=[...bar.children].filter(n=>!n.hidden)
                      .map(n=>n.getBoundingClientRect());
              return rs.every(r=>r.left>=box.left-1 && r.right<=box.right+1
                         && r.top>=box.top-1 && r.bottom<=box.bottom+1) &&
                rs.every((a,i)=>rs.slice(i+1).every(b=>a.right<=b.left+1 || b.right<=a.left+1
                            || a.bottom<=b.top+1 || b.bottom<=a.top+1));
            }"""), f"{theme} {width}: monitor controls collide"
            await status(True, True)
            await expect(hint).to_be_hidden()
            await status(True, False)
            await expect(hint).to_have_text("等待首页出画")

            await d('[data-tab="agenda"]').click()
            await page.get_by_role("button", name="准备", exact=True).nth(1).click()
            await d("#kind").select_option("card")
            await d("#copy").fill("嘉宾对谈 · 验收")
            await d("#apply").click()
            await expect(preview.locator("#preview b")).to_have_text("嘉宾对谈 · 验收")
            await expect(live.locator("#program")).not_to_contain_text("嘉宾对谈 · 验收")
            await expect(d("#take")).to_be_enabled()
            for el in (live.locator(".monitor-name"), preview.locator(".monitor-name"), d("#take")):
                assert await el.evaluate(CONTRAST) >= 4.5, (theme,width,await el.inner_text())
            await page.keyboard.press("Tab")
            await live.get_by_role("button", name="字幕", exact=True).focus()
            assert await d('[data-output="字幕"]').evaluate(
                "n=>n.matches(':focus-visible') && parseFloat(getComputedStyle(n).outlineWidth)>=2")
            # Keyboard long-press feedback must be readable before executing.
            # Releasing immediately should not mutate the authoritative scene.
            await d("#panic").focus()
            await page.keyboard.down("Space")
            try:
                await expect(d("#panic")).to_have_class(re.compile(r"\bis-holding\b"))
                assert await d("#panic").evaluate(CONTRAST) >= 4.5, "insufficient held-button contrast"
            finally:
                await page.keyboard.up("Space")
            assert state.snapshot()["program"]["scene"]=="avatar_live", "short hold fired panic"
            await d("#take").click()
            await expect(live.locator("#program b")).to_have_text("嘉宾对谈 · 验收")
            await expect(hint).to_be_hidden()  # avatar first-frame warning not applicable to title cards
            assert await page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            assert not errors, errors
            print(f"PASS {theme} {width}×{height}: monitors, stage status, controls, contrast, prepare/take")
        finally:
            await ctx.close()


async def main(root):
    sys.path.insert(0, str(root))
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path=os.getenv("CHROMIUM_BIN"))
        try:
            for width, height in ((1440,900), (1366,768)):
                for theme in ("light","dark"):
                    await check(browser, root, width, height, theme)
        finally:
            await browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    asyncio.run(main(parser.parse_args().root.resolve()))
