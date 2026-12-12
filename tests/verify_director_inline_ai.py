"""Offline Chromium regression: the writing desk can only draft; no real model or PA is used.
Run: python tests/verify_director_inline_ai.py  (requires project Playwright/Chromium).
"""
import asyncio
import json
import os
from pathlib import Path

from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "web/assets/js/director-inline-ai.js"
ORIGIN = "http://127.0.0.1:12345"
HTML = """<!doctype html><meta charset=utf-8><textarea id=speech maxlength=400>原稿</textarea>
<div id=ai></div><script src="assets/js/director-inline-ai.js"></script><script>
window.cue={key:'run-1/cue-1',title:'年度发布'};
window.writes=0; speech.addEventListener('input',()=>writes++);
window.aiController=KunyuInlineAI.mount({root:ai,field:speech,context:()=>cue});
localStorage.setItem('kunyu_control_token_v1','fixture-only');
</script>"""


async def run():
    async with async_playwright() as p:
        browser = await p.chromium.launch(executable_path=os.environ.get("CHROMIUM", "/usr/bin/chromium"),
                                          headless=True, args=["--no-sandbox"])
        try:
            page = await browser.new_page()
            posts, unknown = [], []
            hold = None
            response = {"text": "润色草稿"}
            code = 200

            async def route(request_route):
                request = request_route.request
                if request.url == ORIGIN + "/kunyu/console-next.html":
                    return await request_route.fulfill(content_type="text/html; charset=utf-8", body=HTML)
                if request.url == ORIGIN + "/kunyu/assets/js/director-inline-ai.js":
                    return await request_route.fulfill(content_type="text/javascript", body=MODULE.read_text())
                if request.url == ORIGIN + "/kunyu/api/programme/copy-assist" and request.method == "POST":
                    assert request.headers.get("x-control-token") == "fixture-only"
                    posts.append(request.post_data_json)
                    if hold:
                        await hold.wait()
                    return await request_route.fulfill(status=code, content_type="application/json",
                                                       body=json.dumps(response, ensure_ascii=False))
                unknown.append(request.url)
                await request_route.abort()

            await page.route("**/*", route)
            await page.goto(ORIGIN + "/kunyu/console-next.html")
            act = lambda k: page.locator('[data-ai-action="%s"]' % k)
            field = page.locator("#speech")
            suggestion = page.locator("[data-ai-suggestion]")
            await act("polish").click()
            await suggestion.wait_for()
            assert await field.input_value() == "原稿" and await page.evaluate("writes") == 0
            assert posts[-1]["mode"] == "polish" and posts[-1]["cue"] == "年度发布"
            await suggestion.fill("我改过的稿子")
            await act("adopt").click()
            assert await field.input_value() == "我改过的稿子" and await page.evaluate("writes") == 1
            await act("undo").click()
            assert await field.input_value() == "原稿" and await page.evaluate("writes") == 2
            assert not await act("undo").is_visible()
            print("PASS one-click polish -> editable suggestion -> explicit draft adoption -> undo")
            await field.fill("")
            assert await act("polish").is_disabled()
            await act("qa").click()
            assert await page.locator("[data-ai-question]").evaluate("e=>document.activeElement===e")
            assert await act("generate").inner_text() == "生成问答"
            await page.locator("[data-ai-question]").fill("客户如何参与？")
            assert await act("generate").inner_text() == "生成回答"
            response = {"text": "问：客户如何参与？\n答：请嘉宾介绍具体方式。"}
            await page.locator("[data-ai-question]").press("Enter")
            await suggestion.wait_for()
            assert posts[-1]["mode"] == "generate" and "客户如何参与？" in posts[-1]["brief"]
            assert "问：" in posts[-1]["brief"] and "答：" in posts[-1]["brief"]
            assert await field.input_value() == ""
            await act("cancel").click()
            assert await field.input_value() == "" and await act("qa").is_visible() and not await page.locator("[data-ai-panel]").is_visible()
            print("PASS optional question/empty narration -> generate Q&A -> discard")
            await field.fill("正在编辑")
            await act("polish").click()
            await suggestion.wait_for()
            await field.fill("操作员更新后的原稿")
            assert not await suggestion.is_visible()
            # Adopting stale drafts must be harmless even for a programmatic click.
            await act("adopt").evaluate("b=>b.click()")
            assert await field.input_value() == "操作员更新后的原稿"
            print("PASS further source edits discard stale suggestions")
            await act("polish").click()
            await suggestion.wait_for()
            await page.evaluate("cue={key:'run-2/cue-1',title:'年度发布'}")
            await act("adopt").click()
            assert await field.input_value() == "操作员更新后的原稿"
            print("PASS same-named cue in another run cannot adopt old suggestion")
            hold = asyncio.Event()
            response = {"text": "过期的模型答复"}
            # Simulate a late server/transport response despite client cancellation.
            await page.evaluate("""() => { const raw = window.fetch; window.fetch = (url, opts) => {
                delete opts.signal; return raw(url, opts); }; }""")
            async with page.expect_request(lambda r: r.method == "POST"):
                await act("polish").click()
            await page.evaluate("""() => {document.dispatchEvent(new Event('draft-context-change'));
                cue={key:'run-2/cue-2',title:'嘉宾问答'}; speech.value='下一环节';}""")
            async with page.expect_response(lambda r: r.request.method == "POST"):
                hold.set()
            await page.evaluate("new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))")
            hold = None
            assert not await suggestion.is_visible() and await field.input_value() == "下一环节"
            print("PASS late response cannot populate another selected cue")
            for code, response in [(503, {}), (200, {"text": "字" * 401}), (200, {"text": ""})]:
                await act("polish").click()
                await page.wait_for_function("""() => document.querySelector('[data-ai-status]').textContent
                    && !document.querySelector('.inline-ai').hasAttribute('aria-busy')""")
                assert not await suggestion.is_visible() and await field.input_value() == "下一环节"
                await act("cancel").click()
            print("PASS unavailable model, oversize or empty replies preserve original")
            response = {"text":"只有回答，没有写出问题"}
            await act("qa").click()
            await act("generate").click()
            await page.get_by_text("未生成完整问答，请重试。").wait_for()
            assert not await suggestion.is_visible() and await field.input_value() == "下一环节"
            await act("cancel").focus()
            await page.keyboard.press("Escape")
            assert await act("qa").is_visible() and not await page.locator("[data-ai-panel]").is_visible()
            print("PASS invalid Q&A cannot masquerade as a pair; Escape returns to preview")
            assert not unknown and len(posts) == 9, (posts, unknown)
            print("PASS only authenticated draft API called; no TAKE/speech/meeting request")
        finally:
            await browser.close()


if __name__ == "__main__":
    asyncio.run(run())

