"""Images and files an agent shares in a chat: `show_image` / `send_file` post here,
the renderer (desktop or paired browser) reads metadata or bytes back."""
import asyncio
import logging
import os
import re
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.routing import APIRoute

import chat_files
import pdf_preview
from auth_utils import _check_token, require_conversation_owner
from remote import desktop_channel

logger = logging.getLogger(__name__)

_STREAM_CHUNK = 64 * 1024
_NO_STORE = {"Cache-Control": "no-store"}


def _content_disposition(name: str) -> str:
    """RFC 6266 attachment header with ASCII fallback and UTF-8 filename*."""
    clean = re.sub(r"[\x00-\x1f\x7f/\\]+", "_", (name or "").strip()).replace('"', "'")
    if not clean:
        clean = "file"
    ascii_fallback = re.sub(r"[^A-Za-z0-9._ -]", "_", clean).strip(" .") or "file"
    encoded = quote(clean, safe="")
    return f'attachment; filename="{ascii_fallback}"; filename*=UTF-8\'\'{encoded}'


def _attachment_headers(name: str) -> dict[str, str]:
    return {
        "Cache-Control": "private, max-age=3600",
        "X-Content-Type-Options": "nosniff",
        "Content-Disposition": _content_disposition(name),
        "Content-Security-Policy": "default-src 'none'; sandbox",
    }


def _file_chunks(path: str):
    # Starlette may abandon a suspended iterator on disconnect. Never hold a
    # Windows file handle across a yield, including while waiting for the phone.
    offset = 0
    while True:
        with open(path, "rb") as f:
            f.seek(offset)
            chunk = f.read(_STREAM_CHUNK)
        if not chunk:
            return
        offset += len(chunk)
        yield chunk


class _ChatFilesRoute(APIRoute):
    def get_route_handler(self):
        handle = super().get_route_handler()

        async def with_uncached_refusals(request: Request):
            try:
                return await handle(request)
            except HTTPException as refusal:
                refusal.headers = {**(refusal.headers or {}), **_NO_STORE}
                raise
            except RequestValidationError as refusal:
                response = await request_validation_exception_handler(request, refusal)
                response.headers.update(_NO_STORE)
                return response

        return with_uncached_refusals


def create_chat_files_router(db):
    router = APIRouter(route_class=_ChatFilesRoute)

    @router.post("/chat-files")
    async def add_chat_file(body: dict, x_session_token: str = Header(alias="X-Session-Token", default="")):
        # The token comes before any body check: a caller without one learns nothing about the body rules.
        _check_token(x_session_token)
        conv_id = body.get("conversation_id")
        if type(conv_id) is not int:
            raise HTTPException(status_code=422, detail="conversation_id gerekli")
        kind = body.get("kind", chat_files.KIND_IMAGE)
        if kind not in chat_files.KINDS:
            raise HTTPException(status_code=422, detail="Geçersiz dosya türü.")
        require_conversation_owner(db, x_session_token, conv_id)
        # A side chat is read-only by design: it shows/sends nothing to the user.
        if db.get_side_of(conv_id) is not None:
            detail = ("Yan sohbet salt okunur; dosya gönderilemez."
                      if kind == chat_files.KIND_FILE
                      else "Yan sohbet salt okunur; görüntü gösterilemez.")
            raise HTTPException(status_code=403, detail=detail)
        record, reason = await asyncio.to_thread(
            chat_files.add_file, db, conv_id, body.get("path"), body.get("caption"), True, kind)
        if record is None:
            # The chat was deleted while the file was being stored: nothing is kept.
            raise HTTPException(
                status_code=404 if reason == "gone" else 400,
                detail=chat_files.reason_message(reason, kind))
        content = chat_files.markdown(record)
        message_id, created_at = record["message_id"], record["created_at"]
        # Owner-checked per stream in /wake-stream-all; no renderer listening is
        # fine, the row is stored and shows on the next read.
        desktop_channel.CHANNEL.publish({
            "type": chat_files.FRAME_TYPE, "conversation_id": conv_id,
            "message": {"id": message_id, "role": "assistant", "content": content, "created_at": created_at}})
        return {
            "id": record["id"], "message_id": message_id, "kind": record["kind"],
            "name": record["name"], "size": record["size"], "mime": record["mime"],
        }

    @router.get("/chat-files/{file_id}/meta")
    async def get_chat_file_meta(file_id: str, x_session_token: str = Header(alias="X-Session-Token", default="")):
        _check_token(x_session_token)
        record = chat_files.get_file(db, file_id)
        if record is None:
            raise HTTPException(status_code=404, detail="Dosya bulunamadı")
        require_conversation_owner(db, x_session_token, record["conversation_id"])
        mime = record["mime"]
        inline_ok = None
        try:
            if record["kind"] == chat_files.KIND_FILE:
                mime, inline_ok = await asyncio.to_thread(chat_files.stored_file_metadata, db.db_path, record)
            elif not os.path.isfile(chat_files.file_path(db.db_path, record)):
                raise FileNotFoundError
        except OSError:
            raise HTTPException(status_code=404, detail="Dosya bulunamadı")
        return JSONResponse(
            content={
                "id": record["id"],
                "name": record["name"] or "file",
                "caption": record["caption"] or "",
                "mime": mime,
                "size": record["size"],
                "kind": record["kind"],
                **({"inline_ok": inline_ok} if inline_ok is not None else {}),
            },
            headers={"Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"},
        )

    async def _serve_file(file_id: str, max_bytes: Optional[int], x_session_token: str):
        _check_token(x_session_token)
        record = chat_files.get_file(db, file_id)
        if record is None:
            raise HTTPException(status_code=404, detail="Görüntü bulunamadı")
        require_conversation_owner(db, x_session_token, record["conversation_id"])
        if record["kind"] == chat_files.KIND_FILE:
            try:
                stored, size, mime = await asyncio.to_thread(chat_files.stored_file_details, db.db_path, record)
            except OSError:
                raise HTTPException(status_code=404, detail="Dosya bulunamadı")
            mime = re.sub(r"[\r\n]+", "", mime)
            headers = _attachment_headers(record.get("name") or "file")
            headers["Content-Length"] = str(size)
            return StreamingResponse(_file_chunks(stored), media_type=mime, headers=headers)
        data, mime = await asyncio.to_thread(chat_files.read_image, db, record, max_bytes)
        if data is None:
            if max_bytes is not None:
                raise HTTPException(status_code=413, detail="Görüntü istenen boyuta sığmıyor")
            raise HTTPException(status_code=404, detail="Görüntü bulunamadı")
        return Response(content=data, media_type=mime, headers={
            "Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"})

    async def _preview_pdf(file_id, page, width, max_bytes, token):
        _check_token(token)
        record = chat_files.get_file(db, file_id)
        if record is None:
            raise HTTPException(status_code=404, detail="Dosya bulunamadı")
        require_conversation_owner(db, token, record["conversation_id"])
        if page is not None:
            digits = page.lstrip("0")
            if not re.fullmatch(r"[0-9]{1,10}", digits):
                raise HTTPException(status_code=404, detail="page_not_found")
            page = int(digits)

        def preview():
            path = chat_files.stored_pdf_path(db.db_path, record)
            return pdf_preview.preview(path, page, width, max_bytes)

        try:
            data, error = await asyncio.to_thread(preview)
        except OSError:
            raise HTTPException(status_code=404, detail="Dosya bulunamadı")
        return record, data, error

    @router.get("/chat-files/{file_id}/pdf")
    async def get_chat_pdf(file_id: str, x_session_token: str = Header(alias="X-Session-Token", default="")):
        record, pages, error = await _preview_pdf(file_id, None, pdf_preview.DEFAULT_WIDTH, None, x_session_token)
        headers = _attachment_headers(os.path.splitext(record["name"])[0] + ".json")
        if error:
            headers.update(_NO_STORE)
            return JSONResponse({"error": error}, headers=headers)
        return JSONResponse({"pages": pages}, headers=headers)

    @router.get("/chat-files/{file_id}/pdf/{page}")
    async def get_chat_pdf_page(file_id: str, page: str, width: int = Query(default=pdf_preview.DEFAULT_WIDTH),
                                max_bytes: Optional[int] = Query(default=None, ge=1),
                                x_session_token: str = Header(alias="X-Session-Token", default="")):
        record, data, error = await _preview_pdf(file_id, page, width, max_bytes, x_session_token)
        if error:
            status = {"page_not_found": 404, "busy": 503}.get(error, 422)
            raise HTTPException(status_code=status, detail=error)
        name = os.path.splitext(record["name"])[0]
        return Response(data, media_type="image/jpeg", headers=_attachment_headers(f"{name}-{page.lstrip('0')}.jpg"))

    @router.get("/chat-files/{file_id}")
    async def get_chat_file(file_id: str, max_bytes: Optional[int] = Query(default=None, ge=1),
                            x_session_token: str = Header(alias="X-Session-Token", default="")):
        return await _serve_file(file_id, max_bytes, x_session_token)

    @router.get("/chat-files/{file_id}/stream")
    async def stream_chat_file(file_id: str, max_bytes: Optional[int] = Query(default=None, ge=1),
                               x_session_token: str = Header(alias="X-Session-Token", default="")):
        return await _serve_file(file_id, max_bytes, x_session_token)

    return router
