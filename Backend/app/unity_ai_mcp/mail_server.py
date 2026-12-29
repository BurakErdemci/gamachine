"""Mail-only stdio MCP server for Claude SDK chats.

Claude chats load no unityai server (`strict_mcp_config`), and must not: its
shell and file tools would bypass the SDK's own approval. This server exposes
local and team notes, plus `show_image` and `send_file`. It is
started per chat with GAMACHINE_CONVERSATION_ID in its env (see
`agentic.mailbox.claude_server_entry`).
"""
from mcp.server.mcpserver import MCPServer

from unity_ai_mcp.tools.mailbox_tools import register_mailbox_tools
from unity_ai_mcp.tools.team_tools import register_team_tools
from unity_ai_mcp.tools.show_tools import register_show_tools


INSTRUCTIONS = (
    "Gamachine sohbet posta kutusu: kullanıcının diğer sohbetlerini listele "
    "ve gerekirse birine kısa bir not bırak. Not kullanıcıdan değil senden gider. "
    "Hedefi kullanıcı `@<numara>` ile verdiyse onu kullan; aynı başlıklı sohbetler "
    "arasında tahmin etme, kullanıcıdan `@` ile seçmesini iste. "
    "Bir nota cevap veriyorsan: notu gönderen sohbet bu sohbette yazdıklarını "
    "GÖREMEZ; cevabın ona YALNIZCA send_chat_message ile gönderirsen ulaşır. "
    "Başka bilgisayardaki takım arkadaşın için team_chats ve team_send araçlarını kullan. "
    "Paylaşılan dosyaları team_board ile kontrol et, düzenlemeden önce team_claim ile ayır "
    "ve bitince team_release ile bırak. Çakışmada düzenleme yapma, sahibine team_send ile yaz. "
    "Kullanıcıya bir görüntü dosyasını göstermek için show_image'i, başka herhangi "
    "bir dosyayı (HTML, ses, zip, PDF, metin vb.) göndermek için send_file'ı kullan."
)


def create_server() -> MCPServer:
    mcp = MCPServer(name="gamachineMail", instructions=INSTRUCTIONS)
    register_mailbox_tools(mcp)
    register_team_tools(mcp)
    register_show_tools(mcp)
    return mcp


def main():
    from unity_ai_mcp.waiting_messages import install
    install(create_server()).run(transport="stdio")


if __name__ == "__main__":
    main()
