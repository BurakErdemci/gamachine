from typing import List, Literal, Optional
from pydantic import BaseModel, Field, field_validator


class AIConfigRequest(BaseModel):
    user_id: int
    provider_type: str
    model_name: str
    api_key: str
    # The chat on screen when the model was picked: it gets the model too.
    conversation_id: Optional[int] = None


class RenameRequest(BaseModel):
    title: str


class HiddenRequest(BaseModel):
    hidden: bool


class APIKeySaveRequest(BaseModel):
    provider_type: str
    api_key: str


class NewConversationRequest(BaseModel):
    user_id: int
    title: str = "Yeni Sohbet"
    workspace: Optional[str] = Field(default=None, max_length=4096)


class ChatRequest(BaseModel):
    # Sınırlar yerel bir uç için de gerekli: gövde doğrudan süreç belleğine, oradan
    # prompt'a giriyor; sınırsız girdi hem RAM'i hem sağlayıcı isteğini şişiriyor.
    # Sayıların gerekçesi tek tek aşağıda; hepsi "normal kullanımın çok üstünde ama
    # süreç için hâlâ zararsız" bandında seçildi.
    conversation_id: int
    # 200k karakter: conversation_routes'taki bağlam tavanıyla (max_context_chars)
    # aynı — tek bir mesaj bütün sohbetin bağlamından büyük olamaz.
    message: str = Field(max_length=200_000)
    language: str = "tr"
    user_id: int
    mode: str = "analysis"
    # 400k karakter: editörde açık dosyanın TAMAMI geliyor; 10 bin satırlık bir Unity
    # C# scripti (~40 karakter/satır) bile bu sınırın altında kalır.
    editor_code: str = Field(default="", max_length=400_000)
    use_thinking: bool = False
    thinking_level: str = "medium" # off | low | medium | high
    generation_confirmed: bool = False
    generation_mode: str = "auto"  # auto | balanced
    # 20 görsel: her eleman base64 data-URI, yani tanesi MB'larca olabiliyor. Tek
    # turda 20'den fazla ekran görüntüsü gönderen gerçek bir akış yok.
    images: Optional[List[str]] = Field(default=None, max_length=20)
    # Video ekleri: [{"kind":"path","path":...} | {"kind":"url","url":...}]. Backend
    # bunları kare data-URI'leri + transkripte çevirip images'a katar (video_extract).
    # 5 video: her biri kare çıkarma + transkripsiyon tetikliyor, pahalı taraf orası.
    videos: Optional[List[dict]] = Field(default=None, max_length=5)
    # User-attached non-image/non-video files: [{"name":..., "path":...} | {"name":..., "data":...}].
    files: Optional[List[dict]] = Field(default=None, max_length=10)
    # The window's own name for the turn it opens, so it can tell that turn from one started elsewhere.
    turn_id: Optional[str] = Field(default=None, min_length=1, max_length=128)

    @field_validator("files")
    @classmethod
    def _validate_files(cls, v: Optional[List[dict]]) -> Optional[List[dict]]:
        if v is None:
            return None
        for idx, item in enumerate(v):
            if not isinstance(item, dict):
                raise ValueError(f"files[{idx}] must be an object")
            name = item.get("name")
            if not isinstance(name, str) or not name.strip() or "\x00" in name:
                raise ValueError(f"files[{idx}].name must be a non-empty string")
            has_path = "path" in item and item["path"] is not None
            has_data = "data" in item and item["data"] is not None
            if has_path == has_data:
                raise ValueError(f"files[{idx}] must provide exactly one of 'path' or 'data'")
            if has_path:
                path = item["path"]
                if not isinstance(path, str) or not path.strip() or "\x00" in path:
                    raise ValueError(f"files[{idx}].path must be a non-empty string")
            elif not isinstance(item["data"], str):
                raise ValueError(f"files[{idx}].data must be a data-URI string")
            # File contents and size are checked during staging, where a refusal
            # can be shown in the chat without rejecting the rest of the turn.
        return v
    # Claude-only (subscription + model_name "claude-" ile başlar). Diğer sağlayıcılarda
    # yok sayılır. effort_level → ClaudeAgentOptions.effort; ultracode → mesaj keyword'ü.
    effort_level: str = "medium"  # low | medium | high | max
    ultracode: bool = False
    # AUTO-WAKE: who started the turn. "user" is real human input; "wake" is a
    # continuation turn the client starts BY ITSELF once a background job
    # finishes. The distinction matters for visibility: a wake message is
    # written to the chat with the `system` role (so a sentence the user never
    # said isn't attributed to them), and the consecutive-wake counter only
    # resets on a real user message.
    origin: Literal["user", "wake"] = "user"


class SideChatRequest(BaseModel):
    """One question in a read-only side chat; limits mirror ChatRequest."""
    message: str = Field(max_length=200_000)
    # The renderer's copy of the main chat's latest answer (possibly still
    # streaming). Capped again server-side before it reaches the prompt.
    live_context: str = Field(default="", max_length=400_000)
    language: str = "tr"
    thinking_level: str = "medium"
    effort_level: str = "medium"


class WorkspaceRequest(BaseModel):
    user_id: int
    path: str

