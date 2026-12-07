import os, json, time, traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs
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
            self._send(200, json.dumps({
                "ok": True, "avatar_id": getattr(m, "AVATAR_ID", None),
                "load_sec": m._st.get("load_sec"),
                "frames": len(m._st.get("frames", [])), "fps": getattr(m, "FPS", 25),
                "api": 2, "caps": ["start_frame", "audio_offset_ms"]}).encode())
        else:
            self._send(404, b"{}")
    def do_POST(self):
        u = urlparse(self.path)
        if u.path != "/render":
            self._send(404, b"{}"); return
        # Consume the body before validation so HTTP/1.1 keep-alive never
        # leaves unread request bytes after a 400 response.
        n = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(n)
        q = parse_qs(u.query)
        try:
            start_frame = int(q.get("start_frame", ["0"])[0] or 0)
            audio_offset_ms = int(q.get("audio_offset_ms", ["0"])[0] or 0)
            if self.headers.get("X-Render-Start-Frame") is not None:
                start_frame = int(self.headers["X-Render-Start-Frame"])
            if self.headers.get("X-Render-Audio-Offset-Ms") is not None:
                audio_offset_ms = int(self.headers["X-Render-Audio-Offset-Ms"])
        except (TypeError, ValueError):
            self._send(400, json.dumps({
                "error": "start_frame/audio_offset_ms must be integers"}).encode())
            return
        if start_frame < 0 or audio_offset_ms < 0 or audio_offset_ms % 20 or audio_offset_ms > 4000:
            self._send(400, json.dumps({
                "error": "start_frame>=0; audio_offset_ms in [0,4000] and multiple of 20"}).encode())
            return
        try:
            t0 = time.time()
            mp4, stat = m.make_avatar_video(body, start_frame=start_frame,
                                            audio_offset_ms=audio_offset_ms)
            self._send(200, mp4, "video/mp4", {
                "X-Gen-Ms": stat["gen_ms"], "X-Audio-Sec": stat["audio_sec"],
                "X-Frames": stat["frames"],
                "X-Start-Frame": start_frame,
                "X-Audio-Offset-Ms": audio_offset_ms,
                "X-Total-Ms": round((time.time()-t0)*1000, 1)})
        except m.InputError as e:
            self._send(400, json.dumps({"error": str(e)}).encode())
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
