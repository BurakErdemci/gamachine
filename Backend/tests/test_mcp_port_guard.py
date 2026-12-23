"""8080 port temizliğinin regresyon testleri — 2026-07-27 denetim bulgusu.

Arıza: uygulama açılışta ve `stop_server`'da 8080'i LISTEN eden **her** PID'i
öldürüyordu. `-sTCP:LISTEN` filtresi yalnız "Unity Editor client bağlantısını
öldürme" hatasını kapatıyordu; kullanıcının alakasız bir dev server'ı hâlâ
sessizce ölüyordu.

Bu dosya kapının İKİ yönünü de sabitliyor. Tek yön sınansaydı hiçbir şeyi
öldürmeyen bir fonksiyon da testleri geçerdi — ve o zaman kendi yetim
sunucumuz portta kalır, uygulama bir daha hiç açılamazdı:

    yabancı süreç  → ÖLDÜRÜLMEZ, kullanıcıya sebep bildirilir
    kendi sürecimiz → ÖLDÜRÜLÜR

Gerçek süreç öldürülmüyor: `lsof`/`ps`/`os.kill` katmanı mock'lanıyor.
"""

import json
import os

import pytest

from unity_ai_mcp import mcp_port_guard as guard
from unity_ai_mcp.mcp_port_guard import ProcessInfo, _terminate as terminate_one

PORT = 8080

SERVER_ARGS = "--transport http --http-url http://127.0.0.1:8080 --project-scoped-tools"
OUR_UVX_CMD = f'uvx --from "local-source" mcp-for-unity {SERVER_ARGS}'
OTHER_UVX_CMD = f'uvx --from "another-source" mcp-for-unity {SERVER_ARGS}'
# Kullanıcının 8080'de duran alakasız dev server'ı — korunması gereken taraf.
FOREIGN_CMD = "node /Users/x/projects/blog/node_modules/.bin/next dev -p 8080"


@pytest.fixture
def fake_world(monkeypatch, tmp_path):
    """Süreç tablosunu ve öldürme çağrılarını taklit eder.

    `killed` listesi testin tek gözlem noktası: bir PID'in orada OLMAMASI
    "dokunulmadı"nın kanıtı.
    """

    class World:
        def __init__(self):
            self.listeners = []          # porta oturan PID'ler
            self.table = {}              # pid -> ProcessInfo
            self.killed = []
            self.stamps = {}

    world = World()
    monkeypatch.setattr(guard, "_installation_server_dirs", lambda: [tmp_path / "local-source"], raising=False)
    monkeypatch.setattr(guard, "process_creation_time", world.stamps.get, raising=False)

    monkeypatch.setattr(guard, "list_listening_pids", lambda port=PORT: list(world.listeners))
    monkeypatch.setattr(guard, "query_process", lambda pid: world.table.get(pid))

    def _fake_terminate(pid, *creation_stamp):
        world.killed.append(pid)
        return True

    monkeypatch.setattr(guard, "_terminate", _fake_terminate)
    return world


def _register(world, pid, command, ppid=1):
    world.table[pid] = ProcessInfo(pid=pid, ppid=ppid, command=command)
    world.stamps[pid] = 100 + pid


# ─── Yön 1: yabancı süreç ÖLDÜRÜLMEZ ────────────────────────────────────────


def test_foreign_process_is_not_killed(fake_world):
    _register(fake_world, 4242, FOREIGN_CMD)
    fake_world.listeners = [4242]

    result = guard.terminate_port_listeners(PORT)

    assert fake_world.killed == []            # asıl iddia: hiç öldürülmedi
    assert result.killed == []
    assert result.refused == [4242]


def test_foreign_process_produces_actionable_message(fake_world):
    """Sessiz başarısızlık kabul edilmiyor: kullanıcı ne yapacağını görmeli."""
    _register(fake_world, 4242, FOREIGN_CMD)
    fake_world.listeners = [4242]

    result = guard.terminate_port_listeners(PORT)

    assert "8080" in result.message
    assert "4242" in result.message


def test_foreign_process_survives_even_next_to_our_server(fake_world, tmp_path):
    """Karışık durum: aynı portu iki süreç raporlarsa yalnız bizimki ölmeli.

    Tek başına 'yabancı' testi, 'bir yabancı görünce hepsini bağışla' gibi
    yanlış bir düzeltmeyi yakalamaz.
    """
    _register(fake_world, 4242, FOREIGN_CMD)
    _register(fake_world, 5150, OUR_UVX_CMD.replace('local-source', str(tmp_path / 'local-source')))
    fake_world.listeners = [4242, 5150]

    result = guard.terminate_port_listeners(PORT)

    assert fake_world.killed == [5150]
    assert result.refused == [4242]


def test_unreadable_process_is_not_killed(fake_world):
    """Süreç tablosu okunamıyorsa (ps yok/izin yok) karar 'öldürme' olmalı.

    Doğrulanamayan bir süreci öldürmek, port çakışmasını çözememekten kötü.
    """
    fake_world.listeners = [9999]          # tabloda karşılığı YOK

    result = guard.terminate_port_listeners(PORT)

    assert fake_world.killed == []
    assert result.refused == [9999]


def test_foreign_owner_blocks_start_instead_of_killing(fake_world):
    """`foreign_port_owners` yalnız rapor eder — hiçbir şey öldürmez."""
    _register(fake_world, 4242, FOREIGN_CMD)
    fake_world.listeners = [4242]

    assert guard.foreign_port_owners(PORT) == [4242]
    assert fake_world.killed == []


# ─── Yön 2: kendi sürecimiz ÖLDÜRÜLÜR ───────────────────────────────────────


def test_our_orphaned_cache_entry_is_recognized(fake_world, tmp_path):
    """Önceki oturumdan kalan yetim: ata zinciri yok, elde yalnız komut satırı."""
    environment = tmp_path / "archive-v0" / "fixture"
    if guard.sys.platform == "win32":
        entry = environment / "Scripts" / "mcp-for-unity.exe"
        packages = environment / "Lib" / "site-packages"
    else:
        entry = environment / "bin" / "mcp-for-unity"
        packages = environment / "lib" / "python3.12" / "site-packages"
    metadata = packages / "mcpforunityserver-1.0.dist-info" / "direct_url.json"
    metadata.parent.mkdir(parents=True)
    metadata.write_text(json.dumps({"url": (tmp_path / "local-source").as_uri()}), encoding="utf-8")
    _register(fake_world, 5150, f'"{entry}" {SERVER_ARGS}')
    fake_world.listeners = [5150]

    result = guard.terminate_port_listeners(PORT)

    assert fake_world.killed == [5150]
    assert result.killed == [5150]
    assert result.refused == []


def test_our_uvx_wrapper_is_also_recognized(fake_world, tmp_path):
    """Belirteç ara uvx sürecinin argv'sinde de var; port sahibi o olabilir."""
    _register(fake_world, 5133, OUR_UVX_CMD.replace('local-source', str(tmp_path / 'local-source')))
    fake_world.listeners = [5133]

    guard.terminate_port_listeners(PORT)

    assert fake_world.killed == [5133]


def test_unverified_backend_descendant_listener_survives(fake_world):
    _register(fake_world, 6001, "unrelated-job", ppid=os.getpid())
    _register(fake_world, 6002, FOREIGN_CMD, ppid=6001)
    fake_world.listeners = [6002]

    result = guard.terminate_port_listeners(PORT)

    assert fake_world.killed == []
    assert result.refused == [6002]


def test_other_installations_server_is_not_killed(fake_world, tmp_path):
    command = OTHER_UVX_CMD.replace("another-source", str(tmp_path / "another-source"))
    _register(fake_world, 5133, command)
    fake_world.listeners = [5133]

    assert guard.terminate_port_listeners(PORT).refused == [5133]
    assert fake_world.killed == []


def test_listener_identity_is_rechecked_at_the_signal(fake_world, monkeypatch, tmp_path):
    command = OUR_UVX_CMD.replace("local-source", str(tmp_path / "local-source"))
    _register(fake_world, 5150, command)
    fake_world.listeners = [5150]

    def recycled(pid):
        fake_world.stamps[pid] += 1
        return fake_world.table[pid]

    monkeypatch.setattr(guard, "query_process", recycled)
    monkeypatch.setattr(guard, "_terminate", terminate_one)
    monkeypatch.setattr(guard.os, "kill", lambda pid, sig: fake_world.killed.append(pid))
    result = guard.terminate_port_listeners(PORT)
    assert result.refused == [5150]
    assert fake_world.killed == []


def test_explicitly_owned_pid_is_killed(fake_world):
    """Çağıran 'bunu ben başlattım' diyorsa bu en güçlü kanıt.

    Gerekiyor çünkü stop_server ata zincirini uvx ölmeden ÖNCE örnekliyor;
    öldürme anında torun çoktan init'e evlat edinilmiş olabilir.
    """
    _register(fake_world, 7007, "orphaned-after-reparent", ppid=1)
    fake_world.listeners = [7007]

    guard.terminate_port_listeners(PORT, owned_pids={7007: fake_world.stamps[7007]})

    assert fake_world.killed == [7007]


def test_empty_port_is_a_no_op(fake_world):
    result = guard.terminate_port_listeners(PORT)
    assert result.killed == [] and result.refused == []
    assert fake_world.killed == []


def test_own_backend_pid_is_never_killed(fake_world):
    """Kendimizi öldürmeyelim — yanlış port yapılandırmasında felaket olurdu."""
    me = os.getpid()
    _register(fake_world, me, "python backend", ppid=1)
    fake_world.listeners = [me]

    guard.terminate_port_listeners(PORT)

    assert fake_world.killed == []


# ─── Çağıran taraf: main.py ve stop_server aynı kapıyı kullanıyor mu ─────────


def test_stop_server_does_not_kill_foreign_process(fake_world, monkeypatch):
    """stop_server, sunucumuz kapanmış ama port başkasındaysa dokunmamalı."""
    from unity_ai_mcp.unity_mcp_manager import unity_mcp_manager

    _register(fake_world, 4242, FOREIGN_CMD)
    fake_world.listeners = [4242]
    monkeypatch.setattr(unity_mcp_manager, "process", None)
    monkeypatch.setattr(unity_mcp_manager, "is_running", lambda: True)

    unity_mcp_manager.stop_server()

    assert fake_world.killed == []


def test_stop_server_kills_our_own_server(fake_world, monkeypatch, tmp_path):
    from unity_ai_mcp.unity_mcp_manager import unity_mcp_manager

    _register(fake_world, 5150, OUR_UVX_CMD.replace('local-source', str(tmp_path / 'local-source')))
    fake_world.listeners = [5150]

    class FakeProc:
        pid = 5133
        terminated = False

        def poll(self):
            return None

        def terminate(self):
            FakeProc.terminated = True

        def wait(self, timeout=None):
            return 0

    process = FakeProc()
    monkeypatch.setattr(unity_mcp_manager, "process", process)
    monkeypatch.setattr(unity_mcp_manager, "_started_process", (process, 100))
    fake_world.stamps[process.pid] = 100
    monkeypatch.setattr(guard, "process_table", lambda: {process.pid: os.getpid()})
    monkeypatch.setattr(unity_mcp_manager, "is_running", lambda: False)

    unity_mcp_manager.stop_server()

    assert FakeProc.terminated is True          # kendi Popen çocuğumuz
    assert fake_world.killed == [5150]          # verified installation listener


def test_start_server_refuses_when_port_is_foreign(fake_world, monkeypatch):
    """Yabancı süreç varken başlatma reddedilir ve sebep saklanır.

    Eski davranışta uvx sessizce bind edemiyor, start_server yine True dönüyor
    ve toggle sonsuza kadar sarıda kalıyordu.
    """
    from unity_ai_mcp import unity_mcp_manager as module
    unity_mcp_manager = module.unity_mcp_manager

    _register(fake_world, 4242, FOREIGN_CMD)
    fake_world.listeners = [4242]
    monkeypatch.setattr(unity_mcp_manager, "is_running", lambda: False)
    monkeypatch.setattr(unity_mcp_manager, "_starting", False)
    monkeypatch.setattr(unity_mcp_manager, "port_occupant",
                        lambda: module.Occupant(module.ServerIdentity.NONE, "stubbed socket probe"))

    # Buraya kadar gelirse gerçek uvx spawn'ı olurdu — testin patlaması doğru.
    assert unity_mcp_manager.start_server() is False
    assert "8080" in (unity_mcp_manager.last_error or "")
    assert fake_world.killed == []


# ─── Ayrıştırıcılar (mock'suz, saf metin) ───────────────────────────────────


def test_lsof_output_parsing(monkeypatch):
    monkeypatch.setattr(guard.sys, "platform", "darwin")
    monkeypatch.setattr(guard, "_run", lambda cmd: "5150\n5133\n5150\n")
    assert guard.list_listening_pids(PORT) == [5150, 5133]


def test_missing_tool_yields_no_pids(monkeypatch):
    """`lsof` yoksa `_run` None döner; bunu 'port boş' saymak zararsız —
    hiçbir şey öldürülmez. Tersi (hata fırlatmak) açılışı kırardı."""
    monkeypatch.setattr(guard.sys, "platform", "darwin")
    monkeypatch.setattr(guard, "_run", lambda cmd: None)
    assert guard.list_listening_pids(PORT) == []


def test_netstat_parsing_ignores_similar_port(monkeypatch):
    """`:18080` yanlışlıkla `:8080` gibi eşleşmemeli (ayıraç dahil karşılaştırma)."""
    monkeypatch.setattr(guard.sys, "platform", "win32")
    monkeypatch.setattr(
        guard,
        "_run",
        lambda cmd: (
            "  TCP    0.0.0.0:18080          0.0.0.0:0    LISTENING       111\n"
            "  TCP    127.0.0.1:8080         0.0.0.0:0    LISTENING       222\n"
            "  TCP    127.0.0.1:8080         127.0.0.1:5  ESTABLISHED     333\n"
        ),
    )
    assert guard.list_listening_pids(PORT) == [222]


@pytest.mark.parametrize("own_listener", [True, False])
def test_start_preflight_checks_a_listener_when_the_http_identity_times_out(
    fake_world, monkeypatch, tmp_path, own_listener,
):
    from unity_ai_mcp import unity_mcp_manager as module

    manager = module.UnityMCPManager()
    monkeypatch.setattr(manager, "mcp_port", 18087)
    command = OUR_UVX_CMD.replace("local-source", str(tmp_path / "local-source")).replace(":8080", ":18087")
    _register(fake_world, 5150, command if own_listener else FOREIGN_CMD)
    fake_world.listeners = [5150]

    def occupant():
        if 5150 not in fake_world.killed:
            return module.Occupant(module.ServerIdentity.FOREIGN, "listener timed out")
        return module.Occupant(module.ServerIdentity.NONE, "listener stopped")

    class LaunchReached(Exception):
        pass

    def launch():
        raise LaunchReached

    monkeypatch.setattr(manager, "port_occupant", occupant)
    monkeypatch.setattr(manager, "_ensure_writable_resources", launch)
    monkeypatch.setattr(module, "unity_mcp_disabled", lambda: False)
    monkeypatch.setattr(module, "unity_diag", lambda *args, **kwargs: None)
    if own_listener:
        with pytest.raises(LaunchReached):
            manager.start_server()
        assert fake_world.killed == [5150]
    else:
        assert manager.start_server() is False
        assert fake_world.killed == []
        assert "5150" in manager.last_error


def test_posix_signal_checks_the_creation_stamp_once_at_the_kill_boundary(monkeypatch):
    from unittest.mock import Mock

    monkeypatch.setattr(guard.sys, "platform", "darwin")
    stamp = Mock(side_effect=[210, 211])
    signal_process = Mock()
    monkeypatch.setattr(guard, "process_creation_time", stamp)
    monkeypatch.setattr(guard, "note_kill", Mock())
    monkeypatch.setattr(guard.os, "kill", signal_process)

    assert guard._terminate(5150, 210) is True
    stamp.assert_called_once_with(5150)
    signal_process.assert_called_once_with(5150, guard.signal.SIGTERM)

    stamp.reset_mock(side_effect=True)
    stamp.side_effect = [211]
    signal_process.reset_mock()
    assert guard._terminate(5150, 210) is False
    stamp.assert_called_once_with(5150)
    signal_process.assert_not_called()


def test_windows_handle_with_reused_pid_is_closed_without_killing(monkeypatch):
    import ctypes
    from types import SimpleNamespace
    from unittest.mock import Mock

    def get_times(handle, creation, *_):
        creation._obj.dwLowDateTime = 211
        return True

    kernel = SimpleNamespace(
        OpenProcess=Mock(return_value=987),
        GetProcessTimes=Mock(side_effect=get_times),
        TerminateProcess=Mock(return_value=True),
        CloseHandle=Mock(),
    )
    monkeypatch.setattr(guard.sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "WinDLL", Mock(return_value=kernel), raising=False)
    monkeypatch.setattr(guard, "process_creation_time", lambda pid: 210)
    monkeypatch.setattr(guard, "note_kill", Mock())

    assert guard._terminate(5150, 210) is False
    kernel.TerminateProcess.assert_not_called()
    kernel.CloseHandle.assert_called_once_with(987)

    assert guard._terminate(5150, 211) is True
    kernel.TerminateProcess.assert_called_once_with(987, 1)
