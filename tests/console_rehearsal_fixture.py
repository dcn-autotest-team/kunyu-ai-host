"""Static rehearsal fixture: all requests are intercepted, none may touch a service."""
from urllib.parse import urlsplit

from tests.test_console_stage_safety import WEB

URL = "http://console.test/console-rehearsal.html"
ASSETS = {
    "/console-rehearsal.html", "/assets/console-rehearsal.js", "/assets/console-rehearsal.css",
    "/assets/console.css", "/assets/a36_action_ref.jpg", "/assets/kutai-logo-white.png",
    "/assets/kutai-logo.png",
    "/assets/console-rehearsal/hero.webp",
    # 标签图标（favicon）也走静态拦截，否则会被记成 LESSON-FAULT
    "/assets/favicon.svg", "/assets/favicon-32.png", "/assets/favicon-16.png",
    "/assets/apple-touch-icon.png",
}


async def observe_lesson(context, faults):
    async def static_only(route):
        request = route.request
        url = urlsplit(request.url)
        if (url.scheme, url.netloc) != ("http", "console.test") or request.method != "GET" or url.path not in ASSETS:
            faults.append(f"{request.method} {request.url}")
            await route.abort()
            return
        await route.fulfill(path=str(WEB / url.path[1:]))

    await context.route("**/*", static_only)
    context.on("console", lambda msg: faults.append(msg.text) if msg.text.startswith("LESSON-FAULT:") else None)
    context.on("weberror", lambda err: faults.append(str(err.error)))
    # Detect attempted access (even if rejected by the CSP or caught in app code).
    await context.add_init_script("""(() => {
      if (location.pathname !== '/console-rehearsal.html') return;
      const block = name => function () { console.warn('LESSON-FAULT:' + name); throw Error(name); };
      for (const key of ['localStorage','sessionStorage','indexedDB']) {
        Object.defineProperty(window, key, {get:block(key)});
      }
      for (const key of ['fetch','XMLHttpRequest','WebSocket','EventSource','AudioContext','RTCPeerConnection']) {
        if (key in window) window[key] = block(key);
      }
      navigator.sendBeacon = block('beacon');
      if (navigator.mediaDevices) for (const key of ['getUserMedia','getDisplayMedia']) navigator.mediaDevices[key] = block(key);
      addEventListener('securitypolicyviolation', e => console.warn('LESSON-FAULT:CSP ' + e.violatedDirective));
    })()""")


async def nameplate(page, name):
    await page.get_by_role("button", name="嘉宾名牌").click()
    await page.get_by_role("textbox", name="嘉宾姓名").fill(name)
    await page.get_by_role("button", name="应用到预览").click()
