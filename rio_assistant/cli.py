"""Command line: run the webhook server and work the approval queue.

    rio-assistant setup                 create the lead custom fields in respond.io
    rio-assistant check                 show channels, users and closing-note categories
    rio-assistant serve --port 8080     run the signed webhook endpoint (Advanced plan and above)
    rio-assistant poll --once           read new messages through the API instead (any plan with the API)
    rio-assistant queue                 list drafts waiting for approval
    rio-assistant approve 3 --by sara   send draft 3 (optionally --text "edited reply")
    rio-assistant reject 3 --by sara    reject draft 3 and hand the chat to a person
    rio-assistant close 123 --summary "Answered opening hours"
    rio-assistant summary               the daily summary (counts for the last 24 hours)

Secrets come from the environment only: RESPONDIO_API_TOKEN,
RESPONDIO_WEBHOOK_SIGNING_KEY, ANTHROPIC_API_KEY.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys

from .ai import ClaudeResponder
from .alerts import Alerter
from .assistant import Assistant, format_summary
from .client import RespondClient
from .config import load_settings
from .kb import KnowledgeBase
from .store import Store


def build(args, need_ai: bool = True) -> Assistant:
    settings = load_settings(args.config)
    client = RespondClient(os.environ.get("RESPONDIO_API_TOKEN", ""))
    responder = ClaudeResponder(settings.model, settings.business_name) if need_ai else None
    alerter = Alerter(os.environ.get("ALERT_WEBHOOK_URL"), os.environ.get("HEARTBEAT_URL"))
    return Assistant(settings, client, responder, KnowledgeBase.load(settings.knowledge_base_dir),
                     Store(settings.db_path), alerter)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="rio-assistant", description="respond.io AI inbox assistant")
    p.add_argument("--config", default=os.environ.get("RIO_CONFIG", "config/assistant.yaml"))
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("setup")
    sub.add_parser("check")
    sp = sub.add_parser("serve")
    sp.add_argument("--host", default="127.0.0.1")
    sp.add_argument("--port", type=int, default=8080)
    pp = sub.add_parser("poll")
    pp.add_argument("--since-minutes", type=int, default=10, help="on the first run, look back this far")
    pp.add_argument("--interval", type=int, default=20)
    pp.add_argument("--once", action="store_true")
    sub.add_parser("queue")
    ap = sub.add_parser("approve")
    ap.add_argument("draft", type=int)
    ap.add_argument("--by", required=True)
    ap.add_argument("--text")
    rp = sub.add_parser("reject")
    rp.add_argument("draft", type=int)
    rp.add_argument("--by", required=True)
    rp.add_argument("--no-handover", action="store_true")
    cp = sub.add_parser("close")
    cp.add_argument("contact", type=int)
    cp.add_argument("--summary", required=True)
    cp.add_argument("--category")
    sm = sub.add_parser("summary")
    sm.add_argument("--hours", type=int, default=24)
    sm.add_argument("--json", action="store_true")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

    if args.cmd == "serve":
        import uvicorn

        from .server import create_app

        app = create_app(build(args), os.environ.get("RESPONDIO_WEBHOOK_SIGNING_KEY", ""))
        uvicorn.run(app, host=args.host, port=args.port)
        return 0

    if args.cmd == "poll":
        import time

        from .poller import poll_once

        a = build(args)
        cursor_file = os.path.join(os.path.dirname(a.s.db_path) or ".", "poll_cursor.txt")
        cursor = int(open(cursor_file).read()) if os.path.exists(cursor_file) else \
            int((time.time() - args.since_minutes * 60) * 1000)
        while True:
            outcomes, cursor = poll_once(a, cursor)
            with open(cursor_file, "w") as fh:
                fh.write(str(cursor))
            for o in outcomes:
                print(o, flush=True)
            if args.once:
                return 0
            time.sleep(args.interval)

    a = build(args, need_ai=False)
    if args.cmd == "setup":
        existing = {f.get("slug") for f in a.client.list_custom_fields()}
        for name in a.s.lead_fields:
            slug = f"ai_{name}"
            if slug in existing:
                print(f"exists   {slug}")
                continue
            a.client.create_custom_field(f"AI {name}", slug, "text", "Written by the AI inbox assistant")
            print(f"created  {slug}")
    elif args.cmd == "check":
        print(json.dumps({"channels": a.client.list_channels(), "users": a.client.list_users(),
                          "closing_notes": a.client.list_closing_notes()}, indent=2, ensure_ascii=False))
    elif args.cmd == "queue":
        for d in a.store.pending():
            print(f"#{d['id']}  contact {d['contact_id']}  [{d['lang']}]  sources {', '.join(d['citations'])}\n    {d['text']}\n")
        if not a.store.pending():
            print("No drafts waiting.")
    elif args.cmd == "approve":
        mid = a.approve(args.draft, args.by, args.text)
        print(f"sent draft #{args.draft} as message {mid}")
    elif args.cmd == "reject":
        a.reject(args.draft, args.by, hand_over=not args.no_handover)
        print(f"rejected draft #{args.draft}")
    elif args.cmd == "close":
        a.close(args.contact, args.summary, args.category)
        print(f"closed conversation for contact {args.contact}")
    elif args.cmd == "summary":
        s = a.daily_summary(args.hours)
        print(json.dumps(s, indent=2) if args.json else format_summary(s, a.s.business_name))
    return 0


if __name__ == "__main__":
    sys.exit(main())
