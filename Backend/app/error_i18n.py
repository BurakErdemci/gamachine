"""Translate UI notices at the API boundary, preserving legacy callers."""
import json
import re

from fastapi.exception_handlers import http_exception_handler
from starlette.exceptions import HTTPException
from starlette.requests import Request


EN: dict[str, str] = {
    # show_image / send_file (routes/chat_files_routes.py, chat_files.py)
    "conversation_id gerekli": "conversation_id is required",
    "Geçersiz dosya türü.": "Invalid file kind.",
    "Yan sohbet salt okunur; görüntü gösterilemez.": "A side chat is read-only; it cannot show an image.",
    "Yan sohbet salt okunur; dosya gönderilemez.": "A side chat is read-only; it cannot send a file.",
    # team link (routes/team_routes.py, routes/team_mail_routes.py)
    "Takım bağlantısı yalnız uygulama arayüzünden açılabilir.": "The team link can only be opened from the app's interface.",
    "Yan sohbet salt okunur; takım sohbetleri listelenmedi.": "A side chat is read-only; the team chats were not listed.",
    "Yan sohbet salt okunur; not gönderilmedi.": "A side chat is read-only; the note was not sent.",
    "Not yalnız şu an çalışan bir sohbetten gönderilebilir.": "A note can only be sent from a chat that is running now.",
    "Yan sohbet salt okunur; pano gösterilmedi.": "A side chat is read-only; the board was not shown.",
    "Bu sohbet bağlı projeye ait değil.": "This chat does not belong to the linked project.",
    "Yalnız kendi tarafındaki kaydı bırakabilirsin.": "You can only release entries on your own side.",
    "Görüntü istenen boyuta sığmıyor": "The image does not fit the requested size",
    "Dosya bulunamadı": "File not found",
    "Görüntü bulunamadı": "Image not found",
    "Dosya yolu mutlak ve yerel bir yol olmalı.": "File path must be an absolute local path.",
    "Bu dosya Gamachine'in gizli dosyalarından biri; gösterilemez.": "This is a Gamachine secret file and cannot be shown.",
    "Bu dosya Gamachine'in gizli dosyalarından biri; gönderilemez.": "This is a Gamachine secret file and cannot be sent.",
    "Dosya bulunamadı ya da okunamadı.": "File not found or could not be read.",
    "Bu bir düz dosya değil (bağlantı ya da özel dosya).": "This is not a regular file (link or special file).",
    "Dosya 20 MB'tan büyük; gösterilemez.": "File is larger than 20 MB; cannot be shown.",
    "Dosya 30 MB'tan büyük; gönderilemez.": "File is larger than 30 MB; cannot be sent.",
    "Dosya png, jpg, gif ya da webp bir görüntü değil (ya da bozuk).": "File is not a valid png, jpg, gif, or webp image.",
    "Görüntü çok büyük (40 megapikselden fazla); gösterilemez.": "Image is too large (over 40 megapixels); cannot be shown.",
    "Sohbet artık yok.": "The chat no longer exists.",
    "Bu sohbetin görüntü kotası (300 MB) dolu.": "This chat's image quota (300 MB) is full.",
    "Bu sohbetin dosya kotası (300 MB) dolu.": "This chat's file quota (300 MB) is full.",
    "Görüntü saklanamadı.": "Could not store the image.",
    "Dosya saklanamadı.": "Could not store the file.",
    "Bilgisayar kullanımı çalışma durumu yalnız uygulama arayüzünden bildirilebilir.":
        "Computer-use runtime can only be reported from the app interface.",
    "Bilgisayar kullanımı çalışma durumu geçersiz.": "Invalid computer-use runtime state.",
    "Bilgisayar kullanımı sürücü ve soket yolları geçersiz.": "Invalid computer-use driver and socket paths.",
    "Bilgisayar kullanımı yalnız uygulama arayüzünden onaylanabilir.":
        "Computer use can only be approved from the app interface.",
    "Bu kanaldan bilgisayar kullanımı değiştirilemez.":
        "Computer use cannot be changed through this channel.",
    "Bilgisayar kullanımı yalnız uygulama arayüzünden açılabilir.":
        "Computer use can only be enabled from the app interface.",
    "Bilgisayar kullanımı için çalışma modu Otomatik olmalı.":
        "The operating mode must be Automatic to enable computer use.",
    "Bilgisayar kullanımı yalnız uygulama arayüzünden durdurulabilir.":
        "Computer use can only be stopped from the app interface.",
    "Sohbet kimliği pozitif bir tam sayı olmalı.": "The conversation id must be a positive integer.",
    "Bilgisayar kullanımı kapalı; Ayarlar > Bilgisayar sayfasından açılabilir.":
        "Computer use is off; it can be turned on in Settings > Computer.",
    "Kullanıcı bilgisayar kullanımını bu tur için durdurdu; bu turda bilgisayar araçlarını yeniden deneme.":
        "The user stopped computer use for this turn; do not retry the computer tools in this turn.",
    "Bu kanaldan tarayıcı kullanımı değiştirilemez.":
        "The agent browser cannot be changed through this channel.",
    "Tarayıcı kullanımı yalnız uygulama arayüzünden değiştirilebilir.":
        "The agent browser can only be changed from the app interface.",
    "Tarayıcı onay kartları yalnız uygulama arayüzünden değiştirilebilir.":
        "The agent browser's approval cards can only be changed from the app interface.",
    "Bilgisayar kullanımı onay kartları yalnız uygulama arayüzünden değiştirilebilir.":
        "Computer use approval cards can only be changed from the app interface.",
    "cards_off true ya da false olmalı.":
        "cards_off must be true or false.",
    "Bu kanaldan tarayıcı durumu değiştirilemez.":
        "The agent browser state cannot be changed through this channel.",
    "Tarayıcı çalışma durumu yalnız uygulama arayüzünden bildirilebilir.":
        "The agent browser runtime can only be reported from the app interface.",
    "Tarayıcı çalışma durumu geçersiz.": "Invalid agent browser runtime state.",
    "Tarayıcı portu ve anahtarı geçersiz.": "Invalid agent browser port and token.",
    "Bağlayıcı bulunamadı.": "Connector not found.",
    "Bu kanaldan bağlayıcılar değiştirilemez.": "Connectors cannot be changed through this channel.",
    "Bağlayıcılar yalnız uygulama arayüzünden değiştirilebilir.":
        "Connectors can only be changed from the app interface.",
    "replace_addon true ya da false olmalı.": "replace_addon must be true or false.",
    "Bu bağlayıcının kurulumu zaten sürüyor.": "This connector is already being installed.",
    "Bağlayıcının uygulaması bulunamadı ya da sürümü çok eski.":
        "The connector's application was not found or is too old.",
    "Uygulamada uyumsuz bir eklenti kurulu; değiştirmek için onay gerekli.":
        "An incompatible add-on is installed in the application; replacing it needs your confirmation.",
    "Bağlayıcı kurulurken kaldırılamaz.": "A connector cannot be removed while it is being installed.",
    "Bağlayıcı kaldırılırken kurulamaz.": "A connector cannot be installed while it is being removed.",
    "Bağlayıcının kaldırılması zaten sürüyor.": "This connector is already being removed.",
    "Bağlayıcı yalnız kurulu ve hazırken açılabilir.":
        "A connector can only be turned on when it is installed and ready.",
    "path bir metin ya da null olmalı.": "path must be a string or null.",
    "Seçilen dosya sürümü okunabilen bir uygulama değil.":
        "The chosen file is not an application whose version can be read.",
    "Uygulama izni yalnız uygulama arayüzünden kaldırılabilir.":
        "Application access can only be revoked from the app interface.",
    "İşlem durduruldu.": "Operation stopped.",
    "🛑 İşlem kullanıcı tarafından durduruldu.": "🛑 Operation stopped by the user.",
    "Sırada — önceki agy işi bitince başlayacak":
        "Queued — starts when the earlier agy work finishes",
    "Sırada — bu sohbetin önceki turu bitince başlayacak":
        "Queued — starts when this chat's previous turn finishes",
    "Çalışıyor…": "Working…",
    "Codex app-server süreci beklenmedik şekilde kapandı.": "The Codex app-server process exited unexpectedly.",
    "AI yanıt üretemedi.": "AI could not produce a response.",
    "⚠️ Claude session yanıt vermedi — yeniden başlatılıyor…": "⚠️ Claude session did not respond — restarting…",
    "Kurulum penceresi açıldı.": "Installation window opened.",
    "Giriş penceresi açıldı.": "Sign-in window opened.",
    "Yan soru akışı sırasında bir hata oluştu. Ayrıntı sunucu loglarında.":
        "An error occurred while streaming the side question. See the server logs for details.",
    "Yanıt akışı sırasında bir hata oluştu. Ayrıntı sunucu loglarında.":
        "An error occurred while streaming the response. See the server logs for details.",
    "Sohbet zaten kısaydı; özet üretilmedi ama bağlam sıfırlandı.":
        "The chat was already short; no summary was produced, but the context was reset.",
    "Bu yanıt sohbet geçmişine kaydedilemedi; pencereyi kapatırsan kaybolur.":
        "This response could not be saved to chat history; it will be lost if you close the window.",
    "aşama: kayıt": "stage: saving",
    "Video işlenemedi; video atlandı, sohbet metinle sürüyor.":
        "The video could not be processed; it was skipped and the chat continues with text.",
    ("⚠️ Güvenlik ayarları çalışma klasörüne yazılamadığı için işlem başlatılmadı. "
     "Klasördeki .cursor/cli.json dosyasını kontrol edin."):
        "⚠️ The task was not started because the safety settings could not be written to the "
        "working folder. Check the .cursor/cli.json file in it.",
    ("⚠️ Güvenlik ayarları çalışma klasörüne yazılamadığı için işlem başlatılmadı. "
     "Klasördeki opencode.json dosyasını kontrol edin."):
        "⚠️ The task was not started because the safety settings could not be written to the "
        "working folder. Check the opencode.json file in it.",
    ("⚠️ Güvenlik ayarları çalışma klasörüne yazılamadığı için işlem başlatılmadı. "
     "Klasördeki yapılandırma dosyalarını kontrol edin."):
        "⚠️ The task was not started because the safety settings could not be written to the "
        "working folder. Check the configuration files in it.",
    ("📁 Çalışma klasörü bulunamadı (silinmiş veya taşınmış olabilir). "
     "Lütfen sol üstten yeni bir proje klasörü seçin."):
        "📁 Working folder not found (it may have been deleted or moved). "
        "Please choose a new project folder at the top left.",
    ("⚠️ İstek CLI'a iletilemedi (süreç girdi kanalını erken kapattı). "
     "Mesajınız işlenmedi — lütfen tekrar deneyin."):
        "⚠️ The request could not be delivered to the CLI (the process closed its input early). "
        "Your message was not processed — please try again.",
    ("🚦 Claude isteği kullanım penceresi nedeniyle bekliyor — "
     "bu tüm hesap erişiminin kapandığı anlamına gelmeyebilir "
     "(Durdur ile başka modele geçebilirsin)"):
        "🚦 Claude is waiting because of a usage window — this may not mean all account access is blocked "
        "(use Stop to switch models)",
    "LOCAL_APP_TOKEN tanımlı değil. Dev için UNITYAI_ALLOW_NO_TOKEN=1 kullanın.":
        "LOCAL_APP_TOKEN is not set. For development, use UNITYAI_ALLOW_NO_TOKEN=1.",
    "Geçersiz uygulama token'ı": "Invalid application token",
    "Bu kullanıcıya erişim yok": "Access to this user is denied",
    "Bu endpoint devre dışı bırakıldı. Güvenli workspace export kullanın.":
        "This endpoint is disabled. Use the secure workspace export.",
    "Otomatik kurulum şu anda Windows ve macOS'ta destekleniyor.":
        "Automatic installation is currently supported on Windows and macOS.",
    "provider_type gerekli.": "provider_type is required.",
    "API key boş olamaz.": "API key cannot be empty.",
    "Desteklenen: cursor, opencode, copilot, codex": "Supported: cursor, opencode, copilot, codex",
    "Bu CLI'ın kurulumu için Node.js gerekiyor. Önce nodejs.org'dan Node.js kurun (npm ile birlikte gelir).":
        "This CLI requires Node.js. Install Node.js from nodejs.org first (it includes npm).",
    "Çok fazla istek gönderdiniz. Lütfen bir dakika bekleyin.": "Too many requests. Please wait a minute.",
    "Sohbet bulunamadı.": "Chat not found.",
    "Yan sohbet bulunamadı.": "Side chat not found.",
    "Bu sohbette yanıt hâlâ sürüyor; dal açmak için turun bitmesini bekle.":
        "A response is still running in this chat. Wait for the turn to finish before branching.",
    "Ana sohbet gizlenemez; yalnız dallar kapatılıp yeniden açılabilir.":
        "The main chat cannot be hidden. Only branches can be closed and reopened.",
    "AI sağlayıcısına ulaşılamadı.": "Could not reach the AI provider.",
    ("Google kota/hız sınırı nedeniyle üç denemede de isteği reddetti. "
     "Bir süre bekleyip tekrar dene ya da başka bir modele geç."):
        "Google rejected the request on all three attempts because of a quota/rate limit. "
        "Wait a while and try again, or switch to another model.",
    ("Google servisi üç denemede de meşgul döndü (503). Bu geçici; "
     "birazdan tekrar dene."):
        "Google was busy on all three attempts (503). This is temporary; try again shortly.",
    ("Sağlayıcı kota/hız sınırı nedeniyle üç denemede de isteği reddetti. "
     "Bir süre bekleyip tekrar dene ya da başka bir modele geç."):
        "The provider rejected the request on all three attempts because of a quota/rate limit. "
        "Wait a while and try again, or switch to another model.",
    ("Sağlayıcı üç denemede de meşgul döndü (503). Bu geçici; "
     "birazdan tekrar dene."):
        "The provider was busy on all three attempts (503). This is temporary; try again shortly.",
    "Sağlayıcıya üç denemede de ulaşılamadı.": "Could not reach the provider on any of the three attempts.",
    "gate_id gerekli": "gate_id is required",
    "enabled true ya da false olmalı.": "enabled must be true or false.",
    "Mod bu kanaldan değiştirilemez.": "The mode cannot be changed through this channel.",
    "Çalışma modu yalnız uygulama arayüzünden değiştirilebilir.":
        "The operating mode can only be changed from the app interface.",
    "mode 'auto' ya da 'balanced' olmalı.": "mode must be 'auto' or 'balanced'.",
    "Not bulunamadı.": "Note not found.",
    "Unity Editor açık değil. Lütfen önce Unity'yi açın.": "Unity Editor is not open. Please open Unity first.",
    "Unity MCP sunucusu başlatılamadı.": "The Unity MCP server could not be started.",
    "Paket kurulumu başarısız.": "Package installation failed.",
    "Uzaktan kontrol yalnız uygulama arayüzünden açılabilir.":
        "Remote control can only be enabled from the app interface.",
    "Dosya yalnızca workspace içindeki Assets/Scripts altına yazılabilir.":
        "Files can only be written under Assets/Scripts in the workspace.",
    # These literals reach HTTPException through constants or a local fallback.
    "Terminal.app açılamadı.": "Terminal.app could not be opened.",
    "Bu bir yan sohbet; bu işlem yan sohbete uygulanamaz.":
        "This is a side chat. This operation cannot be applied to it.",
    # providers/agy_session.SIDE_BUSY_MESSAGE, keyed by its exact text.
    ("Yan soru şu an Antigravity (agy) ile kullanılamıyor: bir agy sohbetinin "
     "turu sürüyor, ve agy'de yan soru salt okunur kalabilmek için yalnız hiçbir "
     "agy turu çalışmazken başlar. Tur bitince yeniden sor ya da yan soru için "
     "başka bir model seç."):
        "Side questions are unavailable with Antigravity (agy) right now: an agy chat's "
        "turn is running, and on agy a side question starts only while no agy turn runs, "
        "so that it stays read-only. Ask again when the turn finishes, or choose another "
        "model for the side question.",
    # API-loop auto-compaction (agentic/agent_runner.py `_before_request`)
    "🗜️ Bağlam dolmak üzere — eski turlar özetleniyor": "🗜️ Context almost full — summarising older turns",
    "🗜️ Eski turlar özetlendi, devam ediliyor": "🗜️ Older turns summarised, continuing",
    "Bağlam özetlenemedi; tur özetsiz sürüyor ve bağlam sınırına takılabilir.":
        "The context could not be summarised; the turn continues without a summary and may hit the context limit.",
    # /conversations/{id}/compact, Codex session kept (routes/conversation_routes.py)
    "Oturum yerinde özetlenemedi; arka plan işleri çalıştığı için oturum yenilenmedi, bağlamı küçülmedi.":
        "The session could not be compacted in place; it was not renewed because background work is running, "
        "so its context did not shrink.",
}

PATTERNS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"Codex session hatası: Codex thread/start başarısız: (?P<error>.*)", re.DOTALL),
     "Codex session error: Codex thread/start failed: {error}"),
    (re.compile(r"Codex thread/start başarısız: (?P<error>.*)", re.DOTALL), "Codex thread/start failed: {error}"),
    (re.compile(r"`(?P<model>.+)` turu nasıl bittiğini bildirmeden kapandı\. Bu backend tarafında bir arıza; turu tekrarla\.", re.DOTALL),
     "`{model}` closed without reporting how the turn ended. This is a backend failure; retry the turn."),
    (re.compile(r"`(?P<model>.+)` turu beklenmedik bir hatayla kesildi \((?P<error>.*)\)\. Tekrar dene ya da başka bir modele geç\.", re.DOTALL),
     "`{model}` turn was interrupted by an unexpected error ({error}). Try again or switch models."),
    (re.compile(r"`(?P<model>.+)` boş bir yanıt döndürdü \(hiç seçenek yok\)\. Bu sağlayıcı tarafında bir arıza; tekrar dene ya da başka bir modele geç\.", re.DOTALL),
     "`{model}` returned an empty response (no choices). This is a provider failure; try again or switch models."),
    (re.compile(r"`(?P<model>.+)` modeli araç çağırmayı desteklemiyor, bu yüzden Unity/dosya araçlarını kullanamıyor\. Araç gerektiren işler için araç çağırabilen bir model seç\.", re.DOTALL),
     "`{model}` does not support tool calls, so it cannot use Unity/file tools. Select a model with tool support for tasks that require tools."),
    (re.compile(r"'(?P<model>.+)' bu sürümde bulut API anahtarıyla araç kullanamıyor: GPT-6 araç çağrısını yalnız Responses API'si üzerinden yapıyor, uygulama ise Chat Completions kullanıyor\. Codex \(abonelik\) yolundan 'Codex \(GPT-6 Astra\)' seçeneğini kullanın ya da başka bir bulut modeli seçin\.", re.DOTALL),
     "'{model}' cannot use tools through a cloud API key in this version: GPT-6 tool calls require the Responses API, "
     "while the app uses Chat Completions. Choose 'Codex (GPT-6 Astra)' through Codex (subscription) or select another cloud model."),
    (re.compile(r"⚠️ (?P<cli>.+) CLI bu bilgisayarda kurulu değil \(PATH'te bulunamadı\)\. Lütfen kurun veya farklı bir model seçin\.", re.DOTALL),
     "⚠️ {cli} CLI is not installed on this computer (not found in PATH). Please install it or select another model."),
    (re.compile(r"❌ CLI hatası: (?P<error>.*)", re.DOTALL), "❌ CLI error: {error}"),
    (re.compile(r"❌ CLI hata \(rc=(?P<rc>.*?)\): (?P<error>.*)", re.DOTALL), "❌ CLI error (rc={rc}): {error}"),
    (re.compile(r"⚠️ Çıktı yok\. Hata: (?P<error>.*)", re.DOTALL), "⚠️ No output. Error: {error}"),
    (re.compile(r"⚠️ CLI yanıt üretmedi: (?P<error>.*)", re.DOTALL), "⚠️ CLI did not produce a response: {error}"),
    (re.compile(r"❌ CLI Bridge Hatası: (?P<error>.*)", re.DOTALL), "❌ CLI Bridge error: {error}"),
    (re.compile(r"Codex turu başlatılamadı: (?P<error>.*)", re.DOTALL), "Could not start the Codex turn: {error}"),
    (re.compile(r"Codex oturumu başlatılırken \((?P<step>.*?)\) 30 saniye içinde yanıt alınamadı\. "
                r"Codex girişini ve bağlantını kontrol edip tekrar dene\."),
     "Codex did not answer within 30 seconds while the session was starting ({step}). "
     "Check your Codex sign-in and connection, then try again."),
    (re.compile(r"Codex MCP yapılandırması güncellenemedi: (?P<error>.*)", re.DOTALL), "Could not update the Codex MCP configuration: {error}"),
    (re.compile(r"AI hatası: (?P<error>.*)", re.DOTALL), "AI error: {error}"),
    (re.compile(r"Claude hatası: (?P<error>.*)", re.DOTALL), "Claude error: {error}"),
    (re.compile(r"OpenAI/API hatası: (?P<error>.*)", re.DOTALL), "OpenAI/API error: {error}"),
    (re.compile(r"Claude session hatası: (?P<error>.*)", re.DOTALL), "Claude session error: {error}"),
    (re.compile(r"Codex session hatası: (?P<error>.*)", re.DOTALL), "Codex session error: {error}"),
    (re.compile(r"aşama: bilinmiyor · (?P<error>.*)", re.DOTALL), "stage: unknown · {error}"),
    (re.compile(r"⚠️ Claude kullanım limitine yaklaşılıyor(?P<pct>.*)", re.DOTALL), "⚠️ Approaching the Claude usage limit{pct}"),
    (re.compile(r"🤖 Görev başladı: (?P<desc>.*)", re.DOTALL), "🤖 Task started: {desc}"),
    (re.compile(r"(?P<icon>.+) Görev bitti: (?P<desc>.*)", re.DOTALL), "{icon} Task finished: {desc}"),
    (re.compile(r"🤖 Subagent çalışıyor: (?P<desc>.*)", re.DOTALL), "🤖 Subagent running: {desc}"),
    (re.compile(r"(?P<provider>.+) API key kaydedildi\.", re.DOTALL), "{provider} API key saved."),
    (re.compile(r"⏳ (?P<model>.+) (?P<seconds>.+) sn'dir yanıt vermedi — sağlayıcı hâlâ işliyor \(Durdur ile iptal edebilirsin\)", re.DOTALL),
     "⏳ {model} has not responded for {seconds}s — the provider is still processing (use Stop to cancel)"),
    (re.compile(r"🚦 (?P<provider>\S+) (?P<code>.+) döndü \((?P<reason>.*)\) — (?P<seconds>.+) sn bekleniyor, deneme (?P<attempt>.+)/3", re.DOTALL),
     "🚦 Provider returned {code} — waiting {seconds}s, attempt {attempt}/3"),
    (re.compile(r"🚦 Claude bu isteği kullanım penceresi sinyaliyle bekletiyor \((?P<window>.*)\)(?P<when>.*?)\. Bu, hesabındaki tüm Claude erişiminin kapandığı anlamına gelmeyebilir; CLI otomatik yeniden deniyor\. Durdur ile başka modele geçebilirsin\.", re.DOTALL),
     "🚦 Claude is delaying this request due to a usage window ({window}){when}. "
     "This may not mean all Claude access on your account is blocked; the CLI is retrying automatically. Use Stop to switch models."),
    (re.compile(r"⚠️ Claude API: (?P<error>.*) — CLI otomatik yeniden deniyor…", re.DOTALL),
     "⚠️ Claude API: {error} — CLI is retrying automatically…"),
    (re.compile(r"⏳ Claude API (?P<minutes>.+) dk (?P<seconds>.+) sn'dir sessiz — uzun düşünme ya da limit/yoğunluk \(otomatik yeniden deneniyor\)", re.DOTALL),
     "⏳ Claude API has been silent for {minutes}m {seconds}s — extended thinking or rate limits/load (retrying automatically)"),
    (re.compile(r"⏳ CLI uzun süre hiçbir çıktı veya ilerleme üretmediği için (?P<minutes>.+) dakika sonra durduruldu\. Sonraki mesaj temiz bir oturumda sohbet geçmişiyle devam edecek\.", re.DOTALL),
     "⏳ CLI stopped after {minutes} minutes without output or progress. The next message will continue in a fresh session with chat history."),
    (re.compile(r"⏳ CLI güvenlik amacıyla (?P<minutes>.+) dakikalık toplam çalışma tavanında durduruldu\. Sonraki mesaj temiz bir oturumda devam edecek\.", re.DOTALL),
     "⏳ CLI stopped at the {minutes}-minute total runtime safety limit. The next message will continue in a fresh session."),
    (re.compile(r"db\.(?P<lookup>.+) yok", re.DOTALL), "db.{lookup} is unavailable"),
    (re.compile(r"Bağlayıcı tamamen kaldırılamadı; kalanlar: (?P<left>.+)", re.DOTALL),
     "The connector could not be fully removed; still there: {left}"),
    (re.compile(r"(?P<ne>.+) bulunamadı", re.DOTALL), "{ne} not found"),
    (re.compile(r"Bu (?P<ne>.+) size ait değil", re.DOTALL), "This {ne} does not belong to you"),
    (re.compile(r"'(?P<cli>.+)' için otomatik kurulum desteklenmiyor\.", re.DOTALL),
     "Automatic installation is not supported for '{cli}'."),
    (re.compile(r"'(?P<cli>.+)' için giriş akışı desteklenmiyor\.", re.DOTALL),
     "Sign-in is not supported for '{cli}'."),
]


def translate_detail(detail, lang):
    if lang != "en" or not isinstance(detail, str):
        return detail
    if detail in EN:
        return EN[detail]
    for pattern, template in PATTERNS:
        match = pattern.fullmatch(detail)
        if match:
            return template.format(**match.groupdict())
    return detail


UI_EVENT_TYPES = frozenset({"error", "status", "notice", "warning", "info", "activity"})


def localize_event(event: dict, lang) -> dict:
    localized = event.copy()
    if isinstance(event.get("type"), str) and event["type"] in UI_EVENT_TYPES:
        for field in ("message", "content", "detail", "text"):
            if field in event:
                localized[field] = translate_detail(event[field], lang)
    return localized


async def localize_sse(agen, lang):
    try:
        async for chunk in agen:
            if isinstance(chunk, str) and chunk.startswith("data: "):
                try:
                    event = json.loads(chunk[6:])
                except (ValueError, RecursionError):
                    yield chunk
                    continue
                if isinstance(event, dict):
                    localized = localize_event(event, lang)
                    if localized != event:
                        yield "data: " + json.dumps(localized) + "\n\n"
                        continue
            yield chunk
    finally:
        if hasattr(agen, "aclose"):
            await agen.aclose()


async def localized_http_exception_handler(request: Request, exc: HTTPException):
    # Delegate response construction to FastAPI, including bodyless statuses.
    localized = HTTPException(exc.status_code,
                              translate_detail(exc.detail, request.headers.get("x-ui-lang")),
                              headers=exc.headers)
    return await http_exception_handler(request, localized)
