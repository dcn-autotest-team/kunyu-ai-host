"""Draft parsing through the real browser upload path and a loopback model stub (not NPU QA)."""
import asyncio
import io
import json
import os
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from xml.sax.saxutils import escape

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from server.copy_assist import setup_copy_assist


def document(rows):
    # Minimal valid Office Open XML word document with text in distinct cells.
    table = ''.join('<w:tr>'+''.join('<w:tc><w:p><w:r><w:t>'+escape(col)+'</w:t></w:r></w:p></w:tc>' for col in row)
                    +'</w:tr>' for row in rows)
    return document_body('<w:tbl>'+table+'</w:tbl>')


def document_body(body):
    ns = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('[Content_Types].xml','<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
        z.writestr('_rels/.rels','<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>')
        z.writestr('word/document.xml','<w:document xmlns:w="'+ns+'"><w:body>'+body+'</w:body></w:document>')
    return buf.getvalue()


class SourceTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.calls = []
        self.rows = [dict(title="嘉宾对谈",time="15分钟",owner="小林",script="请小林上台。")]
        self.src = "嘉宾对谈 15分钟 主讲人小林 主持词：请小林上台。"
        async def model(req):
            self.calls.append(await req.json())
            return web.json_response({"choices":[{"message":{"content":json.dumps(self.rows,ensure_ascii=False)}}]})
        upstream = web.Application()
        upstream.router.add_post('/v1/chat/completions', model)
        us = TestServer(upstream); await us.start_server(); self.addAsyncCleanup(us.close)
        self.env=patch.dict(os.environ,{'MAGPIE_BASE_URL':str(us.make_url('/v1'))});self.env.start();self.addCleanup(self.env.stop)
        app=web.Application()
        setup_copy_assist(app,lambda req:req.headers.get('X-Control-Token')=='local-test')
        app.router.add_static('/',Path(__file__).resolve().parents[1]/'web')
        self.cli=TestClient(TestServer(app));await self.cli.start_server();self.addAsyncCleanup(self.cli.close)

    async def post(self, source=None, **kw):
        return await self.cli.post('/api/programme/rundown-draft',json={'source':self.src if source is None else source},
                                   headers={'X-Control-Token':'local-test',**kw})

    async def test_ai_draft_fidelity_and_missing_fields(self):
        response=await self.post()
        self.assertEqual(response.status,200)
        self.assertEqual((await response.json())['rows'],self.rows)
        self.assertEqual(self.calls[0]['messages'][-1]['content'],self.src)
        self.assertEqual(response.headers['Cache-Control'],'no-store')
        self.rows[0].update(time='',owner='',script='')
        self.assertEqual((await self.post("嘉宾对谈")).status,200)

    async def test_auth_origin_size_and_remote_disabled(self):
        self.assertEqual((await self.cli.post('/api/programme/rundown-draft',json={'source':self.src})).status,401)
        self.assertEqual((await self.post(Origin='https://not-this-site.example')).status,403)
        self.assertEqual((await self.post('哈'*6001)).status,400)
        with patch.dict(os.environ,{'MAGPIE_BASE_URL':'https://example.org/v1'}):
            self.assertEqual((await self.post()).status,503)
        self.assertEqual(self.calls,[])

    async def test_unsupported_model_output_not_applied(self):
        self.rows[0]['script']='并非原文的台词'
        self.assertEqual((await self.post()).status,422)
        self.rows='not a list'
        self.assertEqual((await self.post()).status,422)

    async def open_editor(self):
        from playwright.async_api import async_playwright
        self.pw=await async_playwright().start();self.addAsyncCleanup(self.pw.stop)
        b=await self.pw.chromium.launch(executable_path=os.getenv('KUNYU_TEST_CHROMIUM') or None,
                                        args=['--no-sandbox'])
        self.addAsyncCleanup(b.close)
        self.page=p=await b.new_page()
        p.set_default_timeout(4000)
        await p.goto(str(self.cli.make_url('/kickoff.html')))
        await p.locator('#mode-edit').click()
        await p.get_by_text('从已有节目单开始',exact=True).click()
        return p

    async def test_word_table_cancel_then_import_editable_cues(self):
        from playwright.async_api import expect
        p=await self.open_editor()
        rows=[['环节','时长','负责人','台词'],['主持开场','09:00–09:03','小李','欢迎各位。'],['嘉宾报告','15分钟','小林','请上台。']]
        await p.locator('#source-file').set_input_files(dict(name='有表格的节目单.docx',mimeType='application/vnd.openxmlformats-officedocument.wordprocessingml.document',buffer=document(rows)))
        await expect(p.locator('#source-lines')).to_have_value('\n'.join('\t'.join(r) for r in rows))
        self.assertEqual(self.calls,[])
        await p.locator('#source-build').click()
        await p.locator("dialog.ma-confirm[open] [data-a=no]").click()
        await expect(p.locator('#total-duration')).to_have_text('180 分钟')
        await p.locator('#source-build').click()
        await p.locator("dialog.ma-confirm[open] [data-a=yes]").click()
        await expect(p.locator('#total-duration')).to_have_text('18 分钟')
        await p.locator('#cue-list button').filter(has_text='嘉宾报告').first.click()
        await expect(p.locator('#edit-content')).to_have_value('请上台。')
        await expect(p.locator('#edit-minutes')).to_have_value('15')
        await expect(p.locator('#edit-owner')).to_have_value('小林')
        await p.locator('#edit-content').fill('改后的台词。')
        self.assertEqual(self.calls,[])

    async def test_ai_explicit_review_only_and_source_changes_clear_it(self):
        from playwright.async_api import expect
        p=await self.open_editor()
        await p.evaluate("localStorage.setItem('kunyu_control_token_v1','local-test')")
        await p.locator('#source-lines').fill(self.src)
        await p.locator('#source-ai').click()
        await expect(p.locator('#source-review')).to_contain_text('请小林上台。')
        await expect(p.locator('#total-duration')).to_have_text('180 分钟')
        await p.locator('#source-lines').fill('新节目');await expect(p.locator('#source-review')).to_be_empty()
        await p.locator('#source-lines').fill(self.src);await p.locator('#source-ai').click()
        await expect(p.locator('#source-review')).to_contain_text('15 分钟')
        await p.locator('#source-build').click()
        await p.locator("dialog.ma-confirm[open] [data-a=yes]").click()
        await expect(p.locator('#total-duration')).to_have_text('15 分钟')
        self.assertEqual(len(self.calls),2)

    async def test_manual_word_line_breaks_keep_authored_duration_and_script(self):
        from playwright.async_api import expect
        p = await self.open_editor()
        body = ('<w:p><w:r><w:t>环节：主持开场</w:t><w:br/><w:t>时长：3分钟</w:t>'
                '<w:cr/><w:t>台词：欢迎大家。</w:t></w:r></w:p>')
        await p.locator('#source-file').set_input_files(dict(name='编排.docx',mimeType='application/octet-stream',buffer=document_body(body)))
        await expect(p.locator('#source-status')).to_contain_text('已读取')
        await p.locator('#source-build').click()
        await p.locator("dialog.ma-confirm[open] [data-a=yes]").click()
        await expect(p.locator('#total-duration')).to_have_text('3 分钟',timeout=2000)
        await p.locator('#cue-list button').first.click()
        await expect(p.locator('#edit-title')).to_have_value('主持开场')
        await expect(p.locator('#edit-content')).to_have_value('欢迎大家。')
        self.assertEqual(self.calls, [])

    async def test_word_tab_stops_are_not_text_but_authored_tabs_are_columns(self):
        from playwright.async_api import expect
        p = await self.open_editor()
        body = ('<w:p><w:pPr><w:tabs><w:tab w:val="left" w:pos="720"/></w:tabs></w:pPr>'
                '<w:r><w:t>环节</w:t><w:tab/><w:t>时长</w:t><w:tab/><w:t>台词</w:t></w:r></w:p>'
                '<w:p><w:r><w:t>主持开场</w:t><w:tab/><w:t>3分钟</w:t><w:tab/><w:t>欢迎。</w:t></w:r></w:p>')
        await p.locator('#source-file').set_input_files(dict(name='节目.docx',mimeType='application/octet-stream',buffer=document_body(body)))
        await expect(p.locator('#source-lines')).to_have_value('环节\t时长\t台词\n主持开场\t3分钟\t欢迎。',timeout=2000)
        await p.locator('#source-build').click()
        await p.locator("dialog.ma-confirm[open] [data-a=yes]").click()
        await expect(p.locator('#total-duration')).to_have_text('3 分钟')
        self.assertEqual(self.calls, [])

    async def test_word_table_keeps_line_break_and_tab_in_one_cell(self):
        from playwright.async_api import expect
        p = await self.open_editor()
        def cell(content):
            return '<w:tc><w:p><w:r>'+content+'</w:r></w:p></w:tc>'
        head=''.join(cell('<w:t>'+name+'</w:t>') for name in ('环节','时长','负责人','台词'))
        row=''.join(cell('<w:t>'+v+'</w:t>') for v in ('报告','10','小林'))
        row+=cell('<w:t>欢迎。</w:t><w:br/><w:t>请</w:t><w:tab/><w:t>开始。</w:t>')
        body='<w:tbl><w:tr>'+head+'</w:tr><w:tr>'+row+'</w:tr></w:tbl>'
        await p.locator('#source-file').set_input_files(dict(name='台本.docx',mimeType='application/octet-stream',buffer=document_body(body)))
        await expect(p.locator('#source-lines')).to_have_value('环节\t时长\t负责人\t台词\n报告\t10\t小林\t欢迎。 请 开始。',timeout=2000)
        await p.locator('#source-build').click()
        await p.locator("dialog.ma-confirm[open] [data-a=yes]").click()
        await p.locator('#cue-list button').first.click()
        await expect(p.locator('#edit-owner')).to_have_value('小林')
        await expect(p.locator('#edit-content')).to_have_value('欢迎。 请 开始。')
        self.assertEqual(self.calls, [])
