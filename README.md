# growthcrew

A small crew of AI agents that runs marketing campaigns: it reads audience notes, picks an angle, writes posts per channel and drafts creator outreach. A person approves, then it sends. Python standard library only.

I built it around one question: **what has to be true before you let AI agents write to real people under your brand?**

```
audience notes → researcher → strategist → writer (per channel) ─┐
                                         → outreach (per creator) ┴→ checks → person approves → webhook (n8n, Make, Zapier)
website form → lead scoring → HubSpot
```

## What it does

- **Agents have contracts.** Each one has a responsibility, required output fields and checks. A failed check goes back to the agent as a specific problem, up to three attempts, then to a person.
- **Rules are code, not prompts.** Numbers must come from a fact in the brand file. Links must go to your site with UTM tags. Absolute claims, unfilled placeholders and over-length posts are rejected.
- **Consent is checked twice**, when drafting and again when sending, because people opt out in between. For Korean recipients it requires recorded consent, the `(광고)` label, an opt-out line, and holds KakaoTalk and SMS from 21:00 to 08:00. This is a starting point, not legal advice.
- **Nothing is sent without a named approver.** Each item is claimed before sending, so two workers cannot send it twice. A failed delivery waits for a person instead of being retried blindly.
- **Crashed runs resume.** Finished steps are stored and not paid for again.
- **You can see which agent is weak.** `report` shows first-pass rate, escalations, tokens and cost per agent.
- **Experiments do not name a winner on noise.** `experiment` gives the interval, the p-value and the sample size still needed.

## Try it (no API key)

```bash
pip install -e ".[dev]"
python examples/mock_llm.py --policy sloppy &
export OPENAI_BASE_URL=http://127.0.0.1:8399 OPENAI_API_KEY=x

growthcrew contacts examples/contacts.json
growthcrew run --campaign spring-trial --goal "Get trial lessons"
growthcrew approve <item id> --by mina
growthcrew dispatch <run id> --webhook https://your-n8n/webhook/send
growthcrew report
```

For a real model, set `OPENAI_BASE_URL`, `OPENAI_API_KEY` and `--model` to any OpenAI-compatible endpoint that supports JSON mode.

## Measured results

**These use a scripted stand-in model, not a real LLM.** They show that the machinery works, not how well any model writes.

40 campaigns with a model scripted to break a rule in about half of its first drafts:

| Posts and outreach messages | |
| --- | --- |
| First drafts written | 280 |
| First drafts rejected by a check | 134 (48%) |
| Fixed by the agent and queued for approval | 133 |
| Handed to a person after three attempts | 1 |
| Creators skipped for opt-out or missing consent | 80 |

Every number on this page is reproduced by `python examples/make_figures.py`, which also
draws the figures below; CI fails if a fresh run does not match what is committed
([`docs/figures/stats.json`](docs/figures/stats.json)).

![Attempts needed per agent before its checks passed](docs/figures/attempts.svg)

![Problems the checks found in agent drafts](docs/figures/problems.svg)

Read these as a test of the machinery, not of variety. The stand-in model decides
whether to misbehave from the task text, and the outreach and research tasks are the
same in every campaign. So the 160 outreach drafts are 4 distinct drafts repeated 40
times (2 always fail for the same reason), and the researcher fails its first try in
all 40 campaigns. Only the writer's tasks change between campaigns.

**How good are the claim checks?** On 30 hand-labelled lines of copy (`examples/copy_corpus.json`) they catch **12 of 18** bad lines, with **2 false alarms** on 12 good ones. They miss claims with no digits or trigger words ("Nine out of ten learners become fluent", an invented testimonial, "taught only by Harvard professors"). That is why approval by a person is required and not optional. I wrote both the rules and the lines, so treat this as a list of known gaps, not a benchmark.

![Claim-check verdicts on hand-labelled copy](docs/figures/claim_checks.svg)

**A/B check.** 5% against 7% conversion with 400 visitors each is not a result (p = 0.23, about 2,210 per arm needed). The same rates with 4,000 each are (p = 0.0002).

![Confidence interval of an A/B difference against sample size](docs/figures/ab_test.svg)

## n8n

`growthcrew serve --webhook <url>` exposes an HTTP API protected by `GROWTHCREW_TOKEN`. Two workflows are in `n8n/`: a weekly campaign that asks for review in Slack, and lead intake that alerts sales about hot leads. They need `GROWTHCREW_URL`, `GROWTHCREW_TOKEN` and `SLACK_WEBHOOK_URL`.

**Run in n8n 2.50.17** (npm install on Node 24, local Slack stand-in, stand-in model):

| Workflow | What happened |
| --- | --- |
| weekly campaign | "Run now" → `POST /runs` drafted 7 items → Slack got "7 drafts to review, 0 need a human" |
| lead intake | a trial request with pricing visits and a 30-day deadline scored 80 (hot) and reached Slack with its reasons; a bare sign-up scored 0 (nurture) and did not |

Running them found two problems the structure test could not:

- **n8n 2.x blocks `$env` in expressions by default.** Start n8n with
  `N8N_BLOCK_ENV_ACCESS_IN_NODE=false`, or move the URL and token into an n8n credential.
- **A Webhook node needs a `webhookId`.** Without one the workflow published but its
  production URL returned 404. Exports from the n8n editor include it; the hand-written
  file did not.

The weekly workflow also gained a manual "Run now" trigger next to the Monday schedule, so it can be run on demand and from the CLI (`n8n execute` needs a manual trigger).

## Not verified yet

- n8n was run on one machine against local stand-ins for Slack and the model, not a real Slack workspace.
- HubSpot sync is tested against a local stub, not a live account. It expects two custom contact properties, `growthcrew_score` and `growthcrew_tier`.
- No run with a real LLM is reported here.

The brand and all people in `examples/` are fictional.

MIT licence.
