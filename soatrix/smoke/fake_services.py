"""Pretend NVIDIA and GlitchTip for the smoke test. Records what it receives at GET /seen."""

import gzip
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SEEN: dict = {"models": [], "events": []}
LOCK = threading.Lock()


def chunk(delta: dict, finish: str | None = None) -> dict:
    return {
        "id": "chatcmpl-smoke",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "smoke",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }


def read_tool_path(body: dict) -> str | None:
    names = [t["function"]["name"] for t in body.get("tools", [])]
    text = json.dumps(body["messages"])
    if "Read" not in names or "SMOKE_FILE=" not in text:
        return None
    return text.split("SMOKE_FILE=", 1)[1].split("=END", 1)[0]


def answer(body: dict) -> tuple[dict, str]:
    tool_results = [m for m in body["messages"] if m["role"] == "tool"]
    if tool_results:
        found = "PINEAPPLE-42" in json.dumps(tool_results)
        return {"content": "The word is PINEAPPLE-42." if found else "The tool result was lost."}, "stop"
    path = read_tool_path(body)
    if path is None:
        return {"content": "Hello from the smoke test."}, "stop"
    call = {
        "index": 0,
        "id": "call_smoke1",
        "type": "function",
        "function": {"name": "Read", "arguments": json.dumps({"file_path": path})},
    }
    return {"tool_calls": [call]}, "tool_calls"


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args: object) -> None:
        return

    def reply(self, status: int, payload: object) -> None:
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        with LOCK:
            self.reply(200, SEEN if self.path == "/seen" else {"data": []})

    def do_POST(self) -> None:
        raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        if self.headers.get("Content-Encoding") == "gzip":
            raw = gzip.decompress(raw)
        if "/envelope/" in self.path or "/store/" in self.path:
            with LOCK:
                SEEN["events"].append(raw.decode("utf-8", "replace"))
            return self.reply(200, {"id": "0" * 32})
        body = json.loads(raw)
        with LOCK:
            SEEN["models"].append(body["model"])
            first = SEEN["models"].count(body["model"]) == 1
            saturated = sum("saturated-" in model for model in SEEN["models"])
        if "overloaded" in body["model"]:
            return self.reply(429, {"status": 429, "title": "Too Many Requests. Try again in 60s"})
        if "saturated-" in body["model"] and saturated <= 4:
            return self.reply(429, {"status": 429, "title": "Too Many Requests. Try again in 6s"})
        if "flaky" in body["model"] and first:
            return self.reply(429, {"status": 429, "title": "Too Many Requests"})
        if "broken" in body["model"]:
            return self.reply(500, {"error": {"message": "pretend outage", "type": "server_error"}})
        delta, finish = answer(body)
        usage = {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}
        if not body.get("stream"):
            message = {"role": "assistant", "content": None, **delta}
            return self.reply(
                200,
                {
                    "id": "chatcmpl-smoke",
                    "object": "chat.completion",
                    "created": 1,
                    "model": "smoke",
                    "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                    "usage": usage,
                },
            )
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        for item in (chunk({"role": "assistant", **delta}), {**chunk({}, finish), "usage": usage}):
            self.wfile.write(f"data: {json.dumps(item)}\n\n".encode())
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")
        self.close_connection = True


ThreadingHTTPServer(("0.0.0.0", 9000), Handler).serve_forever()
