"""Small HTTP API so n8n, Make or Zapier can drive the crew.

POST /runs {campaign, goal, channels}   start a campaign and draft everything
GET  /runs/<id>                         status and items
POST /items/<id>/decision {approve, by} a person's decision
POST /runs/<id>/dispatch                send what was approved
POST /leads {email, ...}                score and store a lead
"""

from __future__ import annotations

import hmac
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote

from .campaign import Campaign
from .leads import intake

MAX_BODY = 256 * 1024


def make_server(campaign: Campaign, notes: list[dict], send, token: str,
                host: str = "127.0.0.1", port: int = 8080) -> ThreadingHTTPServer:
    if not token:
        raise ValueError("set a token: the API can send messages to real people")
    store, lock = campaign.store, threading.Lock()

    def view(run_id: str) -> dict:
        run = store.one("SELECT * FROM runs WHERE id=?", run_id)
        if not run:
            raise LookupError("no such run")
        items = store.all("SELECT id,kind,target,payload,status,note FROM items WHERE run_id=? "
                          "ORDER BY id", run_id)
        stuck = store.all("SELECT name,error FROM steps WHERE run_id=? AND status='needs_human'", run_id)
        return {**run, "items": [{**i, "payload": json.loads(i["payload"])} for i in items],
                "needs_human": stuck}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, code: int, body: dict) -> None:
            raw = json.dumps(body, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def handle_request(self, method: str) -> None:
            sent = self.headers.get("Authorization", "").encode()
            if not hmac.compare_digest(sent, f"Bearer {token}".encode()):
                return self.reply(401, {"error": "bad token"})
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if length > MAX_BODY:
                    return self.reply(413, {"error": "body too large"})
                body = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("body must be a JSON object")
                with lock:
                    code, result = self.route(method, unquote(self.path).strip("/").split("/"), body)
                self.reply(code, result)
            except LookupError as error:
                self.reply(404, {"error": str(error)})
            except (ValueError, TypeError) as error:
                self.reply(400, {"error": str(error)})

        def route(self, method: str, path: list[str], body: dict) -> tuple[int, dict]:
            match method, path:
                case "POST", ["runs"]:
                    if not body.get("goal"):
                        raise ValueError("goal is required")
                    run_id = campaign.create(str(body.get("campaign", "")), str(body["goal"]))
                    campaign.run(run_id, notes, body.get("channels") or ["instagram", "linkedin"])
                    return 201, view(run_id)
                case "GET", ["runs", run_id]:
                    return 200, view(run_id)
                case "POST", ["runs", run_id, "dispatch"]:
                    view(run_id)
                    return 200, campaign.dispatch(run_id, send)
                case "POST", ["items", item_id, "decision"]:
                    if not isinstance(body.get("approve"), bool):
                        raise ValueError("approve must be true or false")
                    if not campaign.decide(item_id, body["approve"], str(body.get("by", ""))):
                        raise LookupError("no pending item with that id")
                    return 200, {"id": item_id, "approved": body["approve"]}
                case "POST", ["leads"]:
                    return 200, intake(store, body)
            raise LookupError("no such endpoint")

        def do_GET(self):
            self.handle_request("GET")

        def do_POST(self):
            self.handle_request("POST")

    return ThreadingHTTPServer((host, port), Handler)
