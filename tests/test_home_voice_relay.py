"""Synthetic loopback operator relay -> app -> fixture model. No meeting or microphone."""
import asyncio
import base64
import os
import threading
import unittest
from unittest.mock import patch
from http.server import ThreadingHTTPServer

from aiohttp import ClientSession, web
from aiohttp.test_utils import TestClient, TestServer
from deploy.relay.kunyu_path_proxy import Handler, ProxyConfig, _drop_upstream_connection
from server.home_voice_chat import setup_home_voice_chat

ORIGIN = "https://operator.example.invalid"
ENV = {"KUNYU_HOME_CHAT_RELAY_OPERATOR":"operator", "KUNYU_HOME_CHAT_RELAY_KEY":"14"*32}
H = {"X-Kunyu-Voice-Chat":"1", "Sec-Fetch-Site":"same-origin"}
CREDS = {"Authorization":"Basic " + base64.b64encode(b"operator:unit-fixture").decode()}
MSG = {"messages":[{"role":"user","content":"synthetic"}]}


class VoiceRelay(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.calls = []
        async def model(request):
            self.calls.append(await request.json())
            return web.json_response({"choices":[{"message":{"content":"test reply"}}]})
        mock = web.Application()
        mock.router.add_post("/v1/chat/completions", model)
        self.model = TestServer(mock)
        await self.model.start_server()
        self.env = patch.dict(os.environ, {**ENV, "KUNYU_HOME_CHAT_TRUSTED_CIDRS":"",
                                           "MAGPIE_BASE_URL":str(self.model.make_url('/v1'))})
        self.env.start()
        self.grants = []
        self.hold_proof = False
        @web.middleware
        async def fixture(req, handler):
            self.grants.append(req.headers.get("X-Kunyu-Voice-Proof", ""))
            if self.hold_proof:
                return web.Response(status=204)
            return await handler(req)
        app = web.Application(middlewares=[fixture])
        setup_home_voice_chat(app, lambda _: False, lambda: "test-unrelated-control-token")
        async def unrelated(_):
            return web.Response()
        app.router.add_get("/fixture-unrelated", unrelated)
        self.server = TestServer(app)
        self.app = TestClient(self.server)
        await self.app.start_server()
        config = ProxyConfig("/kunyu", (self.server.host,self.server.port),
                             (self.server.host,self.server.port), "operator","unit-fixture",
                             app_scheme="http",deck_public_origin=ORIGIN)
        class Relay(Handler):
            def finish(self):
                try:
                    super().finish()
                finally:
                    _drop_upstream_connection("http", *self.config.app)
            def log_message(self,*args):
                pass
        Relay.config=config
        self.remote = ThreadingHTTPServer(("127.0.0.1",0),Relay)
        self.remote.daemon_threads = True
        self.thread=threading.Thread(target=self.remote.serve_forever,daemon=True)
        self.thread.start()
        self.base="http://127.0.0.1:%s/kunyu" % self.remote.server_address[1]
        self.session=ClientSession()

    async def asyncTearDown(self):
        await self.session.close()
        await asyncio.to_thread(self.remote.shutdown)
        self.remote.server_close()
        await self.app.close()
        await self.model.close()
        self.env.stop()

    async def test_authenticated_operator_and_private_turn(self):
        hdr = {**H,**CREDS}
        async with self.session.get(self.base+"/api/home-chat/access",headers=hdr) as response:
            self.assertEqual(response.status,200)
            self.assertEqual(await response.json(),{"available":True})
            self.assertNotIn("X-Kunyu-Voice-Proof", response.headers)
        proof=self.grants[-1]
        self.assertTrue(proof)
        duplicate=await self.app.get("/api/home-chat/access",headers={**H,"X-Kunyu-Voice-Proof":proof})
        self.assertEqual(duplicate.status,401)
        async with self.session.post(self.base+"/api/home-chat/turn",json=MSG,
                                     headers={**hdr,"Origin":ORIGIN}) as response:
            self.assertEqual(response.status,200)
            self.assertEqual(await response.json(),{"text":"test reply"})
        self.assertEqual(len(self.calls),1)
        self.assertNotEqual(self.grants[-1],proof)

    async def test_unconfigured_sources_and_other_routes(self):
        cases=[("GET","/api/home-chat/access",H,401),
               ("GET","/api/home-chat/access",{**H,**CREDS,"Sec-Fetch-Site":"cross-site"},403),
               ("POST","/api/home-chat/turn",{**H,**CREDS,"Origin":"https://viewer.invalid"},401),
               ("POST","/api/home-chat/turn",{**H,**CREDS},401),
               ("GET","/fixture-unrelated",{**H,**CREDS,"X-Kunyu-Voice-Proof":"unit-placeholder"},200)]
        for verb,path,headers,expected in cases:
            async with self.session.request(verb,self.base+path,headers=headers,json=MSG if verb=="POST" else None) as resp:
                self.assertEqual(resp.status,expected,(verb,path))
                await resp.read()
        self.assertFalse(self.grants[-1])
        self.assertFalse(self.calls)
        denied=await self.app.get("/api/home-chat/access",headers=H)
        self.assertEqual(denied.status,401)

    async def test_turn_bound_to_input_and_expires(self):
        path = "/api/home-chat/turn"
        data = b'{"messages":[{"role":"user","content":"ok"}]}'
        async def mint():
            self.hold_proof = True
            try:
                async with self.session.post(self.base+path, data=data, headers={
                    **H, **CREDS, "Origin":ORIGIN, "Content-Type":"application/json"
                }) as resp:
                    self.assertEqual(resp.status, 204)
                return self.grants[-1]
            finally:
                self.hold_proof = False
        proof = await mint()
        hdr={**H,"X-Kunyu-Voice-Proof":proof,"Content-Type":"application/json"}
        self.assertEqual((await self.app.post(path, data=data+b" ", headers=hdr)).status, 401)
        self.assertEqual((await self.app.post(path+"?mode=1", data=data, headers=hdr)).status, 401)
        self.assertEqual((await self.app.get("/api/home-chat/access", headers=hdr)).status, 401)
        self.assertFalse(self.calls)
        self.assertEqual((await self.app.post(path, data=data, headers=hdr)).status, 200)
        proof=await mint()
        with patch("server.home_voice_chat.time.time_ns", return_value=int(proof.split(".")[0])+16_000_000_000):
            self.assertEqual((await self.app.post(path,data=data,headers={**hdr,"X-Kunyu-Voice-Proof":proof})).status,401)
        self.assertEqual(len(self.calls),1)

    def test_explicit_operator_and_topology_required(self):
        def config(user="operator",password="private-fixture",host="127.0.0.1",origin=ORIGIN):
            return ProxyConfig("/kunyu",(host,1),("127.0.0.1",2),user,password,deck_public_origin=origin)
        for params in ({"user":"viewer"},{"password":""},{"host":"192.168.1.99"},{"origin":""}):
            with self.assertRaises(ValueError):
                config(**params)
        with patch.dict(os.environ,{"KUNYU_HOME_CHAT_RELAY_OPERATOR":""}):
            self.assertIsNone(config().voice_key)
        with patch.dict(os.environ,{"KUNYU_HOME_CHAT_RELAY_KEY":"invalid"}):
            with self.assertRaises(ValueError):
                config()
