import json

import httpx
import pytest

from rio_assistant.client import RespondClient, RespondError, contact_ref
from rio_assistant.config import DEFAULT_DISCLOSURE, load_settings, resolve_ai_disclosure
from rio_assistant.fake_respond import TOKEN


@pytest.mark.parametrize("ident,expected", [
    (123, "id:123"), ("123", "id:123"), ("id:9", "id:9"), ("email:a@b.com", "email:a@b.com"),
    ("phone:+971500000000", "phone:+971500000000"),
])
def test_contact_ref(ident, expected):
    assert contact_ref(ident) == expected


@pytest.mark.parametrize("bad", ["abc", "user:1", "", "../etc"])
def test_contact_ref_rejects_bad(bad):
    with pytest.raises(ValueError):
        contact_ref(bad)


def test_token_required():
    with pytest.raises(ValueError):
        RespondClient("")


def test_bearer_header_sent(client, fake):
    client.get_contact(101)
    assert fake.requests[-1].headers["Authorization"] == f"Bearer {TOKEN}"
    assert fake.requests[-1].url.path == "/v2/contact/id:101"


def test_wrong_token_is_401(fake):
    c = RespondClient("nope", transport=fake.transport(), sleep=lambda s: None)
    with pytest.raises(RespondError) as e:
        c.get_contact(101)
    assert e.value.status == 401


def test_404_contact(client):
    with pytest.raises(RespondError) as e:
        client.get_contact(999)
    assert e.value.status == 404


def test_send_text_body_and_channel(client, fake):
    mid = client.send_text(101, "hello", channel_id=580069)
    body = json.loads(fake.requests[-1].content)
    assert body == {"channelId": 580069, "message": {"type": "text", "text": "hello"}}
    assert mid and fake.outgoing(101) == ["hello"]


def test_send_text_without_channel_omits_it(client, fake):
    client.send_text(101, "hi")
    assert "channelId" not in json.loads(fake.requests[-1].content)


def test_rate_limit_retried_with_retry_after(fake):
    waits = []
    c = RespondClient(TOKEN, transport=fake.transport(), sleep=waits.append)
    fake.rate_limit_next = 2
    c.get_contact(101)
    assert waits == [1.0, 1.0]
    assert c.calls == 3


def test_server_errors_retried_then_succeed(fake):
    waits = []
    c = RespondClient(TOKEN, transport=fake.transport(), sleep=waits.append)
    fake.fail_next = [500, 503]
    c.get_contact(101)
    assert len(waits) == 2


def test_server_errors_give_up(fake):
    c = RespondClient(TOKEN, transport=fake.transport(), sleep=lambda s: None, max_retries=2)
    fake.fail_next = [500, 500, 500, 500]
    with pytest.raises(RespondError) as e:
        c.get_contact(101)
    assert e.value.status == 500


def test_400_not_retried(client, fake):
    n = len(fake.requests)
    with pytest.raises(RespondError):
        client.close_conversation(101, category="No such category")
    assert len(fake.requests) == n + 1


def test_network_error_retried():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] < 3:
            raise httpx.ConnectError("boom")
        return httpx.Response(200, json={"id": 1})

    c = RespondClient(TOKEN, transport=httpx.MockTransport(handler), sleep=lambda s: None)
    assert c.get_contact(1) == {"id": 1}


def test_network_error_gives_up():
    def handler(request):
        raise httpx.ConnectError("down")

    c = RespondClient(TOKEN, transport=httpx.MockTransport(handler), sleep=lambda s: None, max_retries=1)
    with pytest.raises(RespondError) as e:
        c.get_contact(1)
    assert e.value.status == 0


def test_tags_capped_at_ten_and_body_is_array(client, fake):
    client.add_tags(101, [f"t{i}" for i in range(15)])
    assert len(json.loads(fake.requests[-1].content)) == 10


def test_tags_empty_list_makes_no_call(client, fake):
    n = len(fake.requests)
    assert client.add_tags(101, []) == {}
    assert len(fake.requests) == n


def test_assign_and_unassign(client, fake):
    client.assign(101, 76)
    assert fake.contacts[101]["assignee"]["id"] == 76
    client.assign(101, None)
    assert fake.contacts[101]["assignee"] is None


def test_close_conversation_with_closing_note(client, fake):
    client.close_conversation(101, "General Inquiry", "Answered hours")
    assert fake.contacts[101]["status"] == "close"
    assert fake.contacts[101]["closing"] == {"category": "General Inquiry", "summary": "Answered hours"}


def test_comment(client, fake):
    client.comment(101, "note")
    assert fake.comments[-1] == {"contactId": 101, "text": "note"}


def test_list_messages_limit_clamped(client, fake):
    client.list_messages(101, limit=500)
    assert fake.requests[-1].url.params["limit"] == "100"


def test_custom_field_create_and_update(client, fake):
    client.create_custom_field("AI notes", "ai_notes")
    client.update_contact(101, {"custom_fields": [{"name": "ai_notes", "value": "x"}]})
    assert {"name": "ai_notes", "value": "x"} in fake.contacts[101]["custom_fields"]


def test_update_unknown_custom_field_is_400(client):
    with pytest.raises(RespondError):
        client.update_contact(101, {"custom_fields": [{"name": "nope", "value": "x"}]})


def test_workspace_lists(client):
    assert client.list_channels()[0]["source"] == "webchat"
    assert client.list_users()[0]["id"] == 76
    assert client.list_closing_notes()


def test_lifecycle(client, fake):
    client.update_lifecycle(101, "New Lead")
    assert fake.contacts[101]["lifecycle"] == "New Lead"


# --- config -------------------------------------------------------------------------
def test_disclosure_default_on():
    en, ar = resolve_ai_disclosure({})
    assert en == DEFAULT_DISCLOSURE and ar


def test_disclosure_blank_falls_back():
    assert resolve_ai_disclosure({"AI_DISCLOSURE": "  "})[0] == DEFAULT_DISCLOSURE


def test_disclosure_custom():
    assert resolve_ai_disclosure({"AI_DISCLOSURE": "I'm an AI assistant for Oasis."})[0] == "I'm an AI assistant for Oasis."


def test_disclosure_removed_only_with_written_request():
    assert resolve_ai_disclosure({"AI_DISCLOSURE_REMOVED_BY_WRITTEN_REQUEST": "2026-11-17 email from owner"}) == (None, None)


def test_load_settings_from_yaml(tmp_path):
    p = tmp_path / "a.yaml"
    p.write_text("business_name: X\nmodel: claude-sonnet-5-5\nbusiness_hours:\n  start: '08:30'\n  end: '17:00'\n  days: [6]\n")
    s = load_settings(p, env={})
    assert s.business_name == "X" and s.model == "claude-sonnet-5-5"
    assert s.business_hours.start.hour == 8 and s.business_hours.start.minute == 30 and s.business_hours.days == [6]


def test_load_settings_unknown_key(tmp_path):
    p = tmp_path / "a.yaml"
    p.write_text("nonsense: 1\n")
    with pytest.raises(ValueError):
        load_settings(p, env={})


def test_env_overrides(tmp_path):
    s = load_settings(None, env={"RIO_MODEL": "claude-sonnet-5-5", "RIO_APPROVAL_MODE": "off", "RIO_KILL_SWITCH": "1"})
    assert s.model == "claude-sonnet-5-5" and s.approval_mode is False and s.kill_switch is True


def test_approval_mode_on_by_default():
    assert load_settings(None, env={}).approval_mode is True


def test_bad_confidence(tmp_path):
    p = tmp_path / "a.yaml"
    p.write_text("min_confidence: 3\n")
    with pytest.raises(ValueError):
        load_settings(p, env={})


def test_shipped_config_loads():
    from pathlib import Path

    s = load_settings(Path(__file__).resolve().parent.parent / "config" / "assistant.yaml", env={})
    assert s.approval_mode and s.model.startswith("claude-")
