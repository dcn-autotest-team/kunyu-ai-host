"""Run the repository host page with its own meeting state and an existing avatar renderer.

From the repo root, run with the LiveTalking Python environment:
    python tests/tools/serve_host_baseline.py
Open http://127.0.0.1:8011/host.html?baseline=1
"""
import os
import sys
from pathlib import Path

import aiohttp
from aiohttp import web

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)
from dotenv import load_dotenv
load_dotenv()
for name, subdir in (("KB_DIR", "kb"), ("HOST_MINUTES_DIR", "minutes"), ("HOST_TMP_DIR", "uploads")):
    os.environ[name] = str(ROOT / "meeting_host/tmp/regression" / subdir)
from host.brain import SERVER
from server.host_routes import setup_host_routes
from server.kb_routes import setup_kb_routes


async def offer(request):
    async with aiohttp.ClientSession() as client:
        async with client.post(SERVER + "/offer", json=await request.json()) as response:
            return web.Response(body=await response.read(), status=response.status, content_type="application/json")


if __name__ == "__main__":
    app = web.Application(client_max_size=100 * 1024**2)
    app.router.add_post("/offer", offer)
    setup_host_routes(app)
    setup_kb_routes(app)
    app.router.add_static("/", ROOT / "web")
    web.run_app(app, host="127.0.0.1", port=8011)
