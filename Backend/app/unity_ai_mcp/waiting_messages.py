"""Last step of a Gamachine stdio tool call, outside the tool implementation."""
import logging

import httpx
from mcp.types import TextContent

from unity_ai_mcp.approval_bridge import BACKEND_URL, _conversation_id_from_env, _get_headers


def install(server):
    cid = _conversation_id_from_env()
    if not cid:
        return server
    call = server.call_tool

    async def with_messages(*args, **kwargs):
        result = await call(*args, **kwargs)
        if isinstance(getattr(result, "content", None), list):
            try:
                async with httpx.AsyncClient(timeout=5, trust_env=False) as client:
                    url = f"{BACKEND_URL}/mcp-waiting/{cid}"
                    headers = _get_headers()
                    response = await client.post(url, headers=headers)
                    body = response.json() if response.is_success else {}
                    if body.get("frame"):
                        block = TextContent(type="text", text=body["frame"])
                        params = {"offer": body["offer"]}
                        try:
                            response = await client.post(url, params=params, headers=headers)
                        except (httpx.TransportError, TimeoutError):
                            # The backend may already have committed the first request.
                            response = await client.post(url, params=params, headers=headers)
                        if response.is_success and response.json().get("confirmed"):
                            result.content.append(block)
            except (httpx.HTTPError, TimeoutError, ValueError):
                logging.getLogger(__name__).warning("Message handover unavailable for chat %s", cid)
        return result

    server.call_tool = with_messages
    return server
