"""#723: template controls use consistent geometry at desktop and mobile widths.

Run with KUNYU_TEST_CHROMIUM=/path/to/chromium; uses local browser only.
"""
import json, os
from mimetypes import guess_type
from pathlib import Path
from urllib.parse import urlsplit
from playwright.sync_api import sync_playwright, expect
origin="http://127.0.0.1:7230"
web=Path(os.getenv("KUNYU_TEST_WEB_ROOT", Path(__file__).resolve().parents[1]/"web"))
exe=os.getenv("KUNYU_TEST_CHROMIUM")
with sync_playwright() as pw, pw.chromium.launch(**({"executable_path":exe} if exe else {})) as br:
    for w,h in ((320,640),(360,640),(390,844),(1440,900)):
        p=br.new_page(viewport={"width":w,"height":h},has_touch=w<600)
        writes=[]
        def reply(route):
            req=route.request
            url=urlsplit(req.url)
            if f'{url.scheme}://{url.netloc}' != origin: return route.abort()
            path=url.path.removeprefix('/kunyu').lstrip('/')
            if req.method != 'GET':
                writes.append((req.method,path))
                return route.fulfill(status=405)
            if path.startswith('api/'): return route.fulfill(json={"code":0,"data":{}})
            file=web/path
            if file.is_file(): return route.fulfill(path=file,content_type=guess_type(file)[0] or 'application/octet-stream')
            return route.fulfill(status=404)
        p.route('**/*',reply)
        p.goto(origin+"/kunyu/console-next.html?rehearsal=0&remote=1")
        summary=p.locator('#reuseMore > summary')
        if w < 600: expect(summary).to_be_visible()
        if w < 600 and not p.locator('#reuseMore').evaluate('el=>el.open'): summary.click()
        expect(p.locator('#templateName')).to_be_visible()
        result=p.evaluate("""() => Object.fromEntries([...document.querySelectorAll('.template-bar select,.template-bar input,.template-bar button')].map(e=>{
            const r=e.getBoundingClientRect(),s=getComputedStyle(e);
            return [e.id,[r.width,r.height,s.borderRadius,s.fontSize]];
        }))""")
        print(json.dumps({"w":w,"h":h,"controls":result,"writes":writes,"overflow":p.evaluate('document.documentElement.scrollWidth-innerWidth')},ensure_ascii=False))
        assert not writes, writes
        assert p.evaluate('document.documentElement.scrollWidth-innerWidth') == 0
        assert len(result) == 5, result
        expected = [44, "8px", "16px" if w < 821 else "13px"]
        assert all(values[0] >= 44 and values[1:] == expected for values in result.values()), (w, result)

        p.close()
