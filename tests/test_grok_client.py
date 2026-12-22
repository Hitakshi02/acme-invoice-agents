"""The real client against a local server that speaks the Responses API format."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from pydantic import BaseModel

from acme_invoices.config import Settings
from acme_invoices.llm import GrokModel, ModelError, Tool


class Answer(BaseModel):
    stock: int


LOOKUP = Tool(
    "lookup",
    "Look up stock.",
    {"type": "object", "properties": {"item": {"type": "string"}}, "required": ["item"]},
    lambda item: {"item": item, "stock": 15},
)


def message(text):
    content = [{"type": "output_text", "text": text, "annotations": []}]
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "status": "completed",
        "content": content,
    }


def tool_call(arguments):
    return {
        "id": "fc_1",
        "type": "function_call",
        "call_id": "call_1",
        "name": "lookup",
        "arguments": arguments,
        "status": "completed",
    }


@pytest.fixture
def server():
    class Handler(BaseHTTPRequestHandler):
        replies: list = []
        requests: list = []

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            self.requests.append(json.loads(body))
            reply = self.replies.pop(0)
            status, output = reply if isinstance(reply, tuple) else (200, reply)
            data = (
                {
                    "id": "resp_1",
                    "object": "response",
                    "created_at": 0,
                    "model": "test",
                    "status": "completed",
                    "output": [output],
                    "parallel_tool_calls": True,
                    "tool_choice": "auto",
                    "tools": [],
                    "usage": {
                        "input_tokens": 5,
                        "output_tokens": 5,
                        "total_tokens": 10,
                        "input_tokens_details": {"cached_tokens": 0},
                        "output_tokens_details": {"reasoning_tokens": 0},
                    },
                }
                if status == 200
                else {"error": {"message": output}}
            )
            payload = json.dumps(data).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    Handler.replies, Handler.requests = [], []
    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    Handler.url = f"http://127.0.0.1:{httpd.server_port}/v1"
    yield Handler
    httpd.shutdown()
    httpd.server_close()


def client(server):
    return GrokModel(Settings(api_key="test", base_url=server.url, timeout_seconds=5))


def test_tool_call_then_answer(server):
    server.replies += [tool_call('{"item": "WidgetA"}'), message('{"stock": 15}')]
    model, seen = client(server), []
    answer = model.ask(
        "Check", "WidgetA?", Answer, [LOOKUP], on_tool=lambda *call: seen.append(call)
    )
    assert answer.stock == 15
    assert seen == [("lookup", {"item": "WidgetA"}, {"item": "WidgetA", "stock": 15})]
    assert (model.usage.calls, model.usage.tokens) == (2, 20)
    first, second = server.requests
    assert first["text"]["format"]["schema"]["properties"]["stock"]["type"] == "integer"
    assert json.loads(second["input"][-1]["output"])["stock"] == 15


def test_bad_tool_arguments_go_back_to_the_model(server):
    server.replies += [tool_call('{"wrong": 1}'), message('{"stock": 0}')]
    client(server).ask("Check", "?", Answer, [LOOKUP])
    assert "error" in json.loads(server.requests[1]["input"][-1]["output"])


def test_answer_that_breaks_the_schema_is_repaired_once(server):
    server.replies += [message('{"stock": "many"}'), message('{"stock": 3}')]
    assert client(server).ask("Check", "?", Answer).stock == 3
    server.replies += [message("no"), message("still no")]
    with pytest.raises(ModelError, match="schema"):
        client(server).ask("Check", "?", Answer)


def test_tool_loop_is_bounded(server):
    server.replies += [tool_call('{"item": "WidgetA"}')] * 20
    with pytest.raises(ModelError, match="limit"):
        client(server).ask("Check", "?", Answer, [LOOKUP])
    assert len(server.requests) == 9


def test_api_errors_become_model_errors(server):
    server.replies.append((401, "bad key"))
    with pytest.raises(ModelError, match="bad key"):
        client(server).ask("Check", "?", Answer)
