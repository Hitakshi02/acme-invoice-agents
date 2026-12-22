# Acme invoice agents

A multi-agent prototype that reads vendor invoices, checks them, decides whether to pay, and explains every decision. It answers the [Galatiq invoice processing case](https://github.com/galatiq-ai/galatiq-case-invoices).

![The inbox shows three invoices waiting for a person](docs/inbox.png)

On the 20 sample files it pays 6 invoices ($26,325.00), holds 3 for a person, and rejects 11. Two of the rejections are second copies of an invoice it had already seen.

## Run it

You need Python 3.11 or newer.

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e ".[dev]"

python main.py --invoice_path=data/invoices/invoice_1001.txt   # one invoice
python main.py --batch data/invoices --reset                   # every sample
streamlit run app.py                                           # the review app
```

Payments are remembered, so running the same invoice twice rejects the second as a duplicate. Add `--reset` to start over. Add `--json` for structured output.

**With Grok:** copy `.env.example` to `.env` and add your `XAI_API_KEY`. **Without a key:** it runs in offline mode, where fixed rules decide and no AI is used. The command line, the app and each saved result say which mode ran.

## What this does for Acme

| Acme's problem | What the system does |
| --- | --- |
| 30% error rate | Recomputes every total and adds up quantities across lines. It finds a $110 error on INV-1007 and a $50 error on INV-1013. |
| 5-day delays | Clean invoices are paid without waiting. People see only the ones that need judgement, with the open question stated. |
| $2M a year in losses | No invoice is paid twice, and an invoice that breaks a hard rule cannot be paid by the model or by a reviewer in the app. |
| Frustrated staff and vendors | Every decision has a plain reason, and a rejected invoice comes with a draft reply to the vendor. |

These are results on the sample data. How much money and time it saves needs a trial on Acme's real invoices.

## How it works

```mermaid
flowchart LR
    F[Invoice file] --> I[Ingestion agent]
    I -->|problems found| I
    I --> V[Validation agent]
    V --> A[Approval agent]
    A --> C[Critic]
    C -->|sends it back| A
    C --> G{Final rules}
    G -->|approve| P[Payment]
    G -->|hold| H[Person decides in the app]
    G -->|reject| R[Logged with reasons]
    H -->|approve| P
```

**The model reads and reasons. Code does the arithmetic and controls the money.** Grok can make a decision stricter, but never more lenient than the rules allow.

1. **Ingestion** parses JSON, XML and known CSV layouts with code. Grok reads text and PDFs. Each value it returns must appear in the document; if not, it gets the problems back and tries again, up to three times.
2. **Validation** runs fixed rules, then Grok investigates with tools for stock, totals and vendor history. A concern counts only if it quotes the document.
3. **Approval** drafts a decision as the VP would, and a separate critic challenges it. If they still disagree after three reviews, a person decides. Invoices over $10,000, or within 5% below it, get more reasoning and a stricter critic.
4. **Payment** runs every rule again and reserves the payment before calling the bank. If the bank's answer is unclear, it never retries by itself.

If Grok fails during a run, the rest of that run finishes on rules and says so. A large invoice is then held, because it has had no deeper review.

| File | Purpose |
| --- | --- |
| `acme_invoices/workflow.py` | The LangGraph graph, including both loops |
| `acme_invoices/agents/` | Prompts and logic for each agent |
| `acme_invoices/rules.py` | Every fixed check |
| `acme_invoices/payment.py` | The only code that pays |
| `acme_invoices/config.py` | Thresholds and settings |

## A real Grok run

You can see the agents at work here without a key. This is a live `grok-4.7` run on `invoice_1012.pdf`, a messy invoice that totals $25 under the $10,000 review line. It took 45 seconds. The steps are shortened; the quotes are Grok's own words, and the [full log](docs/grok_run_invoice_1012.jsonl) is unedited.

| Agent | What it did |
| --- | --- |
| Ingestion | Grok read the PDF. Every value it returned was found in the document. |
| Validation | Fixed rules raised 3 issues: repaired characters, a renamed vendor, and a total near the review line. |
| Validation | Grok called `lookup_inventory` three times, then `recompute_totals` and `vendor_history`. It added no new issues. |
| Approval | Drafted **hold**: "the name change is an open question that must be settled before payment." |
| Critic | Accepted the draft: "The $25 gap under $10,000 is the ordinary result of 5% tax on a $9,500 subtotal, not amounts shaped to avoid review." |
| Final rules | **Held for a person.** No money moved. |

The critic accepted this draft the first time. `tests/test_agents.py` shows it sending a draft back, using scripted answers.

## Decisions I made where the brief was open

- **A third outcome, "hold".** Some invoices need an answer, not a rejection: a euro invoice, a revised invoice, a vendor that changed its name.
- **Stock is a snapshot.** The brief expects INV-1001, 1004 and 1006 all to pass, but together they need 18 WidgetA and only 15 are in stock. Paying an invoice therefore does not reduce stock.
- **"Today" is 30 January 2026**, to match the samples. Change it with `--as-of`.
- **Catalogue prices** come from the prices the samples use most. Anything more than 25% above is held.
- **A revised invoice pays only the difference** when the first version was already paid.
- **The brief's Grok example is out of date.** This uses `grok-4.7` through xAI's OpenAI-compatible API, as the [current xAI docs](https://docs.grok.com/developers/quickstart) show.

## Checking it

```bash
pytest                              # rules, agents, payments, command line and app
python evaluate.py --mode offline   # decisions compared with the answer keys
python evaluate.py --mode grok      # the same, using Grok (about 330,000 tokens)
```

Results on 22 December 2026:

| Mode | Matches the answer key | Wrongly paid | Time per file |
| --- | --- | --- | --- |
| Offline | 25 of 25 | 0 | under 1 second |
| Grok (`grok-4.7`) | 25 of 25 | 0 | median 86 seconds, longest 267, with 12 files running at once |

I tuned the prompts on these same invoices, so expect lower accuracy on new ones. Earlier Grok runs were too cautious: one held a clean invoice because the vendor's address, 742 Evergreen Terrace, is fictional. No Grok run paid an invoice that should not have been paid.

The answer keys cover the 20 samples and 5 invoices I added: hidden instructions to the AI, a clean $11,000 order, new bank details, an invoice written as a letter, and an overpriced item. The brief gives expected results for only some samples; the rest are my judgement. The agent tests use a scripted model, so they need no key.

## Known limits

- Scanned images are not read; they are held for a person.
- The fraud checks look for known patterns and will miss new ones. There is no approved vendor list to check against.
- Grok's answers vary between runs. The rules limit that to extra caution, so a clean invoice may sometimes be held.
- Invoice text is sent to xAI when Grok is on. A real rollout needs a data agreement first.
- The app has no login, and the reviewer types their own name. Both must change before real use.
