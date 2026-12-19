"""link_agy_login_files gives an isolated agy home the sign-in files only.

A Windows agy whose login lives in ~/.gemini/oauth_creds.json (not the
keyring) saw a bare empty home as signed out and opened a Google sign-in tab
on every usage probe (Dec 2026).
"""
import os

import pytest

from providers import agy_provider
from providers.agy_provider import link_agy_login_files


def _gemini(tmp_path):
    src = tmp_path / "real" / ".gemini"
    (src / "antigravity-cli").mkdir(parents=True)
    (src / "oauth_creds.json").write_text("synthetic login", encoding="utf-8")
    (src / "installation_id").write_text("id", encoding="utf-8")
    (src / "antigravity-cli" / "installation_id").write_text("cli-id", encoding="utf-8")
    (src / "antigravity-cli" / "mcp_config.json").write_text("{}", encoding="utf-8")
    (src / "settings.json").write_text("{}", encoding="utf-8")
    return src


def _listing(home):
    root = home / ".gemini"
    return sorted(str(p.relative_to(root)).replace("\\", "/") for p in root.rglob("*") if p.is_file())


@pytest.mark.skipif(os.name == "posix", reason="Windows branch")
def test_windows_hard_links_only_the_sign_in_files(tmp_path):
    src = _gemini(tmp_path)
    home = tmp_path / "empty"
    link_agy_login_files(str(home), str(src))
    assert _listing(home) == ["antigravity-cli/installation_id", "installation_id", "oauth_creds.json"]
    dest = home / ".gemini" / "oauth_creds.json"
    assert os.path.samefile(dest, src / "oauth_creds.json")
    os.remove(dest)  # removing the scratch home drops only the link
    assert (src / "oauth_creds.json").read_text(encoding="utf-8") == "synthetic login"


@pytest.mark.skipif(os.name == "posix", reason="Windows branch")
def test_windows_copies_when_a_hard_link_is_refused(tmp_path, monkeypatch):
    def refuse(*a, **k):
        raise OSError("cross-device link")

    monkeypatch.setattr(agy_provider.os, "link", refuse)
    src = _gemini(tmp_path)
    home = tmp_path / "empty"
    link_agy_login_files(str(home), str(src))
    dest = home / ".gemini" / "oauth_creds.json"
    assert dest.read_text(encoding="utf-8") == "synthetic login"
    assert not os.path.samefile(dest, src / "oauth_creds.json")


def test_existing_profile_login_is_kept(tmp_path):
    src = _gemini(tmp_path)
    home = tmp_path / "profile"
    (home / ".gemini").mkdir(parents=True)
    (home / ".gemini" / "oauth_creds.json").write_text("profile login", encoding="utf-8")
    link_agy_login_files(str(home), str(src))
    assert (home / ".gemini" / "oauth_creds.json").read_text(encoding="utf-8") == "profile login"


def test_missing_real_login_links_nothing(tmp_path):
    home = tmp_path / "empty"
    link_agy_login_files(str(home), str(tmp_path / "nowhere"))
    assert not (home / ".gemini").exists()
