"""`show_image` and `send_file`: lets an agent show an image or hand any file to the user in chat.

Only carries the calls: the backend's `POST /chat-files` checks the file, keeps a
copy for the chat and adds the picture or file card to it, and words every refusal.
The chat comes from GAMACHINE_CONVERSATION_ID, never from the model. Like the mailbox
tools, this file imports nothing from `agentic`, so the mail server stays light.
"""
import logging

import httpx
from mcp.server.mcpserver import MCPServer

from spawn_env import read_only_refusal
from unity_ai_mcp.approval_bridge import BACKEND_URL, _conversation_id_from_env, _get_headers
from unity_ai_mcp.tools.mailbox_tools import _NO_CHAT, _detail

logger = logging.getLogger(__name__)

SHOWN = "Gösterildi."
SENT = "Gönderildi."
_UNREACHABLE = "Gamachine'e ulaşılamadı; görüntü gösterilemedi."
_UNREACHABLE_FILE = "Gamachine'e ulaşılamadı; dosya gönderilemedi."


async def post_show_image(conversation_id: int, path: str, caption: str = "") -> str:
    """Ask the backend to show the image in that chat; the answer is what the model is told."""
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                f"{BACKEND_URL}/chat-files", headers=_get_headers(),
                json={"conversation_id": conversation_id, "path": path, "caption": caption})
    except Exception as e:
        logger.warning("[show_image] failed: %s", e)
        return _UNREACHABLE
    return SHOWN if resp.status_code == 200 else _detail(resp)


async def post_send_file(conversation_id: int, path: str, caption: str = "") -> str:
    """Ask the backend to share a file in that chat; the answer is what the model is told."""
    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(
                f"{BACKEND_URL}/chat-files", headers=_get_headers(),
                json={"conversation_id": conversation_id, "path": path, "caption": caption, "kind": "file"})
    except Exception as e:
        logger.warning("[send_file] failed: %s", e)
        return _UNREACHABLE_FILE
    return SENT if resp.status_code == 200 else _detail(resp)


async def show_image(path: str, caption: str = "") -> str:
    if (refusal := read_only_refusal()) is not None:
        return refusal
    conversation_id = _conversation_id_from_env()
    if conversation_id is None:
        return _NO_CHAT
    return await post_show_image(conversation_id, path, caption)


async def send_file(path: str, caption: str = "") -> str:
    if (refusal := read_only_refusal()) is not None:
        return refusal
    conversation_id = _conversation_id_from_env()
    if conversation_id is None:
        return _NO_CHAT
    return await post_send_file(conversation_id, path, caption)


def register_show_tools(mcp: MCPServer) -> None:
    @mcp.tool(name="show_image")
    async def show_image_tool(path: str, caption: str = "") -> str:
        """Bir görüntü dosyasını kullanıcıya bu sohbetin içinde satır içi gösterir (oyun ekran görüntüsü, ürettiğin efekt vb.).
        path: dosyanın tam (mutlak) yolu; png, jpg, gif ya da webp, en fazla 20 MB.
        caption: görüntünün altında görünecek kısa açıklama (isteğe bağlı).
        Görüntü göstermek için bunu kullan; görüntü dışındaki dosyalar için (HTML, ses, zip, PDF, metin vb.) send_file kullan."""
        return await show_image(path, caption)

    @mcp.tool(name="send_file")
    async def send_file_tool(path: str, caption: str = "") -> str:
        """Herhangi bir dosyayı kullanıcıya bu sohbetin içinde indirilebilir kart olarak gönderir (HTML, ses, zip, PDF, metin, rapor vb.).
        path: dosyanın tam (mutlak) yolu; en fazla 30 MB.
        caption: dosya kartında görünecek kısa açıklama (isteğe bağlı).
        Görüntüleri sohbette satır içi göstermek için show_image kullan; görüntü dışındaki dosyalar ya da kullanıcının indirip açacağı dosyalar için dosya yolunu metne yazmak yerine send_file kullan."""
        return await send_file(path, caption)
