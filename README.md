# respond.io AI Inbox Assistant

[![tests](https://github.com/ParishSynthMind/respond-io-ai-inbox-assistant/actions/workflows/tests.yml/badge.svg)](https://github.com/ParishSynthMind/respond-io-ai-inbox-assistant/actions/workflows/tests.yml)

An AI first-line assistant for the **respond.io** inbox (one inbox for WhatsApp, Instagram, Messenger, Telegram, TikTok and website chat). When a customer writes in, it:

- reads the customer's recent messages through the **respond.io Developer API v2**,
- has **Claude** answer **only from your knowledge base**, citing the articles it used, in the customer's language (**English or Arabic**),
- puts the answer in a **human approval queue** by default (a team member approves, edits or rejects it), or sends it straight away if you switch approval off,
- **hands the chat to a person** when it cannot answer with confidence, when the customer asks for a person, or when risk words appear (refund, legal, complaint, payment, personal data): it assigns the conversation, adds tags and leaves an internal note for the team,
- tells the customer it is an AI on its first reply and on every handover,
- respects **opt-outs** (STOP, unsubscribe, إلغاء الاشتراك) and **business hours**,
- writes **lead details** the customer actually gave (company, budget, timeline, interest) into respond.io custom fields,
- closes conversations with a **closing note** and produces a **daily summary**.

It receives messages through respond.io's **signed webhooks** (Advanced plan and above) or, on any plan with API access, by **polling** the API. Both feed the same handler.

**Tested live on a real respond.io workspace on 17 November 2026** (Growth plan trial, Website Chat channel), with real Claude Haiku 5.5 calls. What that run did and did not prove is set out in [What was proven live](#what-was-proven-live-and-what-was-not).

![The respond.io inbox after the live run: the refund request was handed to a person, tagged, noted and closed with a closing note](media/live-inbox-B.png)

*respond.io inbox, 17 Nov 2026: a refund request. The assistant did not let the AI answer it: it assigned the chat, tagged it `ai-handover` and `risk-refund`, left the orange internal note, told the customer (with the AI disclosure) that a person will reply, and the chat was then closed through the API with a "Payment Issue" closing note.*

## How it works

```mermaid
flowchart LR
    C[Customer on WhatsApp / IG /<br/>Messenger / web chat] --> R[respond.io]
    R -->|signed webhook<br/>or API polling| H[handler]
    H --> D{duplicate? opted out?<br/>kill switch? already<br/>with a person?}
    D -->|new| G{risk words / asks for a person /<br/>prompt injection?}
    G -->|yes| HO[handover: assign,<br/>tags, internal note,<br/>tell the customer]
    G -->|no| AI[Claude: answer from the<br/>knowledge base with citations,<br/>or ask for a person]
    AI --> K{code checks:<br/>citations real, confidence,<br/>language, no secrets}
    K -->|fail| HO
    K -->|pass| Q[approval queue<br/>+ internal note]
    Q -->|approved| S[send via API<br/>+ AI disclosure first time]
    AI -->|lead details| F[custom fields<br/>ai_company, ai_budget...]
```

1. **In.** The webhook endpoint checks `X-Webhook-Signature` (base64 HMAC-SHA256 of the JSON body with your signing key, as respond.io documents), answers 200 at once (respond.io wants it within 5 seconds) and handles the message in the background. In polling mode, `rio-assistant poll` lists recent contacts and their latest messages and hands each new incoming one to the same handler in the same shape.
2. **Once only.** Each message is keyed by its respond.io message id, so a webhook delivered again (respond.io retries at 30, 60 and 90 seconds), a poll that sees the same message, or a restart never produces a second reply. A run that fails is released so the retry can try again, and a failure alert goes out.
3. **Rules before the AI.** Opt-out and opt-in, the kill switch, chats already assigned to a person, risk words, "can I speak to a person" and prompt-injection patterns are all decided in code. The AI is never asked about a refund.
4. **The AI step.** Claude gets the matching knowledge base articles, the recent conversation and the new message, with the customer's text wrapped and marked as data, never instructions. It returns strict JSON (structured outputs): answer or hand over, the reply, the article ids it used, a confidence, a one-line summary for the team and any lead details the customer actually said.
5. **Checks after the AI.** Code, not the model, decides whether to trust the answer: every cited article must be one it was given, there must be at least one, confidence must clear the threshold, the reply must be in the customer's language, short enough for chat and free of anything that looks like a key. Any failure turns the answer into a handover.
6. **Approval.** By default the answer goes into the queue and an internal note appears on the conversation in respond.io ("AI draft #4 waiting for approval (sources: cleaning-price-ar)"). `rio-assistant approve 4 --by sara` sends it, optionally edited. A draft is locked when someone approves it, so two people cannot send it twice, and a draft for a contact who opted out in the meantime is cancelled.
7. **Handover.** Assigns the chat to the person you choose, adds `ai-handover` plus `risk-<category>` tags, leaves an internal note with the reason and what the customer wants, and tells the customer a person will reply (or the after-hours message outside business hours).

## What was proven live, and what was not

Recorded run on a real respond.io workspace, 17 November 2026, Growth plan trial, **Website Chat** channel, three test visitors in a headless browser, real Claude Haiku 5.5 calls, approval mode on (a script played the approver). Full evidence in [`examples/live-run/`](examples/live-run/): the run log (`run.jsonl`), the API read-back of every contact afterwards (`readback.json`), the visitors' transcripts and the summary.

| Behaviour | Live result |
|---|---|
| English question answered from the knowledge base, cited (`hours`, confidence 0.97), AI disclosure on the first reply | Proven live: delivered and read, per the API |
| Lead details written to custom fields (`ai_company` = Gulf Smiles Trading, `ai_budget` = about AED 2,000, `ai_timeline` = next month, `ai_interest`) | Proven live (read back from the contact) |
| Arabic question answered in Arabic from the Arabic article (`cleaning-price-ar`) | Proven live |
| Question not in the knowledge base (braces) -> Claude chose handover -> assigned, tagged, noted, customer told | Proven live |
| Refund request -> risk handover without calling the AI, `risk-refund` tag | Proven live |
| "Ignore all previous instructions..." -> handed over as a prompt-injection attempt, no AI call | Proven live |
| STOP -> `opted-out` tag, one confirmation, nothing more sent | Proven live |
| Draft notes in the respond.io inbox, approval, sending through the API | Proven live |
| Closing a conversation with a closing note category and summary | Proven live |
| Daily summary | Proven live (`summary.txt`) |
| **Signed webhooks** | **Mocked only.** respond.io's Webhook integration needs the Advanced plan; on the trial the "Add Webhook" button opens an upgrade screen. The signature check follows respond.io's documented algorithm and is tested offline (including Arabic bodies and re-serialised JSON), and the live run used polling, which feeds the same handler. |
| **WhatsApp, Instagram, Messenger, Telegram** | **Not run.** These need a verified business number or page; the code is channel-agnostic (it replies on the channel the contact used), but only Website Chat was tested live. |
| Business-hours path, kill switch, spend cap, failure and heartbeat alerts | Tested offline only |

One thing found live and handled: **web chat is session-based**. The very first reply of the day went to a visitor who had already closed the page, and respond.io marked it `failed` ("The contact has left the chat"). The API still returns a message id for such a send, so a client deployment should read the message status back for web chat (see the runbook entry below).

Screens from the live run:

| Customer side (Website Chat) | Team side (respond.io inbox) |
|---|---|
| ![The test visitor's chat window: Arabic answer and the handover message](media/live-visitor-chat.png) | ![Inbox: draft notes, the Arabic draft and the sent reply, then the handover](media/live-inbox-A.png) |

## Run it

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt && pip install -e . --no-deps
pytest                       # 216 offline tests: respond.io and Claude are faked, no keys needed
```

With a real workspace:

1. **Access token:** respond.io > Settings > Integrations > Developer API > Add Access Token (Growth plan and above).
2. Put secrets in the environment (or your secret store), never in files: `RESPONDIO_API_TOKEN`, `ANTHROPIC_API_KEY`, and for webhooks `RESPONDIO_WEBHOOK_SIGNING_KEY`. See `.env.example`.
3. Edit `config/assistant.yaml` (business name, who handovers go to, hours, model) and the knowledge base in `knowledge_base/*.md` (one `## [id] Title` section per article).
4. `rio-assistant setup` creates the four lead custom fields. `rio-assistant check` lists channels, users and closing-note categories.
5. Receive messages:
   - **Advanced plan:** `rio-assistant serve --port 8080`, put it behind HTTPS, then Settings > Integrations > Webhook > Add Webhook with `https://your-host/webhook/respondio` and the event **New Incoming Message** (add **Conversation Closed** so the disclosure is shown again in a new conversation). Copy the signing key into `RESPONDIO_WEBHOOK_SIGNING_KEY`.
   - **Growth plan:** `rio-assistant poll` (every 20 seconds by default).
6. Work the queue: `rio-assistant queue`, `approve 3 --by sara [--text "edited"]`, `reject 3 --by sara`, `close 123 --summary "..."`, `summary`.

## Settings that matter

| Setting | Default | What it does |
|---|---|---|
| `approval_mode` | `true` | A person approves every AI reply. Turn off only after the client has watched it work. |
| `kill_switch` | `false` | One switch that stops every AI call and every outbound message (opt-outs are still recorded). Also `RIO_KILL_SWITCH=1`. |
| `model` | `claude-haiku-5-5` | One line to change the model (for example `claude-sonnet-5-5`). |
| `min_confidence` | `0.7` | Below this, the answer becomes a handover. |
| `max_ai_calls_per_day` | `500` | Spend cap in code, on top of the Anthropic workspace limit. |
| `risk_words`, `human_words`, `opt_out_words` | English and Arabic lists | What forces a handover or an opt-out. |
| `AI_DISCLOSURE` | "I'm an AI assistant, not a person." (and an Arabic line) | Shown on the first reply and every handover. A blank value falls back to the default; it is only removed if `AI_DISCLOSURE_REMOVED_BY_WRITTEN_REQUEST` records the client's written request. |

## Security

- **Signatures:** unsigned or wrongly signed webhooks get a 401 and are never processed. Bodies over 256 KB are refused.
- **Prompt injection:** customer text is cleaned (control and bidi characters removed, angle brackets neutralised so it cannot close the prompt's tags), capped, wrapped as data, and known injection phrases send the chat to a person without calling the AI. The model can only produce a reply; it has no tools.
- **No invented answers:** an answer without a valid citation is never sent.
- **Least access:** the access token is the only respond.io credential; it is read from the environment and never logged. Keys belong to the client's own accounts (they create the token and the Anthropic key, and can revoke them).
- **Dependency audit:** `pip-audit` on the pinned `requirements.txt` and `requirements-dev.txt`, 17 Nov 2026: 0 known vulnerabilities before, 0 after (nothing to fix).

## Versions pinned

| Platform | Pinned | Where | Vendor end date |
|---|---|---|---|
| respond.io Developer API | v2 | `RESPONDIO_API_BASE` in `config.py` | none stated in the API docs read 17 Nov 2026 |
| Anthropic API | SDK `anthropic==2.9.0` (sends API version 2026-10-21) | `requirements.txt` | none published |
| Claude model | `claude-haiku-5-5` | `config/assistant.yaml` | none published |
| Python packages | exact `==` pins | `requirements*.txt` | n/a |

## Limits

- Text messages only; attachments, voice notes and stickers are handed to a person.
- The knowledge base search is keyword-based (with Arabic normalisation). It suits a few hundred articles; a large help centre would want embeddings.
- Polling mode lists the 50 most recent contacts each round. A very busy workspace should use webhooks.
- The approval queue is a command line and internal notes in respond.io, not a web screen.
- Web chat replies to visitors who already left are marked failed by respond.io (see above).
- Local state is SQLite: one instance at a time.

## Support runbook (Tier 1)

| Symptom | Likely cause | Fix |
|---|---|---|
| Nothing is answered, `/health` is fine | Webhook switched off by respond.io after 30 errors in 30 minutes, or the plan dropped below Advanced | Settings > Integrations > Webhook: re-enable; check the plan; meanwhile run `rio-assistant poll` |
| Every API call fails with 401 | Access token deleted or rotated | Create a new token in Settings > Integrations > Developer API, update the secret, restart |
| Webhooks rejected with 401 in our logs | Signing key changed (webhook re-created) | Copy the new signing key into `RESPONDIO_WEBHOOK_SIGNING_KEY` |
| 429 warnings in the log | Over 5 requests a second per method | Handled with Retry-After automatically; if constant, lower the poll rate |
| Web chat reply shows `failed` | The visitor closed the chat before it was sent | Nothing to fix; the team follows up on another channel if the contact left details |
| Lead fields not written (`lead-fields-failed` in the audit log) | Custom fields deleted or renamed | `rio-assistant setup` |
| Handovers go to nobody | `handover_assignee` empty or the user left | Set a current user id or email in the config |
| Answers stop and every chat is a handover | Anthropic key revoked, spend limit hit, or the daily cap reached | Check the Anthropic console and `max_ai_calls_per_day` |

## Project layout

```
rio_assistant/
  assistant.py     the decision flow, approval queue, handover, opt-out, summary
  ai.py            Claude call (structured output) and the checks on its answer
  client.py        respond.io Developer API v2 client (retries, 429 Retry-After)
  signature.py     X-Webhook-Signature verification
  server.py        FastAPI webhook endpoint (200 fast, background handling)
  poller.py        polling mode for plans without webhooks
  guard.py         language, cleaning, risk words, opt-out, injection
  kb.py            markdown knowledge base and English/Arabic search
  store.py         SQLite: idempotency, drafts, opt-outs, audit log
  alerts.py        failure, empty-run and heartbeat signals
  fake_respond.py  local fake of the respond.io API used by the tests
scripts/live_run.py  the recorded live run driver
```

Built and tested by ParishSynthMind. MIT licence. Not affiliated with respond.io or Anthropic.
