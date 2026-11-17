from rio_assistant.poller import as_event, poll_once


def test_as_event_shape():
    ev = as_event({"id": 1}, {"messageId": 5, "channelId": 9, "traffic": "incoming", "message": {"type": "text", "text": "hi"}})
    assert ev["event_type"] == "message.received" and ev["event_id"] == "poll:5" and ev["channel"] == {"id": 9}


def test_poll_handles_new_incoming_only(make_assistant, fake, anthropic_fake):
    a = make_assistant(approval_mode=False)
    old = fake.customer_says(101, "old message")
    since = old["message"]["timestamp"]
    fake.customer_says(102, "opening hours?")
    anthropic_fake.answer("Open 9 to 8.", ["hours"])
    outcomes, cursor = poll_once(a, since, sleep=lambda s: None)
    assert outcomes == ["answered"] and cursor > since
    assert fake.outgoing(101) == [] and len(fake.outgoing(102)) == 1


def test_poll_twice_does_not_reply_twice(make_assistant, fake, anthropic_fake):
    a = make_assistant(approval_mode=False)
    fake.customer_says(101, "opening hours?")
    anthropic_fake.answer("Open 9 to 8.", ["hours"])
    poll_once(a, 0, sleep=lambda s: None)
    outcomes, _ = poll_once(a, 0, sleep=lambda s: None)
    assert outcomes == ["duplicate"] and len(fake.outgoing(101)) == 1


def test_poll_ignores_our_own_outgoing(make_assistant, fake, anthropic_fake):
    a = make_assistant(approval_mode=False)
    fake.customer_says(101, "opening hours?")
    anthropic_fake.answer("Open 9 to 8.", ["hours"])
    poll_once(a, 0, sleep=lambda s: None)
    outcomes, _ = poll_once(a, 0, sleep=lambda s: None)
    assert "answered" not in outcomes


def test_poll_and_webhook_share_dedupe(make_assistant, fake, anthropic_fake):
    a = make_assistant(approval_mode=False)
    ev = fake.customer_says(101, "opening hours?")
    anthropic_fake.answer("Open 9 to 8.", ["hours"])
    assert a.handle_event(ev) == "answered"
    outcomes, _ = poll_once(a, 0, sleep=lambda s: None)
    assert outcomes == ["duplicate"]


def test_poll_continues_after_one_failure(make_assistant, fake, anthropic_fake):
    a = make_assistant(approval_mode=False)
    fake.customer_says(101, "opening hours?")
    fake.customer_says(102, "opening hours?")
    anthropic_fake.replies.append("not json")  # first -> handover, fine
    anthropic_fake.answer("Open 9 to 8.", ["hours"])
    outcomes, _ = poll_once(a, 0, sleep=lambda s: None)
    assert len(outcomes) == 2


def test_list_contacts_body(client, fake):
    import json

    client.list_contacts(limit=20)
    body = json.loads(fake.requests[-1].content)
    assert body["filter"] == {"$and": []} and body["timezone"] == "UTC"
    assert fake.requests[-1].url.params["limit"] == "20"


def test_message_time_falls_back_to_message_id():
    from rio_assistant.poller import message_time

    assert message_time({"messageId": 1794910498955000}) == 1794910498955
    assert message_time({"timestamp": 5, "messageId": 1794910498955000}) == 5
    assert message_time({"messageId": 12}) == 0
