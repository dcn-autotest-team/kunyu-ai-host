import os, json, time, traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import musetalk_api as m

HOST = os.environ.get("MUSETALK_HOST", "127.0.0.1")
PORT = int(os.environ.get("MUSETALK_PORT", "18830"))

class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, fmt, *args):
        print("%s - %s" % (self.address_string(), fmt % args), flush=True)
    def _send(self, code, body=b"", ctype="application/json", headers=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, str(v))
        self.end_headers()
        if body:
            self.wfile.write(body)
    def do_GET(self):
        if self.path == "/health":
            self._send(200, json.dumps({"ok": True, "avatar_id": getattr(m, "AVATAR_ID", None),
                                        "load_sec": m._st.get("load_sec"),
                                        "frames": len(m._st.get("frames", []))}).encode())
        else:
            self._send(404, b"{}")
    def do_POST(self):
        if self.path != "/render":
            self._send(404, b"{}"); return
        n = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(n)
        try:
            t0 = time.time()
            mp4, stat = m.make_avatar_video(body)
            self._send(200, mp4, "video/mp4", {
                "X-Gen-Ms": stat["gen_ms"], "X-Audio-Sec": stat["audio_sec"],
                "X-Frames": stat["frames"], "X-Total-Ms": round((time.time()-t0)*1000, 1)})
        except Exception as e:
            msg = "%s: %s" % (type(e).__name__, e)
            traceback.print_exc()
            self._send(500, json.dumps({"error": msg}).encode())

if __name__ == "__main__":
    t0 = time.time()
    m.load()
    srv = ThreadingHTTPServer((HOST, PORT), H)
    print("musetalk render server on %s:%d (ready %.1fs)" % (HOST, PORT, time.time()-t0), flush=True)
    srv.serve_forever()
