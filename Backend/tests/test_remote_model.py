"""A paired phone switches a chat's provider/model (owner decisions, 28 and 29 Sep
2026): `get_config {chat_id}`, `list_models`, `set_model`. The phone pick has the
effects of the desktop picker's (`chat_model.pick_chat_model`).

Same harness as test_remote_commands.py (loopback relay, fake phone, real
database). Readiness is decided by an API key in the database, or by a patched
CLI probe, so no test depends on what is installed on the machine.
"""
import asyncio
import threading
import time
from unittest.mock import MagicMock, patch

import pytest

from agentic import chat_model
from providers import model_catalog
from providers.effort_caps import get_effort_caps
from remote.desktop_channel import CHANNEL
from routes.config_routes import create_config_router
from schemas import AIConfigRequest
from tests.test_remote_bridge import env, make_chat, pair_phone  # noqa: F401  (env is a fixture)


def levels(provider_type, model_name):
    return get_effort_caps(provider_type, model_name)["levels"]


# ── get_config {chat_id} ───────────────────────────────────────────────────

async def test_the_new_requests_are_on_the_allow_list(env):
    assert {"list_models", "set_model"} <= set(env.bridge.rpc.handlers)


async def test_get_config_without_a_chat_is_unchanged(env):
    phone = await pair_phone(env)
    # The desktop's effort is null until its renderer reports (test_remote_effort.py).
    unchanged = {"approval_mode": "balanced", "desktop_effort": None, "desktop_ui": None}
    assert (await phone.request("get_config"))["result"] == unchanged
    assert (await phone.request("get_config", chat_id=None))["result"] == unchanged


@pytest.mark.parametrize("stored, family, replacement", [
    (("subscription", "claude-opus-5"), "claude", None),
    (("subscription", "gpt-6-luna"), "codex", None),
    (("subscription", "gemini-3.8-flash"), "agy", "gemini-helium"),
    (("subscription", "opencode:opencode/big-pickle"), "opencode", None),
    (("openai", "gpt-5.5"), None, None),
    (("ollama", "llama3"), None, None),
])
async def test_get_config_with_a_chat_reports_its_model_and_effort_levels(env, stored, family, replacement):
    phone = await pair_phone(env)
    conv = make_chat(env.db, stored=stored)
    r = await phone.request("get_config", chat_id=str(conv))
    assert r["ok"] is True
    provider, model = stored
    model = replacement or model
    assert r["result"] == {"approval_mode": "balanced", "desktop_effort": None, "desktop_ui": None, "provider_type": provider,
                           "model_name": model, "family": family, "effort_levels": levels(provider, model)}


async def test_get_config_follows_the_chats_own_model_not_the_default(env):
    phone = await pair_phone(env)
    env.db.save_ai_config(1, "subscription", "claude-haiku-4-5", "")
    conv = make_chat(env.db, stored=("subscription", "gpt-6-sol"))
    result = (await phone.request("get_config", chat_id=conv))["result"]
    assert (result["provider_type"], result["model_name"]) == ("subscription", "gpt-6-sol")
    assert "max" in result["effort_levels"] and "minimal" not in result["effort_levels"]


async def test_a_model_without_effort_control_reports_what_the_registry_says(env):
    phone = await pair_phone(env)
    conv = make_chat(env.db, stored=("subscription", "claude-haiku-4-5"))
    assert (await phone.request("get_config", chat_id=str(conv)))["result"]["effort_levels"] == ["auto"]


async def test_get_config_with_a_bad_chat_is_refused(env):
    phone = await pair_phone(env)
    assert (await phone.request("get_config", chat_id="999999"))["error"] == "unknown_chat"
    for bad in ("abc", True, 0, -3, [1]):
        assert (await phone.request("get_config", chat_id=bad))["error"] == "bad_chat_id", repr(bad)


# ── list_models ────────────────────────────────────────────────────────────

OR_CATALOG = {"openai/gpt-9": {"name": "OpenAI: GPT-9", "context_length": 400000,
                               "pricing": {"prompt": "0.00001"}}}


def fake_network(forced):
    """The catalog's outbound reads, all faked; `forced` collects each `force` flag."""
    def live(provider, key, force=False):
        forced.append(force)
        return {"claude-opus-5": "Claude Opus 5"} if provider == "anthropic" and key else None

    def openrouter(force=False):
        forced.append(force)
        return OR_CATALOG

    return (patch("providers.model_catalog.list_models", side_effect=live),
            patch("providers.model_catalog.openrouter_catalog", side_effect=openrouter),
            patch("urllib.request.urlopen", side_effect=OSError("closed")))


async def test_list_models_needs_the_desktop_function(env):
    phone = await pair_phone(env)
    r = await phone.request("list_models")
    assert r["ok"] is False and r["error"] == "unavailable"


async def test_the_route_and_the_phone_share_one_catalog_builder(env):
    env.db.save_api_key(1, "anthropic", "sk-test")
    router = create_config_router(env.db)
    env.bridge.list_models = router.list_models
    route = next(r for r in router.routes if r.path == "/available-models")
    phone = await pair_phone(env)
    forced = []
    p1, p2, p3 = fake_network(forced)
    with p1, p2, p3, patch("routes.config_routes._check_token"), \
            patch("routes.config_routes.get_current_user", return_value=(1, None)):
        via_route = await route.endpoint(refresh=False, x_session_token="t")
        via_phone = (await phone.request("list_models", timeout=20))["result"]
    via_phone.pop("_parts", None)
    assert via_phone == via_route
    assert any(m["id"] == "claude-opus-5" and m["available"] for m in via_phone["cloud"])
    assert {"local", "cloud", "subscription", "cloud_sources"} <= set(via_phone)
    assert via_phone["cloud_sources"]["anthropic"] == "live"
    assert forced and not any(forced), "the phone must never force a refresh"


async def test_the_phone_asks_for_the_local_users_catalog_without_a_refresh(env):
    seen = []

    async def catalog(user_id, refresh=False):
        seen.append((user_id, refresh))
        return {"local": [], "cloud": [], "subscription": []}

    env.bridge.list_models = catalog
    phone = await pair_phone(env)
    assert (await phone.request("list_models"))["result"] == {"local": [], "cloud": [], "subscription": []}
    assert seen == [(1, False)]


async def test_the_desktop_route_still_throttles_and_falls_back_without_a_user(env):
    router = create_config_router(MagicMock())
    route = next(r for r in router.routes if r.path == "/available-models")
    p1, p2, p3 = fake_network([])
    with p1, p2, p3, patch("routes.config_routes._check_token"), \
            patch("routes.config_routes.get_current_user", side_effect=PermissionError("no session")):
        out = await route.endpoint(refresh=False, x_session_token="bad")
    assert out["cloud"] == [] and out["cloud_sources"] == {} and out["subscription"]


# ── set_model ──────────────────────────────────────────────────────────────

def keyed(env, provider="openai"):
    env.db.save_api_key(1, provider, "sk-test")


async def switch(phone, conv, provider_type="openai", model_name="gpt-5.5", **extra):
    return await phone.request("set_model", chat_id=str(conv), provider_type=provider_type,
                               model_name=model_name, **extra)


async def test_set_model_stores_the_chats_model_and_moves_the_default_for_new_chats(env):
    keyed(env)
    env.db.save_ai_config(1, "subscription", "claude-opus-5", "")
    phone = await pair_phone(env)
    conv = make_chat(env.db, stored=("subscription", "gpt-6-sol"))
    other = make_chat(env.db, title="Other", stored=("subscription", "gpt-6-luna"))

    r = await switch(phone, conv)
    assert r["ok"] is True and r["result"] == {"provider_type": "openai", "model_name": "gpt-5.5"}

    assert chat_model.chat_model(env.db, 1, conv) == {"provider_type": "openai", "model_name": "gpt-5.5"}
    assert chat_model.chat_model(env.db, 1, other) == {"provider_type": "subscription", "model_name": "gpt-6-luna"}
    assert env.db.get_ai_config(1)[:2] == ("openai", "gpt-5.5")
    got = await phone.request("get_config", chat_id=str(conv))
    assert (got["result"]["provider_type"], got["result"]["model_name"]) == ("openai", "gpt-5.5")
    chat = next(c for c in (await phone.request("list_chats"))["result"]["chats"] if c["chat_id"] == str(conv))
    assert (chat["provider"], chat["model"]) == ("api-openai", "gpt-5.5")


async def test_set_model_accepts_a_typed_id_and_the_provider_default(env):
    keyed(env)
    phone = await pair_phone(env)
    conv = make_chat(env.db)
    assert (await switch(phone, conv, model_name="some-new-model-7"))["result"]["model_name"] == "some-new-model-7"
    assert (await switch(phone, conv, model_name=""))["result"] == {"provider_type": "openai", "model_name": ""}


async def test_the_renderer_hears_about_a_phone_model_switch(env):
    keyed(env)
    phone = await pair_phone(env, name="Burak'ın iPhone'u")
    conv = make_chat(env.db)
    q = CHANNEL.listen()
    try:
        await switch(phone, conv)
        frame = q.get_nowait()
        assert q.empty()
    finally:
        CHANNEL.unlisten(q)
    at = frame.pop("at")
    assert isinstance(at, int) and abs(at - time.time() * 1000) < 60_000
    assert frame == {"type": "chat_model_changed", "conversation_id": conv, "provider_type": "openai",
                     "model_name": "gpt-5.5", "by": "phone:Burak'ın iPhone'u"}


@pytest.mark.parametrize("extra, error", [
    ({"provider_type": "nope"}, "unknown_provider"),
    ({"provider_type": None}, "unknown_provider"),
    ({"provider_type": ["openai"]}, "unknown_provider"),
    ({"provider_type": 7}, "unknown_provider"),
    ({"model_name": None}, "bad_model"),
    ({"model_name": 5}, "bad_model"),
    ({"model_name": "gpt\n5"}, "bad_model"),
    ({"model_name": "x" * 201}, "bad_model"),
])
async def test_a_bad_choice_is_refused_and_changes_nothing(env, extra, error):
    keyed(env)
    phone = await pair_phone(env)
    conv = make_chat(env.db, stored=("subscription", "gpt-6-sol"))
    q = CHANNEL.listen()
    try:
        args = {"provider_type": "openai", "model_name": "gpt-5.5", **extra}
        r = await phone.request("set_model", chat_id=str(conv), **args)
        assert r["ok"] is False and r["error"] == error, r
        assert q.empty()
    finally:
        CHANNEL.unlisten(q)
    assert chat_model.chat_model(env.db, 1, conv) == {"provider_type": "subscription", "model_name": "gpt-6-sol"}


async def test_missing_fields_are_refused(env):
    keyed(env)
    phone = await pair_phone(env)
    conv = make_chat(env.db)
    r = await phone.request("set_model", chat_id=str(conv), model_name="gpt-5.5")
    assert r["error"] == "unknown_provider"
    r = await phone.request("set_model", chat_id=str(conv), provider_type="openai")
    assert r["error"] == "bad_model"


async def test_set_model_validates_the_chat(env):
    keyed(env)
    phone = await pair_phone(env)
    assert (await switch(phone, 999999))["error"] == "unknown_chat"
    for bad in ("abc", True, 0, -3, None):
        r = await phone.request("set_model", chat_id=bad, provider_type="openai", model_name="gpt-5.5")
        assert r["error"] == "bad_chat_id", repr(bad)
    assert (await phone.request("set_model", provider_type="openai", model_name="gpt-5.5"))["error"] == "bad_chat_id"


async def test_a_side_chat_is_not_reachable(env):
    keyed(env)
    phone = await pair_phone(env)
    parent = make_chat(env.db)
    side = env.db.create_side_chat(parent, 1)
    assert (await switch(phone, side))["error"] == "unknown_chat"


async def test_a_provider_that_is_not_ready_is_refused_with_what_it_needs(env):
    phone = await pair_phone(env)
    conv = make_chat(env.db, stored=("subscription", "gpt-6-sol"))
    q = CHANNEL.listen()
    try:
        r = await switch(phone, conv, "anthropic", "claude-opus-5")
        assert r["ok"] is False and r["error"] == "not_ready" and r["needs"] == "apikey"
        assert q.empty()
    finally:
        CHANNEL.unlisten(q)
    assert chat_model.chat_model(env.db, 1, conv) == {"provider_type": "subscription", "model_name": "gpt-6-sol"}


@pytest.mark.parametrize("state, needs", [({"installed": False, "loggedIn": None}, "install"),
                                          ({"installed": True, "loggedIn": False}, "login")])
async def test_a_cli_that_is_missing_or_logged_out_is_not_ready(env, monkeypatch, state, needs):
    monkeypatch.setattr(chat_model, "_cli_state", lambda family: state)
    phone = await pair_phone(env)
    conv = make_chat(env.db, stored=("openai", "gpt-5.5"))
    r = await switch(phone, conv, "subscription", "gpt-6-luna")
    assert r["error"] == "not_ready" and r["needs"] == needs
    assert chat_model.chat_model(env.db, 1, conv)["provider_type"] == "openai"


async def test_a_cli_that_is_ready_switches(env, monkeypatch):
    monkeypatch.setattr(chat_model, "_cli_state", lambda family: {"installed": True, "loggedIn": None})
    phone = await pair_phone(env)
    conv = make_chat(env.db, stored=("openai", "gpt-5.5"))
    r = await switch(phone, conv, "subscription", "gpt-6-luna")
    assert r["result"] == {"provider_type": "subscription", "model_name": "gpt-6-luna"}


async def test_a_local_model_needs_the_ollama_service(env, monkeypatch):
    monkeypatch.setattr(chat_model, "_ollama_up", lambda: False)
    phone = await pair_phone(env)
    conv = make_chat(env.db)
    r = await switch(phone, conv, "ollama", "llama3")
    assert r["error"] == "not_ready" and r["needs"] == "service"
    monkeypatch.setattr(chat_model, "_ollama_up", lambda: True)
    assert (await switch(phone, conv, "ollama", "llama3"))["result"]["provider_type"] == "ollama"


async def test_a_failed_notification_does_not_undo_or_fail_the_switch(env, monkeypatch):
    keyed(env)
    phone = await pair_phone(env)
    conv = make_chat(env.db)

    def boom(frame):
        raise RuntimeError("stream closed")

    monkeypatch.setattr(CHANNEL, "publish", boom)
    r = await switch(phone, conv)
    monkeypatch.undo()
    assert r["ok"] is True
    assert chat_model.chat_model(env.db, 1, conv)["model_name"] == "gpt-5.5"


async def test_a_running_turn_keeps_the_model_it_started_with(env):
    # A turn resolves its model once, when it starts (`turn_model`); a switch
    # after that lands on the next turn, as on the desktop.
    keyed(env)
    phone = await pair_phone(env)
    conv = make_chat(env.db, stored=("subscription", "gpt-6-sol"))
    started = chat_model.turn_model(env.db, 1, conv)
    await switch(phone, conv)
    assert started == ("subscription", "gpt-6-sol")
    assert chat_model.turn_model(env.db, 1, conv) == ("openai", "gpt-5.5")


# ── send_message {effort} ──────────────────────────────────────────────────

async def send(phone, conv, **extra):
    return await phone.request("send_message", chat_id=str(conv), text="hi", **extra)


async def test_send_message_without_effort_is_what_it_was(env):
    phone = await pair_phone(env)
    conv = make_chat(env.db, stored=("subscription", "claude-opus-5"))
    q = CHANNEL.listen()
    try:
        assert (await send(phone, conv))["result"] == {"status": "accepted"}
        assert (await send(phone, conv, effort=None))["result"] == {"status": "accepted"}
        frames = [q.get_nowait(), q.get_nowait()]
    finally:
        CHANNEL.unlisten(q)
    assert all("effort" not in f for f in frames)


@pytest.mark.parametrize("stored", [("subscription", "claude-opus-5"), ("subscription", "gpt-6-luna"),
                                    ("openai", "gpt-5.5"), ("subscription", "claude-haiku-4-5")])
async def test_every_level_the_registry_lists_for_the_chat_is_carried(env, stored):
    phone = await pair_phone(env)
    conv = make_chat(env.db, stored=stored)
    q = CHANNEL.listen()
    try:
        for level in levels(*stored):
            r = await send(phone, conv, effort=level)
            assert r["result"] == {"status": "accepted"}, (stored, level)
            assert q.get_nowait()["effort"] == level
    finally:
        CHANNEL.unlisten(q)


@pytest.mark.parametrize("stored, effort", [
    (("subscription", "claude-haiku-4-5"), "high"),
    (("subscription", "claude-opus-4-6"), "xhigh"),
    (("subscription", "gpt-6-luna"), "minimal"),
    (("subscription", "kimi-code/kimi-for-coding"), "low"),
    (("subscription", "claude-opus-5"), "turbo"),
    (("subscription", "claude-opus-5"), "HIGH"),
    (("subscription", "claude-opus-5"), " high"),
    (("subscription", "claude-opus-5"), ""),
    (("subscription", "claude-opus-5"), 3),
    (("subscription", "claude-opus-5"), True),
    (("subscription", "claude-opus-5"), ["high"]),
    (("subscription", "claude-opus-5"), {"level": "high"}),
])
async def test_an_effort_the_chats_model_does_not_accept_is_refused(env, stored, effort):
    phone = await pair_phone(env)
    conv = make_chat(env.db, stored=stored)
    q = CHANNEL.listen()
    try:
        r = await send(phone, conv, effort=effort)
        assert r["ok"] is False and r["error"] == "bad_effort", repr(effort)
        assert q.empty()
    finally:
        CHANNEL.unlisten(q)


async def test_effort_is_judged_against_the_model_the_chat_has_now(env):
    keyed(env)
    phone = await pair_phone(env)
    conv = make_chat(env.db, stored=("subscription", "claude-opus-5"))
    q = CHANNEL.listen()
    try:
        assert (await send(phone, conv, effort="max"))["result"] == {"status": "accepted"}
        await switch(phone, conv, "openai", "gpt-5.5")
        assert "max" not in levels("openai", "gpt-5.5")
        assert (await send(phone, conv, effort="max"))["error"] == "bad_effort"
    finally:
        CHANNEL.unlisten(q)


async def test_a_bad_effort_does_not_hide_the_other_refusals(env):
    phone = await pair_phone(env)
    conv = make_chat(env.db, stored=("subscription", "claude-opus-5"))
    assert (await send(phone, 999999, effort="high"))["error"] == "unknown_chat"
    r = await phone.request("send_message", chat_id=str(conv), text="  ", effort="high")
    assert r["error"] == "bad_text"


# ── the phone pick is the desktop pick ─────────────────────────────────────

def _save_route(db):
    router = create_config_router(db)
    return next(r for r in router.routes if r.path == "/save-ai-config").endpoint


async def test_a_new_chat_opens_on_the_model_a_phone_picked(env):
    keyed(env)
    env.db.save_ai_config(1, "subscription", "claude-opus-5", "")
    phone = await pair_phone(env)
    conv = make_chat(env.db, stored=("subscription", "gpt-6-sol"))
    assert (await switch(phone, conv))["ok"] is True
    fresh = env.db.create_conversation(1, "Fresh")
    assert chat_model.chat_model(env.db, 1, fresh) == {"provider_type": "openai", "model_name": "gpt-5.5"}
    got = (await phone.request("get_config", chat_id=str(fresh)))["result"]
    assert (got["provider_type"], got["model_name"]) == ("openai", "gpt-5.5")


async def test_the_phone_pick_and_the_desktop_pick_have_the_same_effects(env):
    keyed(env)
    phone = await pair_phone(env)
    desktop_chat = make_chat(env.db, "Desktop", stored=("subscription", "gpt-6-sol"))
    phone_chat = make_chat(env.db, "Phone", stored=("subscription", "gpt-6-sol"))
    bystander = make_chat(env.db, "Bystander", stored=("subscription", "gpt-6-luna"))

    def effects(conv):
        fresh = env.db.create_conversation(1, "Fresh")
        return {"chat": env.db.get_conversation_model(conv), "default": env.db.get_ai_config(1)[:2],
                "new chat": chat_model.chat_model(env.db, 1, fresh),
                "bystander": env.db.get_conversation_model(bystander)}

    env.db.save_ai_config(1, "subscription", "claude-opus-5", "")
    await _save_route(env.db)(AIConfigRequest(user_id=1, provider_type="openai", model_name="gpt-5.5",
                                              api_key="", conversation_id=desktop_chat), x_session_token="")
    via_desktop = effects(desktop_chat)

    env.db.save_ai_config(1, "subscription", "claude-opus-5", "")
    assert (await switch(phone, phone_chat))["ok"] is True
    via_phone = effects(phone_chat)

    assert via_phone == via_desktop
    assert via_phone["default"] == ("openai", "gpt-5.5") and via_phone["bystander"] == ("subscription", "gpt-6-luna")


async def test_a_refused_phone_pick_leaves_the_default_alone(env):
    env.db.save_ai_config(1, "subscription", "claude-opus-5", "")
    phone = await pair_phone(env)
    conv = make_chat(env.db, stored=("subscription", "gpt-6-sol"))
    assert (await switch(phone, conv, "anthropic", "claude-opus-5"))["error"] == "not_ready"
    assert (await switch(phone, conv, "nope", "x"))["error"] == "unknown_provider"
    assert (await switch(phone, conv, "openai", "gpt\n5"))["error"] == "bad_model"
    assert env.db.get_ai_config(1)[:2] == ("subscription", "claude-opus-5")


async def test_every_phone_hears_of_a_pick_whoever_made_it(env):
    keyed(env)
    picker = await pair_phone(env, "iPhone")
    other = await pair_phone(env, "iPad")
    conv = make_chat(env.db)

    await switch(picker, conv)
    for phone in (picker, other):
        heard = await phone.next_push(lambda m: m.get("type") == "chat_model_changed")
        assert heard == {"type": "chat_model_changed", "chat_id": str(conv), "provider_type": "openai",
                         "model_name": "gpt-5.5"}
        changed = await phone.next_push(lambda m: m.get("type") == "chat_changed")
        assert changed["chat"]["chat_id"] == str(conv) and changed["chat"]["model"] == "gpt-5.5"

    # The desktop's own pick reaches the phones the same way.
    await _save_route(env.db)(AIConfigRequest(user_id=1, provider_type="subscription", model_name="gpt-6-sol",
                                              api_key="", conversation_id=conv), x_session_token="")
    for phone in (picker, other):
        heard = await phone.next_push(lambda m: m.get("type") == "chat_model_changed")
        assert (heard["provider_type"], heard["model_name"]) == ("subscription", "gpt-6-sol")


async def test_nobody_is_told_of_a_refused_pick(env):
    phone = await pair_phone(env)
    conv = make_chat(env.db)
    await switch(phone, conv, "anthropic", "claude-opus-5")
    with pytest.raises(asyncio.TimeoutError):
        await phone.next_push(lambda m: m.get("type") == "chat_model_changed", timeout=0.4)


async def test_the_bridge_listens_to_picks_only_while_it_is_on(env):
    assert env.bridge._pick_listener not in chat_model._pick_listeners
    await pair_phone(env)
    assert env.bridge._pick_listener in chat_model._pick_listeners
    await env.bridge.disable()
    assert env.bridge._pick_listener not in chat_model._pick_listeners


async def test_a_listener_that_fails_does_not_undo_the_pick(env):
    keyed(env)
    conv = make_chat(env.db)

    def boom(*args):
        raise RuntimeError("listener broke")

    chat_model.add_pick_listener(boom)
    try:
        result = chat_model.pick_chat_model(env.db, 1, conv, "openai", "gpt-5.5")
    finally:
        chat_model.remove_pick_listener(boom)
    assert result == {"provider_type": "openai", "model_name": "gpt-5.5"}
    assert env.db.get_conversation_model(conv) == ("openai", "gpt-5.5")
    assert env.db.get_ai_config(1)[:2] == ("openai", "gpt-5.5")


# ── a pick is two writes, and the key comes first ──────────────────────────

def _fail(*args, **kwargs):
    raise RuntimeError("database is locked")


async def test_a_failing_key_write_moves_neither_the_chat_nor_the_default(env, monkeypatch):
    env.db.save_ai_config(1, "subscription", "claude-opus-5", "")
    phone = await pair_phone(env)
    conv = make_chat(env.db, stored=("subscription", "gpt-6-sol"))
    monkeypatch.setattr(env.db, "save_api_key", _fail)
    with pytest.raises(RuntimeError):
        await _save_route(env.db)(AIConfigRequest(user_id=1, provider_type="openai", model_name="gpt-5.5",
                                                  api_key="sk-new", conversation_id=conv), x_session_token="")
    assert env.db.get_conversation_model(conv) == ("subscription", "gpt-6-sol")
    assert env.db.get_ai_config(1)[:2] == ("subscription", "claude-opus-5")
    with pytest.raises(asyncio.TimeoutError):
        await phone.next_push(lambda m: m.get("type") == "chat_model_changed", timeout=0.4)


async def test_the_chat_row_changed_then_the_default_write_failed_phones_are_still_told(env, monkeypatch):
    keyed(env)
    phone = await pair_phone(env)
    conv = make_chat(env.db, stored=("subscription", "gpt-6-sol"))
    monkeypatch.setattr(env.db, "save_ai_config", _fail)
    r = await switch(phone, conv)
    assert r["ok"] is False and r["error"] == "internal"
    assert env.db.get_conversation_model(conv) == ("openai", "gpt-5.5")
    heard = await phone.next_push(lambda m: m.get("type") == "chat_model_changed")
    assert (heard["chat_id"], heard["model_name"]) == (str(conv), "gpt-5.5")
    # What the phone re-reads is what the chat really has.
    assert (await phone.request("get_config", chat_id=str(conv)))["result"]["model_name"] == "gpt-5.5"


async def test_the_renderer_hears_of_a_changed_chat_once_when_the_default_write_fails(env, monkeypatch):
    keyed(env)
    phone = await pair_phone(env)
    conv = make_chat(env.db, stored=("subscription", "gpt-6-sol"))
    monkeypatch.setattr(env.db, "save_ai_config", _fail)
    q = CHANNEL.listen()
    try:
        r = await switch(phone, conv)
        assert r["ok"] is False and r["error"] == "internal"
        frame = q.get_nowait()
        assert q.empty()
    finally:
        CHANNEL.unlisten(q)
    assert (frame["type"], frame["conversation_id"], frame["provider_type"], frame["model_name"]) == (
        "chat_model_changed", conv, "openai", "gpt-5.5")


@pytest.mark.parametrize("fail_after_store", [False, True])
async def test_cancelled_model_pick_still_notifies_the_renderer_once(env, monkeypatch, fail_after_store):
    from types import SimpleNamespace

    conv = make_chat(env.db, stored=("subscription", "gpt-6-sol"))
    started = asyncio.Event()
    finished = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    picked = {"provider_type": "openai", "model_name": "gpt-5.5"}

    def pick(*args, on_chat_stored, **kwargs):
        loop.call_soon_threadsafe(started.set)
        try:
            assert release.wait(2), "worker was not released"
            on_chat_stored(picked)
            if fail_after_store:
                raise RuntimeError("default write failed")
            return picked
        finally:
            loop.call_soon_threadsafe(finished.set)

    monkeypatch.setattr(chat_model, "pick_chat_model", pick)
    q = CHANNEL.listen()
    task = asyncio.create_task(env.bridge.rpc.set_model(
        SimpleNamespace(device_label="iPhone"),
        {"chat_id": conv, **picked}, "r"))
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
        task.cancel()
        await asyncio.sleep(0)
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.wait_for(finished.wait(), timeout=2)
        frame = q.get_nowait()
        assert q.empty()
        assert (frame["type"], frame["conversation_id"], frame["provider_type"], frame["model_name"]) == (
            "chat_model_changed", conv, "openai", "gpt-5.5")
    finally:
        release.set()
        if not task.done():
            task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        await asyncio.wait_for(finished.wait(), timeout=2)
        CHANNEL.unlisten(q)


@pytest.mark.parametrize("cancel_count", [2, 3])
@pytest.mark.parametrize("fail_after_store", [False, True])
async def test_repeatedly_cancelled_model_pick_still_notifies_the_renderer_once(
        env, monkeypatch, cancel_count, fail_after_store):
    from types import SimpleNamespace

    conv = make_chat(env.db, stored=("subscription", "gpt-6-sol"))
    started = asyncio.Event()
    finished = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    picked = {"provider_type": "openai", "model_name": "gpt-5.5"}
    stored = []
    workers = []
    to_thread = asyncio.to_thread

    async def track_worker(*args, **kwargs):
        workers.append(asyncio.current_task())
        return await to_thread(*args, **kwargs)

    def pick(*args, on_chat_stored, **kwargs):
        loop.call_soon_threadsafe(started.set)
        try:
            assert release.wait(2), "worker was not released"
            on_chat_stored(picked)
            stored.append(picked)
            if fail_after_store:
                raise RuntimeError("default write failed")
            return picked
        finally:
            loop.call_soon_threadsafe(finished.set)

    monkeypatch.setattr(asyncio, "to_thread", track_worker)
    monkeypatch.setattr(chat_model, "pick_chat_model", pick)
    q = CHANNEL.listen()
    task = asyncio.create_task(env.bridge.rpc.set_model(
        SimpleNamespace(device_label="iPhone"),
        {"chat_id": conv, **picked}, "r"))
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
        for _ in range(cancel_count):
            task.cancel()
            await asyncio.sleep(0)
        # Let a forwarded cancellation reach the handler before releasing the thread.
        await asyncio.sleep(0)
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.wait_for(finished.wait(), timeout=2)
        assert task.cancelled()
        assert stored == [picked]
        frame = q.get_nowait()
        assert q.empty()
        assert (frame["type"], frame["conversation_id"], frame["provider_type"], frame["model_name"]) == (
            "chat_model_changed", conv, "openai", "gpt-5.5")
        assert len(workers) == 1 and workers[0].done() and not workers[0].cancelled()
    finally:
        release.set()
        if not task.done():
            task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        await asyncio.wait_for(finished.wait(), timeout=2)
        CHANNEL.unlisten(q)


def test_pick_chat_model_reports_the_stored_chat_before_the_default_write(env, monkeypatch):
    keyed(env)
    conv = make_chat(env.db)
    stored = []
    monkeypatch.setattr(env.db, "save_ai_config", _fail)
    with pytest.raises(RuntimeError, match="database is locked"):
        chat_model.pick_chat_model(env.db, 1, conv, "openai", "gpt-5.5", on_chat_stored=stored.append)
    assert stored == [{"provider_type": "openai", "model_name": "gpt-5.5"}]
    monkeypatch.undo()
    with pytest.raises(chat_model.ChatModelError):
        chat_model.pick_chat_model(env.db, 1, conv, "nope", "x", on_chat_stored=stored.append)
    assert len(stored) == 1


def test_pick_chat_model_tells_listeners_once_when_the_default_write_raises(env, monkeypatch):
    keyed(env)
    conv = make_chat(env.db)
    calls = []
    listener = lambda *a: calls.append(a)  # noqa: E731
    chat_model.add_pick_listener(listener)
    monkeypatch.setattr(env.db, "save_ai_config", _fail)
    try:
        with pytest.raises(RuntimeError, match="database is locked"):
            chat_model.pick_chat_model(env.db, 1, conv, "openai", "gpt-5.5")
    finally:
        chat_model.remove_pick_listener(listener)
    assert calls == [(conv, "openai", "gpt-5.5")]


def test_a_refused_pick_tells_no_listener(env):
    calls = []
    listener = lambda *a: calls.append(a)  # noqa: E731
    chat_model.add_pick_listener(listener)
    conv = make_chat(env.db)
    try:
        with pytest.raises(chat_model.ChatModelError):
            chat_model.pick_chat_model(env.db, 1, conv, "nope", "x")
    finally:
        chat_model.remove_pick_listener(listener)
    assert calls == []


# ── the default a new chat opens on ────────────────────────────────────────

async def test_a_desktop_pick_with_no_chat_reaches_phones(env):
    env.db.save_ai_config(1, "subscription", "claude-opus-5", "")
    unstored = env.db.create_conversation(1, "nothing stored")
    first = await pair_phone(env, "iPhone")
    second = await pair_phone(env, "iPad")
    assert (await first.request("get_config", chat_id=str(unstored)))["result"]["model_name"] == "claude-opus-5"

    await _save_route(env.db)(AIConfigRequest(user_id=1, provider_type="subscription", model_name="gpt-6-luna",
                                              api_key=""), x_session_token="")
    for phone in (first, second):
        heard = await phone.next_push(lambda m: m.get("type") == "default_model_changed")
        assert heard == {"type": "default_model_changed", "provider_type": "subscription",
                         "model_name": "gpt-6-luna"}
    assert (await first.request("get_config", chat_id=str(unstored)))["result"]["model_name"] == "gpt-6-luna"


def test_a_refused_default_pick_writes_nothing_and_tells_no_listener(env):
    env.db.save_ai_config(1, "subscription", "claude-opus-5", "")
    calls = []
    listener = lambda *a: calls.append(a)  # noqa: E731
    chat_model.add_pick_listener(listener)
    try:
        with pytest.raises(chat_model.ChatModelError):
            chat_model.pick_default_model(env.db, 1, "nope", "x")
        assert chat_model.pick_default_model(env.db, 1, "openai", "gpt-5.5") == {
            "provider_type": "openai", "model_name": "gpt-5.5"}
    finally:
        chat_model.remove_pick_listener(listener)
    assert calls == [(None, "openai", "gpt-5.5")]
    assert env.db.get_ai_config(1)[:2] == ("openai", "gpt-5.5")


async def test_a_default_only_pick_is_not_a_chat_change(env):
    phone = await pair_phone(env)
    conv = make_chat(env.db, stored=("subscription", "gpt-6-sol"))
    await _save_route(env.db)(AIConfigRequest(user_id=1, provider_type="subscription", model_name="gpt-6-luna",
                                              api_key=""), x_session_token="")
    await phone.next_push(lambda m: m.get("type") == "default_model_changed")
    with pytest.raises(asyncio.TimeoutError):
        await phone.next_push(lambda m: m.get("type") in ("chat_model_changed", "chat_changed"), timeout=0.4)
    assert env.db.get_conversation_model(conv) == ("subscription", "gpt-6-sol")


# ── the plan lock ──────────────────────────────────────────────────────────

LOCKED_COPILOT = "copilot-claude-sonnet-5"


@pytest.fixture
def auto_only_copilot(monkeypatch):
    import providers.oneshot_cli as oc
    monkeypatch.setattr(oc, "resolve_cli_cmd", lambda cli: [cli])
    monkeypatch.setattr(oc, "get_named_models_cap", lambda cli: False if cli == "copilot" else None)
    monkeypatch.setattr(oc, "installed_clis", lambda *a, **k: {"copilot": True, "claude": True, "codex": True})


def _desktop_locked(env, monkeypatch, cli):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    monkeypatch.setenv("UNITYAI_ALLOW_NO_TOKEN", "1")
    app = FastAPI()
    app.include_router(create_config_router(env.db))
    with TestClient(app) as c:
        return {m["id"] for m in c.get(f"/cli-models/{cli}", headers={"X-Session-Token": ""}).json()["models"]
                if m.get("disabled")}


async def test_the_phone_catalog_carries_the_desktops_plan_lock(env, auto_only_copilot, monkeypatch):
    router = create_config_router(env.db)
    env.bridge.list_models = router.list_models
    phone = await pair_phone(env)
    catalog = (await phone.request("list_models", timeout=20))["result"]
    locked = {m["id"] for m in catalog["subscription"] if m.get("disabled")}
    assert locked == _desktop_locked(env, monkeypatch, "copilot")
    assert LOCKED_COPILOT in locked and "copilot-auto" not in locked
    assert all(m.get("disabled_reason") == "plan" for m in catalog["subscription"] if m.get("disabled"))
    # Codex and the other CLIs are never locked here.
    assert not any(m.get("disabled") for m in catalog["subscription"] if not m["id"].startswith("copilot-"))


async def test_the_catalog_has_no_lock_when_the_plan_is_unknown_or_open(env, monkeypatch):
    import providers.oneshot_cli as oc
    for cap in (None, True):
        monkeypatch.setattr(oc, "get_named_models_cap", lambda cli, cap=cap: cap)
        catalog = await create_config_router(env.db).list_models(None)
        assert not any(m.get("disabled") for m in catalog["subscription"]), cap


async def test_a_plan_locked_model_is_refused_and_moves_nothing(env, auto_only_copilot):
    env.bridge.plan_locked = create_config_router(env.db).plan_locked
    env.db.save_ai_config(1, "subscription", "claude-opus-5", "")
    phone = await pair_phone(env)
    conv = make_chat(env.db, stored=("subscription", "claude-opus-5"))
    r = await switch(phone, conv, "subscription", LOCKED_COPILOT)
    assert r["ok"] is False and r["error"] == "plan_locked"
    assert env.db.get_conversation_model(conv) == ("subscription", "claude-opus-5")
    assert env.db.get_ai_config(1)[:2] == ("subscription", "claude-opus-5")
    with pytest.raises(asyncio.TimeoutError):
        await phone.next_push(lambda m: m.get("type") == "chat_model_changed", timeout=0.4)


async def test_a_model_the_plan_allows_is_still_picked(env, auto_only_copilot):
    env.bridge.plan_locked = create_config_router(env.db).plan_locked
    phone = await pair_phone(env)
    conv = make_chat(env.db, stored=("subscription", "claude-opus-5"))
    assert (await switch(phone, conv, "subscription", "copilot-auto"))["ok"] is True
    assert (await switch(phone, conv, "subscription", "gpt-6-luna"))["ok"] is True


@pytest.mark.parametrize("spelling", ["Copilot-claude-sonnet-5", "COPILOT-claude-sonnet-5"])
async def test_a_differently_cased_locked_id_is_refused_like_the_lowercase_one(env, auto_only_copilot, spelling):
    # The runner lower-cases the id to pick the CLI, so this id runs on copilot.
    assert chat_model.subscription_family(spelling) == "copilot"
    env.bridge.plan_locked = create_config_router(env.db).plan_locked
    phone = await pair_phone(env)
    conv = make_chat(env.db, stored=("subscription", "claude-opus-5"))
    r = await switch(phone, conv, "subscription", spelling)
    assert r["ok"] is False and r["error"] == "plan_locked", r
    assert env.db.get_conversation_model(conv) == ("subscription", "claude-opus-5")


def test_plan_locked_reads_the_family_the_runner_dispatches_on(env, monkeypatch):
    import providers.oneshot_cli as oc
    monkeypatch.setattr(oc, "get_named_models_cap", lambda cli: False if cli == "cursor" else None)
    locked = create_config_router(env.db).plan_locked
    assert locked("subscription", "Cursor-gpt-5") is True
    assert locked("subscription", "cursor-gpt-5") is True
    assert locked("subscription", "cursor-auto") is False
    assert locked("subscription", "Copilot-gpt-5") is False  # copilot's cap is unknown here


@pytest.mark.parametrize("model,expected", [
    ("cursor-auto", False), ("Cursor-Auto", False), ("COPILOT-AUTO", False),
    ("cursor-gpt-x", True),
])
def test_locked_plans_allow_auto_regardless_of_case(env, monkeypatch, model, expected):
    import providers.oneshot_cli as oc

    monkeypatch.setattr(oc, "get_named_models_cap", lambda cli: False)
    assert create_config_router(env.db).plan_locked("subscription", model) is expected


def test_plan_locked_follows_the_same_function_as_the_desktop_list(env, auto_only_copilot):
    locked = create_config_router(env.db).plan_locked
    assert locked("subscription", LOCKED_COPILOT) is True
    assert locked("subscription", "cursor-auto") is False  # cursor's cap is unknown here
    assert locked("subscription", "copilot-auto") is False
    assert locked("openai", LOCKED_COPILOT) is False
    assert locked(None, None) is False and locked("subscription", 7) is False


async def test_a_bridge_without_the_plan_lock_refuses_every_pick(env, auto_only_copilot):
    env.bridge.plan_locked = None
    phone = await pair_phone(env)
    conv = make_chat(env.db, stored=("subscription", "claude-opus-5"))
    q = CHANNEL.listen()
    try:
        for model in (LOCKED_COPILOT, "copilot-auto", "gpt-6-luna"):
            r = await switch(phone, conv, "subscription", model)
            assert r["ok"] is False and r["error"] == "unavailable", r
        assert q.empty()
    finally:
        CHANNEL.unlisten(q)
    assert env.db.get_conversation_model(conv) == ("subscription", "claude-opus-5")


def _main_config_router_wiring():
    """{RemoteBridge keyword: config-router attribute} as main.py builds the bridge."""
    import ast
    from pathlib import Path
    tree = ast.parse((Path(__file__).resolve().parents[1] / "app" / "main.py").read_text(encoding="utf-8"))
    call = next(n for n in ast.walk(tree)
                if isinstance(n, ast.Call) and getattr(n.func, "id", None) == "RemoteBridge")
    return {kw.arg: kw.value.attr for kw in call.keywords
            if isinstance(kw.value, ast.Attribute) and getattr(kw.value.value, "id", None) == "_config_router"}


async def test_the_bridge_main_builds_refuses_a_plan_locked_model(env, auto_only_copilot):
    from types import SimpleNamespace
    from remote.bridge import RemoteBridge
    from remote.rpc import RpcError
    wiring = _main_config_router_wiring()
    assert {"list_models", "plan_locked"} <= set(wiring), wiring
    router = create_config_router(env.db)
    bridge = RemoteBridge(env.db, **{kw: getattr(router, attr) for kw, attr in wiring.items()})
    conv = make_chat(env.db, stored=("subscription", "claude-opus-5"))
    session = SimpleNamespace(device_label="iPhone")
    request = {"chat_id": conv, "provider_type": "subscription", "model_name": LOCKED_COPILOT}
    with pytest.raises(RpcError) as refused:
        await bridge.rpc.set_model(session, request, "r")
    assert refused.value.error == "plan_locked"
    assert env.db.get_conversation_model(conv) == ("subscription", "claude-opus-5")
    picked = await bridge.rpc.set_model(session, {**request, "model_name": "copilot-auto"}, "r")
    assert picked == {"provider_type": "subscription", "model_name": "copilot-auto"}
