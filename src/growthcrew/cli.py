from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .brand import Brand
from .campaign import Campaign
from .integrations import HubSpot, webhook_sender
from .llm import ChatClient
from .report import crew, experiment
from .server import make_server
from .store import Store


def _json(path: str):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _campaign(args) -> Campaign:
    return Campaign(Store(args.db), ChatClient(args.model, args.base_url), Brand.load(args.brand))


def _show(store: Store, run_id: str) -> None:
    for i in store.all("SELECT * FROM items WHERE run_id=? ORDER BY id", run_id):
        print(f"{i['status']:9} {i['id']}" + (f"  ({i['note']})" if i["note"] else ""))
    for s in store.all("SELECT * FROM steps WHERE run_id=? AND status='needs_human'", run_id):
        print(f"HUMAN     {run_id}:{s['name']}  ({s['error']})")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="growthcrew")
    parser.add_argument("--db", default="growthcrew.db")
    parser.add_argument("--model", default=os.environ.get("GROWTHCREW_MODEL", "gpt-4o-mini"))
    parser.add_argument("--base-url", default=os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1"))
    parser.add_argument("--brand", default="examples/brand.json")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("contacts", help="load contacts from a JSON file")
    p.add_argument("file")
    p = sub.add_parser("run", help="start a campaign, or continue one with --resume")
    p.add_argument("--campaign", default="")
    p.add_argument("--goal", default="")
    p.add_argument("--notes", default="examples/notes.json")
    p.add_argument("--channels", default="instagram,linkedin,x")
    p.add_argument("--resume", metavar="RUN_ID")
    p = sub.add_parser("show")
    p.add_argument("run_id")
    for name in ("approve", "reject"):
        p = sub.add_parser(name)
        p.add_argument("items", nargs="+")
        p.add_argument("--by", required=True)
    p = sub.add_parser("dispatch", help="send approved items to a webhook")
    p.add_argument("run_id")
    p.add_argument("--webhook", required=True)
    p = sub.add_parser("report", help="per-agent quality and cost")
    p.add_argument("--price-in", type=float, default=0, help="USD per 1M prompt tokens")
    p.add_argument("--price-out", type=float, default=0, help="USD per 1M completion tokens")
    p = sub.add_parser("experiment", help="A/B result: conversions and visitors for A, then B")
    p.add_argument("counts", type=int, nargs=4, metavar=("CONV_A", "N_A", "CONV_B", "N_B"))
    sub.add_parser("hubspot-setup", help="create the custom contact properties (HUBSPOT_TOKEN)")
    sub.add_parser("hubspot-sync", help="push scored leads (HUBSPOT_TOKEN)")
    p = sub.add_parser("serve", help="HTTP API for n8n (GROWTHCREW_TOKEN)")
    p.add_argument("--port", type=int, default=8080)
    p.add_argument("--notes", default="examples/notes.json")
    p.add_argument("--webhook", required=True)
    args = parser.parse_args(argv)

    if args.command == "experiment":
        r = experiment(*args.counts)
        print(f"A {r['rate_a']:.2%}  B {r['rate_b']:.2%}  diff {r['diff']:+.2%} "
              f"[{r['ci'][0]:+.2%}, {r['ci'][1]:+.2%}]  p={r['p']:.4f}")
        if r["significant"]:
            print("significant: B is " + ("better" if r["diff"] > 0 else "worse"))
            return 0
        need = f"; an effect this size needs about {r['needed_per_arm']:,} visitors per arm" \
            if r["needed_per_arm"] else ""
        print(f"not significant: no winner{need}")
        return 1

    store = Store(args.db)
    if args.command == "contacts":
        rows = _json(args.file)
        store.add_contacts(rows)
        print(f"{len(rows)} contacts loaded")
    elif args.command == "run":
        campaign = _campaign(args)
        run_id = args.resume or campaign.create(args.campaign, args.goal)
        status = campaign.run(run_id, _json(args.notes), args.channels.split(","))
        print(f"run {run_id}: {status}")
        _show(store, run_id)
    elif args.command == "show":
        _show(store, args.run_id)
    elif args.command in ("approve", "reject"):
        campaign = _campaign(args)
        done = [campaign.decide(i, args.command == "approve", args.by) for i in args.items]
        print(f"{sum(done)} of {len(done)} updated")
        return 0 if all(done) else 1
    elif args.command == "dispatch":
        counts = _campaign(args).dispatch(args.run_id, webhook_sender(args.webhook))
        print("  ".join(f"{k} {v}" for k, v in counts.items()))
        return 1 if counts["failed"] else 0
    elif args.command == "report":
        print(f"{'agent':<11}{'tasks':>6}{'calls':>7}{'first pass':>12}{'escalated':>11}"
              f"{'tokens':>9}{'cost $':>9}  most common problem")
        for r in crew(store, args.price_in, args.price_out):
            print(f"{r['agent']:<11}{r['tasks']:>6}{r['calls']:>7}{r['first_pass']:>12.0%}"
                  f"{r['escalated']:>11}{r['tokens']:>9}{r['cost']:>9.4f}  {r['top_problem']}")
    elif args.command == "hubspot-setup":
        for line in HubSpot(os.environ["HUBSPOT_TOKEN"]).setup():
            print(line)
    elif args.command == "hubspot-sync":
        print(f"{HubSpot(os.environ['HUBSPOT_TOKEN']).sync(store)} leads synced")
    elif args.command == "serve":
        server = make_server(_campaign(args), _json(args.notes), webhook_sender(args.webhook),
                             os.environ.get("GROWTHCREW_TOKEN", ""), port=args.port)
        print(f"listening on http://127.0.0.1:{args.port}", flush=True)
        server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
