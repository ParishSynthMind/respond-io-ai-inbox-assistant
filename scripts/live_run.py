"""Drive a recorded live run against a real respond.io workspace.

Polls the workspace through the Developer API, lets the assistant handle each
new message with real Claude calls, and plays the human approver: every draft
in the queue is printed and then approved, exactly as `rio-assistant approve`
would do. Everything is written to a JSONL transcript.

    RESPONDIO_API_TOKEN=... ANTHROPIC_API_KEY=... \
    python scripts/live_run.py --config live.yaml --minutes 15 --out examples/live-run/run.jsonl
"""
from __future__ import annotations

import argparse
import json
import os
import time

from rio_assistant.ai import ClaudeResponder
from rio_assistant.alerts import Alerter
from rio_assistant.assistant import Assistant
from rio_assistant.client import RespondClient
from rio_assistant.config import load_settings
from rio_assistant.kb import KnowledgeBase
from rio_assistant.poller import poll_once
from rio_assistant.store import Store


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--config", required=True)
    p.add_argument("--minutes", type=float, default=15)
    p.add_argument("--interval", type=float, default=8)
    p.add_argument("--out", required=True)
    p.add_argument("--approver", default="demo-approver")
    args = p.parse_args()

    s = load_settings(args.config)
    client = RespondClient(os.environ["RESPONDIO_API_TOKEN"])
    a = Assistant(s, client, ClaudeResponder(s.model, s.business_name), KnowledgeBase.load(s.knowledge_base_dir),
                  Store(s.db_path), Alerter())
    out = open(args.out, "a", encoding="utf-8")

    def rec(**k):
        k["at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        out.write(json.dumps(k, ensure_ascii=False) + "\n")
        out.flush()
        print(json.dumps(k, ensure_ascii=False), flush=True)

    rec(event="start", model=s.model, approval_mode=s.approval_mode)
    cursor = int((time.time() - 60) * 1000)
    seen_audit = 0
    end = time.time() + args.minutes * 60
    while time.time() < end:
        outcomes, cursor = poll_once(a, cursor)
        for row in a.store.audit()[seen_audit:]:
            rec(event="audit", contact=row["contact_id"], kind=row["kind"], detail=row["detail"])
        seen_audit = len(a.store.audit())
        for d in a.store.pending():
            rec(event="draft", draft=d["id"], contact=d["contact_id"], lang=d["lang"], citations=d["citations"],
                text=d["text"])
            mid = a.approve(d["id"], args.approver)
            rec(event="approved", draft=d["id"], message_id=mid)
        for o in outcomes:
            rec(event="outcome", outcome=o)
        time.sleep(args.interval)
    rec(event="summary", **a.daily_summary(hours=2))
    rec(event="end", respond_io_calls=client.calls)


if __name__ == "__main__":
    main()
