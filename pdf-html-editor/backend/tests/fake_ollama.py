"""A fake Ollama server for tests (see conftest.py for the modes). Standalone: python tests/fake_ollama.py [port] [mode]"""
from __future__ import annotations

import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

class _Fake:
    mode = "good"
    requests: list[dict] = []


FAKE = _Fake()


def good_answer(user: str) -> str:
    out = []
    for line in user.splitlines():
        m = re.match(r"T\d+ .*?: (.*)$", line)
        if m:
            out.append(f"<p>{m.group(1)}</p>")
        m = re.match(r"PICTURE (\S+)", line)
        if m:
            out.append(f'<img data-ref="{m.group(1)}">')
    return "".join(out) or "<p></p>"


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path == "/api/tags":
            self._json({"models": [{"name": "fake:1b"}, {"name": "qwen3:8b"}]})
        else:
            self.send_error(404)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        FAKE.requests.append(body)
        user = body["messages"][-1]["content"]
        text, reason = good_answer(user), "stop"
        if FAKE.mode == "invented":
            text += "<p>Approved by the regional director on Friday</p>"
        elif FAKE.mode == "dropped":
            text = text[: max(10, len(text) // 5)].rsplit("<", 1)[0]
        elif FAKE.mode == "truncated":
            text, reason = text[: len(text) // 2], "length"
        elif FAKE.mode == "garbage":
            text = "Sure! Here is the HTML you asked for."
        self.send_response(200)
        self.send_header("content-type", "application/x-ndjson")
        self.end_headers()
        chunks = [text[i:i + 12] for i in range(0, len(text), 12)]
        try:
            for c in chunks:
                self.wfile.write((json.dumps({"message": {"content": c}, "done": False}) + "\n").encode())
                self.wfile.flush()
                if FAKE.mode == "slow":
                    time.sleep(0.2)
            self.wfile.write((json.dumps({"done": True, "done_reason": reason, "prompt_eval_count": len(user) // 3,
                                          "eval_count": len(chunks), "load_duration": 0}) + "\n").encode())
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def _json(self, obj):
        raw = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def serve(port: int = 0) -> ThreadingHTTPServer:
    srv = ThreadingHTTPServer(("127.0.0.1", port), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


if __name__ == "__main__":
    import sys
    FAKE.mode = sys.argv[2] if len(sys.argv) > 2 else "slow"
    s = serve(int(sys.argv[1]) if len(sys.argv) > 1 else 11999)
    print(f"fake ollama on http://127.0.0.1:{s.server_address[1]} mode={FAKE.mode}", flush=True)
    while True:
        time.sleep(3600)