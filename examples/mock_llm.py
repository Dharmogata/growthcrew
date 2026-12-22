"""An OpenAI-compatible server that plays an LLM, so everything runs without an API key.

It is scripted: it says nothing about how good a real model is. `--policy` picks how
badly it behaves:
  careful   follows the task
  sloppy    breaks a rule in about half of first drafts, usually fixes it when told
  stubborn  breaks a rule and never fixes it
"""

from __future__ import annotations

import argparse
import hashlib
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def pick(key: str, n: int) -> int:
    return int.from_bytes(hashlib.blake2b(key.encode(), digest_size=4).digest(), "big") % n


def writer(task: dict, fault: int | None) -> dict:
    facts = list(task["facts"])
    text = f"{task['angle']}. {' '.join(task['facts'].values())} {task['link']}"
    if fault == 0:
        text = "9 out of 10 learners are fluent in 30 days. " + text
    elif fault == 1:
        text = "Results guaranteed. " + text
    elif fault == 2:
        text = text.split("?utm_source")[0]
    elif fault == 3:
        facts = facts + ["award"]
    return {"text": text, "facts": facts}


def outreach(task: dict, fault: int | None) -> dict:
    c = task["creator"]
    if c["country"] == "KR":
        subject = "(광고) 함께 영상 만들어 보실래요?"
        body = (f"{c['name']}님 안녕하세요. {task['sender']}입니다. {c['topic']} 영상을 잘 봤습니다. "
                "수업을 직접 체험해 보시고 솔직한 후기를 나눠 주실 수 있을까요? 수신거부: 이 메일에 회신해 주세요.")
    else:
        subject = "A small collaboration idea"
        body = (f"Hi {c['name']}, this is {task['sender']}. I enjoy your work on {c['topic']}. Would you "
                "try a lesson and share an honest take? Reply 'unsubscribe' and I will not write again.")
    if fault == 0:
        body = body.replace("수신거부: 이 메일에 회신해 주세요.", "").split(" Reply 'unsub")[0]
    elif fault == 1:
        subject = subject.replace("(광고) ", "")
        body = body.replace(c["name"], "[name]")
    elif fault == 2:
        body += " We pay 5000 USD per post."
    elif fault == 3:
        body = body.replace(task["sender"], "our team")
    return {"subject": subject, "body": body}


def answer(messages: list[dict], policy: str) -> str:
    request = json.loads(messages[1]["content"])
    agent, task = request["agent"], request["task"]
    attempt = sum(m["role"] == "assistant" for m in messages)
    key = messages[1]["content"]
    if policy == "careful":
        bad = False
    elif policy == "stubborn":
        bad = agent in ("writer", "outreach")
    else:
        bad = pick(f"{key}:{attempt}", 100) < (50 if attempt == 0 else 15)
    fault = pick(key + "fault", 4) if bad else None
    if agent == "researcher":
        reply = {"themes": [
            {"theme": "Knows English, freezes when speaking", "evidence": ["n1", "n2"]},
            {"theme": "Interesting topics remove the fear", "evidence": ["n99" if bad else "n3"]}]}
    elif agent == "strategist":
        reply = {"angle": "You already know enough English to start talking",
                 "facts": ["trial", "refund"] if bad else ["trial", "topics"]}
    elif agent == "writer":
        reply = writer(task, fault)
    else:
        reply = outreach(task, fault)
    return json.dumps(reply, ensure_ascii=False)


def make_server(policy: str, port: int = 0) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            text = answer(body["messages"], policy)
            raw = json.dumps({
                "choices": [{"message": {"role": "assistant", "content": text}}],
                "usage": {"prompt_tokens": sum(len(m["content"]) for m in body["messages"]) // 4,
                          "completion_tokens": len(text) // 4}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--policy", choices=["careful", "sloppy", "stubborn"], default="sloppy")
    parser.add_argument("--port", type=int, default=8399)
    args = parser.parse_args()
    make_server(args.policy, args.port).serve_forever()
