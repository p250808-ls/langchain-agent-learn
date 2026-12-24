"""模擬 Claude 與 DeepSeek 的伺服器：固定回同一句話，不是真的 AI。

Claude 沒有關閉思考模式時，會像真的服務一樣先送出思考內容。
"""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        b = json.loads(self.rfile.read(int(self.headers["content-length"])))
        words = ["七天內", "可以", "退貨。"]
        st = b.get("stream")
        self.send_response(200)
        self.send_header(
            "content-type", "text/event-stream" if st else "application/json"
        )
        self.end_headers()
        th = (
            b.get("thinking", {}).get("type") != "disabled" and "/messages" in self.path
        )
        def w(s):
            self.wfile.write(s.encode())
            self.wfile.flush()

        if self.path.endswith("/messages"):
            u = {"input_tokens": 12, "output_tokens": 6}
            m = {
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": b["model"],
                "content": [],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": u,
            }
            if not st:
                m["content"] = (
                    [{"type": "thinking", "thinking": "想一下", "signature": "x"}]
                    if th
                    else []
                ) + [{"type": "text", "text": "".join(words)}]
                m["stop_reason"] = "end_turn"
                return w(json.dumps(m))
            def e(t, d):
                w(f"event: {t}\ndata: {json.dumps({'type': t, **d})}\n\n")

            e("message_start", {"message": m})
            i = 0
            if th:
                e(
                    "content_block_start",
                    {
                        "index": 0,
                        "content_block": {
                            "type": "thinking",
                            "thinking": "",
                            "signature": "",
                        },
                    },
                )
                e(
                    "content_block_delta",
                    {"index": 0, "delta": {"type": "thinking_delta", "thinking": "想"}},
                )
                e(
                    "content_block_delta",
                    {
                        "index": 0,
                        "delta": {"type": "signature_delta", "signature": "x"},
                    },
                )
                e("content_block_stop", {"index": 0})
                i = 1
            e(
                "content_block_start",
                {"index": i, "content_block": {"type": "text", "text": ""}},
            )
            for x in words:
                e(
                    "content_block_delta",
                    {"index": i, "delta": {"type": "text_delta", "text": x}},
                )
            e("content_block_stop", {"index": i})
            e(
                "message_delta",
                {
                    "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                    "usage": {"output_tokens": 6},
                },
            )
            e("message_stop", {})
        else:
            u = {"prompt_tokens": 12, "completion_tokens": 6, "total_tokens": 18}
            base = {"id": "c1", "created": 1, "model": b["model"]}
            if not st:
                return w(
                    json.dumps(
                        {
                            **base,
                            "object": "chat.completion",
                            "choices": [
                                {
                                    "index": 0,
                                    "message": {
                                        "role": "assistant",
                                        "content": "".join(words),
                                    },
                                    "finish_reason": "stop",
                                }
                            ],
                            "usage": u,
                        }
                    )
                )
            for x in words:
                w(
                    "data: "
                    + json.dumps(
                        {
                            **base,
                            "object": "chat.completion.chunk",
                            "choices": [
                                {
                                    "index": 0,
                                    "delta": {"role": "assistant", "content": x},
                                    "finish_reason": None,
                                }
                            ],
                        }
                    )
                    + "\n\n"
                )
            w(
                "data: "
                + json.dumps(
                    {
                        **base,
                        "object": "chat.completion.chunk",
                        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                    }
                )
                + "\n\ndata: [DONE]\n\n"
            )


def start():
    return ThreadingHTTPServer(("127.0.0.1", 0), H)
