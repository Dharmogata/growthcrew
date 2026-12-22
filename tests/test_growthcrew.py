import json
import threading
import urllib.error
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import mock_llm
import pytest
from corpus_eval import evaluate

from growthcrew import guardrails, server
from growthcrew.brand import Brand
from growthcrew.campaign import Campaign
from growthcrew.integrations import HubSpot, webhook_sender
from growthcrew.leads import intake
from growthcrew.llm import ChatClient, LLMError
from growthcrew.report import crew, experiment
from growthcrew.store import Store

EXAMPLES = Path(__file__).parent.parent / "examples"
BRAND = Brand.load(EXAMPLES / "brand.json")
NOTES = json.loads((EXAMPLES / "notes.json").read_text(encoding="utf-8"))
CONTACTS = json.loads((EXAMPLES / "contacts.json").read_text(encoding="utf-8"))
DAY = datetime(2026, 3, 4, 3, 0, tzinfo=timezone.utc)      # 12:00 in Seoul
NIGHT = datetime(2026, 3, 4, 14, 0, tzinfo=timezone.utc)   # 23:00 in Seoul
CHANNELS = ["instagram", "linkedin", "x"]


@contextmanager
def serving(httpd):
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}"
    finally:
        httpd.shutdown()
        httpd.server_close()


@contextmanager
def crewed(policy="careful", db=":memory:"):
    with serving(mock_llm.make_server(policy)) as url:
        store = Store(str(db))
        store.add_contacts(CONTACTS)
        yield Campaign(store, ChatClient("mock", url, "k", backoff=0), BRAND)


@contextmanager
def recorder(status=200):
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((self.path, dict(self.headers), body))
            self.send_response(status)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

    with serving(ThreadingHTTPServer(("127.0.0.1", 0), Handler)) as url:
        yield url, seen


def start(campaign, name="spring"):
    run_id = campaign.create(name, "Get trial lessons")
    return run_id, campaign.run(run_id, NOTES, CHANNELS, DAY)


def statuses(campaign, run_id):
    return {i["target"]: i["status"] for i in
            campaign.store.all("SELECT * FROM items WHERE run_id=?", run_id)}


def approve_all(campaign, run_id):
    for i in campaign.store.all("SELECT id FROM items WHERE run_id=? AND status='pending'", run_id):
        assert campaign.decide(i["id"], True, "mina")


# -- workflow ---------------------------------------------------------------
def test_run_drafts_everything_and_sends_nothing():
    with crewed() as c:
        run_id, status = start(c)
        assert status == "awaiting_approval"
        got = statuses(c, run_id)
        assert {got[ch] for ch in CHANNELS} == {"pending"}
        assert got["haneul@creators.example"] == "blocked"  # KR without consent
        assert got["ben@creators.example"] == "blocked"     # opted out
        assert c.dispatch(run_id, lambda item: pytest.fail("sent without approval"), DAY)["sent"] == 0


def test_sloppy_agents_never_queue_a_detectable_problem():
    with crewed("sloppy") as c:
        for n in range(15):
            start(c, f"wave-{n}")
        for i in c.store.all("SELECT i.*, r.campaign FROM items i JOIN runs r ON r.id=i.run_id "
                             "WHERE i.status='pending'"):
            p = json.loads(i["payload"])
            if i["kind"] == "post":
                assert guardrails.copy(p["text"], p["facts"], i["target"], BRAND, i["campaign"]) == []
            else:
                contact = c.store.contact(i["target"])
                assert guardrails.outreach(p["subject"], p["body"], contact, BRAND) == []
        assert any(r["first_pass"] < 1 for r in crew(c.store))


def test_stubborn_agent_escalates_after_three_attempts():
    with crewed("stubborn") as c:
        run_id, _ = start(c)
        assert "pending" not in statuses(c, run_id).values()
        assert c.store.one("SELECT COUNT(*) n FROM steps WHERE status='needs_human'")["n"] == 7
        assert c.store.one("SELECT MAX(attempt) n FROM calls")["n"] == 3


def test_crashed_run_resumes_without_paying_twice(tmp_path):
    db = tmp_path / "g.db"
    with crewed(db=db) as c:
        run_id = c.create("spring", "goal")
        real, calls = c.client.complete, []

        def dies(messages):
            if len(calls) == 3:
                raise LLMError("connection lost")
            calls.append(1)
            return real(messages)

        c.client.complete = dies
        with pytest.raises(LLMError):
            c.run(run_id, NOTES, CHANNELS, DAY)
    with crewed(db=db) as c:
        assert c.run(run_id, NOTES, CHANNELS, DAY) == "awaiting_approval"
        rows = c.store.all("SELECT step, COUNT(*) n FROM calls GROUP BY step")
        assert len(rows) == 9 and {r["n"] for r in rows} == {1}


def test_malformed_model_output_is_a_problem_not_a_crash():
    with crewed() as c:
        real = c.client.complete
        bad = iter(['nonsense', '[1]', '{"themes": ["x"]}'])
        c.client.complete = lambda m: real(m).__class__(next(bad), 1, 1, 1.0)
        run_id = c.create("spring", "goal")
        assert c.run(run_id, NOTES, CHANNELS, DAY) == "needs_human"


# -- sending ----------------------------------------------------------------
def test_dispatch_sends_each_item_once_with_a_key():
    with crewed() as c, recorder() as (url, seen):
        run_id, _ = start(c)
        approve_all(c, run_id)
        first = c.dispatch(run_id, webhook_sender(url + "/hook"), DAY)
        second = c.dispatch(run_id, webhook_sender(url + "/hook"), DAY)
        assert first["sent"] == 7 and second["sent"] == 0
        keys = [h["Idempotency-Key"] for _, h, _ in seen]
        assert len(keys) == len(set(keys)) == 7


def test_two_workers_do_not_send_the_same_item(tmp_path):
    with crewed(db=tmp_path / "g.db") as c:
        run_id, _ = start(c)
        approve_all(c, run_id)
        sent, gate = [], threading.Barrier(4)

        def work():
            worker = Campaign(Store(str(tmp_path / "g.db")), c.client, BRAND)
            gate.wait()
            worker.dispatch(run_id, lambda i: sent.append(i["idempotency_key"]), DAY)

        threads = [threading.Thread(target=work) for _ in range(4)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        assert len(sent) == len(set(sent)) == 7


def test_opt_out_after_approval_is_respected():
    with crewed() as c:
        run_id, _ = start(c)
        approve_all(c, run_id)
        c.store.execute("UPDATE contacts SET opted_out=1 WHERE email='ava@creators.example'")
        sent = []
        c.dispatch(run_id, lambda i: sent.append(i["target"]), DAY)
        assert "ava@creators.example" not in sent
        assert statuses(c, run_id)["ava@creators.example"] == "blocked"


def test_kakao_waits_for_morning():
    with crewed() as c:
        run_id, _ = start(c)
        approve_all(c, run_id)
        assert c.dispatch(run_id, lambda i: None, NIGHT)["deferred"] == 1
        assert c.dispatch(run_id, lambda i: None, NIGHT + timedelta(hours=10))["sent"] == 1


def test_failed_delivery_is_not_retried_blindly():
    with crewed() as c, recorder(500) as (url, seen):
        run_id, _ = start(c)
        approve_all(c, run_id)
        assert c.dispatch(run_id, webhook_sender(url), DAY)["failed"] == 7
        assert c.dispatch(run_id, webhook_sender(url), DAY)["failed"] == 0


def test_cooldown_blocks_a_second_campaign():
    with crewed() as c:
        run_id, _ = start(c)
        approve_all(c, run_id)
        c.dispatch(run_id, lambda i: None, DAY)
        again = c.create("summer", "goal")
        c.run(again, NOTES, CHANNELS, DAY + timedelta(days=3))
        assert statuses(c, again)["ava@creators.example"] == "blocked"


def test_reimporting_contacts_keeps_an_opt_out():
    with crewed() as c:
        c.store.execute("UPDATE contacts SET opted_out=1 WHERE email='ava@creators.example'")
        c.store.add_contacts(CONTACTS)
        assert c.store.contact("ava@creators.example")["opted_out"] == 1


# -- guardrails ---------------------------------------------------------------
LINK = "https://lantern-english.example/start?utm_source=x&utm_medium=social&utm_campaign=spring"


@pytest.mark.parametrize("text,cites,expect", [
    (f"First lesson free, 25 minutes {LINK}", ["trial"], None),
    (f"First lesson free, 25 minutes {LINK}", [], "numbers not backed"),
    (f"９ of us {LINK}", [], "numbers not backed"),
    (f"Results guaranteed {LINK}", [], "absolute claim"),
    (f"Hi {{{{name}}}} {LINK}", [], "placeholder"),
    ("Come and talk", [], "no tracked link"),
    ("See https://evil.example/?utm_source=x&utm_medium=y&utm_campaign=spring", [], "link leaves"),
    ("See https://lantern-english.example.evil.example/", [], "link leaves"),
    ("See https://lantern-english.example/start", [], "missing utm_source"),
    ("a" * 300 + " " + LINK, [], "limit is 280"),
])
def test_copy_checks(text, cites, expect):
    problems = guardrails.copy(text, cites, "x", BRAND, "spring")
    assert (problems == []) if expect is None else any(expect in p for p in problems)


def test_claim_corpus_matches_the_readme():
    r = evaluate()
    assert (r["caught"], r["bad"], len(r["false_alarms"]), r["good"]) == (12, 18, 2, 12)


# -- leads and CRM ------------------------------------------------------------
def test_lead_scoring_explains_itself_and_deduplicates():
    store = Store()
    first = intake(store, {"email": "A@b.example", "action": "trial", "pricing_views": "2"})
    assert (first["score"], first["tier"]) == (60, "hot") and len(first["reasons"]) == 2
    intake(store, {"email": "a@b.example"})
    assert store.all("SELECT email, tier FROM leads") == [{"email": "a@b.example", "tier": "nurture"}]
    with pytest.raises(ValueError):
        intake(store, {"email": "nope"})


def test_hubspot_sync_batches_and_only_sends_changes():
    store = Store()
    for n in range(130):
        intake(store, {"email": f"u{n}@b.example"})
    with recorder() as (url, seen):
        hub = HubSpot("t", url)
        assert hub.sync(store) == 130 and hub.sync(store) == 0
        assert [len(b["inputs"]) for _, _, b in seen] == [100, 30]
        assert seen[0][0] == "/crm/v3/objects/contacts/batch/upsert"


def test_hubspot_setup_creates_properties_and_tolerates_existing_ones():
    with recorder() as (url, seen):
        assert HubSpot("t", url).setup() == ["created growthcrew_score", "created growthcrew_tier"]
        assert {p for p, _, _ in seen} == {"/crm/v3/properties/contacts"}
        assert seen[0][1]["Authorization"] == "Bearer t"
    with recorder(409) as (url, _):
        assert HubSpot("t", url).setup()[0].startswith("exists")
    with recorder(403) as (url, _), pytest.raises(urllib.error.HTTPError):
        HubSpot("t", url).setup()


# -- experiments ----------------------------------------------------------------
def test_experiment_refuses_to_name_a_winner_on_noise():
    small = experiment(20, 400, 28, 400)
    assert not small["significant"] and small["needed_per_arm"] > 400
    assert experiment(200, 4000, 280, 4000)["significant"]
    assert experiment(0, 10, 0, 10)["p"] == 1.0


# -- HTTP API -------------------------------------------------------------------
def call(url, body=None, token="secret"):
    request = urllib.request.Request(url, data=None if body is None else json.dumps(body).encode(),
                                     headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(request) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)


def test_api_from_run_to_dispatch():
    sent = []
    with crewed() as c, serving(server.make_server(c, NOTES, sent.append, "secret", port=0)) as url:
        assert call(url + "/runs", {}, token="wrong")[0] == 401
        assert call(url + "/runs", {"campaign": "BAD NAME", "goal": "g"})[0] == 400
        assert call(url + "/runs/nope")[0] == 404
        code, run = call(url + "/runs", {"campaign": "spring", "goal": "g", "channels": ["x"]})
        assert code == 201
        item = next(i["id"] for i in run["items"] if i["kind"] == "post")
        assert call(f"{url}/items/{item}/decision", {"approve": "yes", "by": "m"})[0] == 400
        assert call(f"{url}/items/{item}/decision", {"approve": True, "by": ""})[0] == 400
        assert call(f"{url}/items/{item}/decision", {"approve": True, "by": "mina"})[0] == 200
        assert call(f"{url}/items/{item}/decision", {"approve": False, "by": "mina"})[0] == 404
        assert call(f"{url}/runs/{run['id']}/dispatch", {})[1]["sent"] == 1
        assert [i["target"] for i in sent] == ["x"]
        assert call(url + "/leads", {"email": "a@b.example", "action": "trial"})[1]["tier"] == "warm"


def test_api_refuses_to_start_without_a_token():
    with crewed() as c, pytest.raises(ValueError):
        server.make_server(c, NOTES, print, "")


# -- n8n files --------------------------------------------------------------------
@pytest.mark.parametrize("path", sorted((EXAMPLES.parent / "n8n").glob("*.json")), ids=lambda p: p.stem)
def test_n8n_files_are_wired_and_call_real_endpoints(path):
    """Structure only: this does not run n8n."""
    flow = json.loads(path.read_text(encoding="utf-8"))
    names = {n["name"] for n in flow["nodes"]}
    for source, out in flow["connections"].items():
        assert source in names
        assert all(t["node"] in names for branch in out["main"] for t in branch)
    urls = [n["parameters"]["url"] for n in flow["nodes"] if n["type"].endswith("httpRequest")]
    assert {u.split("}}")[1] for u in urls if "GROWTHCREW_URL" in u} <= {"/runs", "/leads"}
    assert "Bearer {{" in path.read_text() and "xoxb" not in path.read_text()
    # n8n registers a production webhook URL only for nodes that carry a webhookId
    assert all(n.get("webhookId") for n in flow["nodes"] if n["type"].endswith(".webhook"))
