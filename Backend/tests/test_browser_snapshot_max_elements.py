"""browser_snapshot forwards max_elements to the host, and the gateway keeps it in the command contract."""
import asyncio

from browser_use import gateway, server
from browser_use.server import BrowserServer


class Fake:
    def __init__(self):
        self.calls = []

    async def command(self, tool, args, conversation_id):
        self.calls.append((tool, args, conversation_id))
        return {"ok": True, "text": '{"ok": true}'}


def call(arguments):
    fake = Fake()

    async def go():
        return await server.create_server(BrowserServer(command=fake.command, conversation_id=3)).call_tool("browser_snapshot", arguments)

    result = asyncio.run(go())
    assert result.is_error is False
    return fake.calls


def test_max_elements_passes_through_alone_and_with_max_chars():
    assert call({"max_elements": 40}) == [("browser_snapshot", {"max_elements": 40}, 3)]
    assert call({"max_chars": 500, "max_elements": 40}) == [("browser_snapshot", {"max_chars": 500, "max_elements": 40}, 3)]
    assert call({}) == [("browser_snapshot", {}, 3)]
    assert call({"full": True}) == [("browser_snapshot", {"full": True}, 3)]


def test_gateway_forwards_max_elements_to_the_host():
    assert "max_elements" in gateway._ARGS["snapshot"]
    assert "max_chars" in gateway._ARGS["snapshot"]
    for op in ("snapshot", "screenshot"):
        assert "full" in gateway._ARGS[op]


def test_screenshot_defaults_to_preview_and_forwards_full():
    fake = Fake()
    mcp = server.create_server(BrowserServer(command=fake.command, conversation_id=3))
    for args in ({}, {"full": True}):
        asyncio.run(mcp.call_tool("browser_screenshot", args))
        assert fake.calls[-1] == ("browser_screenshot", args, 3)
