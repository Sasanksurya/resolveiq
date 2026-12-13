"""A stand-in for Groq's chat API, for checking the production image without live calls.

The image runs its real Groq client (GROQ_BASE_URL points here); answers come from the
offline MockLLM. Used only by scripts/render_check.sh.
"""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from riq_pipeline.classify import second_opinion_schema
from riq_pipeline.draft import Draft
from riq_pipeline.mock_llm import MockLLM

PORT = 8765


def answer(messages: list[dict]) -> str:
    system, user = messages[0]["content"], messages[1]["content"]
    title = json.loads(system.rsplit("this JSON schema:\n", 1)[1]).get("title")
    schema = {"Draft": Draft, "SecondOpinion": second_opinion_schema()}.get(title)
    if schema is None:
        return "{}"
    context, _, complaint = user.partition("<complaint>")
    return MockLLM()._answer(complaint, schema, context.strip()).model_dump_json()


class Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        body = json.dumps({
            "id": "stub", "object": "chat.completion", "created": 0, "model": request["model"],
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": answer(request["messages"])}}],
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:
        print("stub call", flush=True)


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
