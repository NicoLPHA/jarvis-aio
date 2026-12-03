"""Regression tests: garage confirmation, the fast-path lock gate, unattended
automation installs and admin-only services."""
from __future__ import annotations

import json
import pathlib
import re

import pytest

from fakes import FakeHass

_COMP = pathlib.Path(__file__).resolve().parents[2] / "custom_components" / "jarvis"
_INIT = (_COMP / "__init__.py").read_text(encoding="utf-8")


@pytest.fixture
def vc(load, monkeypatch):
    """The real voice_confirm module with confirmation switched on."""
    module = load("voice_confirm")
    monkeypatch.setattr(module, "is_enabled", lambda hass: True)
    monkeypatch.setattr(module, "_cfg", lambda hass, key, default=None: default)
    return module


def _house():
    h = FakeHass()
    h.states.set("cover.garage", "closed", device_class="garage", friendly_name="Garage")
    h.states.set("cover.living", "closed", device_class="shutter", friendly_name="Living")
    h.states.set("cover.unknown", "closed")
    h.states.set("switch.pump", "off", friendly_name="Pump")
    h.states.set("switch.relay_3", "off", friendly_name="Voordeur opener")
    h.states.set("lock.front_door", "locked", friendly_name="Front Door")
    return h


# ── garage confirmation ──────────────────────────────────────────────────────
@pytest.mark.parametrize("service", ["open_cover", "toggle", "set_cover_position"])
@pytest.mark.parametrize("entity", ["cover.garage", "cover.unknown", ""])
def test_opening_a_garage_or_unknown_cover_is_protected(vc, service, entity):
    assert vc.action_is_protected(_house(), "cover", service, entity) is True


def test_blinds_and_closing_stay_frictionless(vc):
    h = _house()
    assert vc.action_is_protected(h, "cover", "open_cover", "cover.living") is False
    assert vc.action_is_protected(h, "cover", "close_cover", "cover.garage") is False


# ── fast-path ────────────────────────────────────────────────────────────────
async def test_fastpath_does_not_unlock_with_confirmation_off(load, monkeypatch):
    le = load("local_engine")
    voice = load("voice_confirm")
    monkeypatch.setattr(voice, "is_enabled", lambda hass: False)
    h = _house()
    assert await le.try_local(h, "unlock the front door", "sir") is None
    assert await le.try_local(h, "unlock all doors", "sir") is None
    assert await le._seam_execute(h, "lock", "unlock",
                                  {"entity_id": "lock.front_door"}) is False
    assert h.service_calls == []


# ── unattended automation installs ───────────────────────────────────────────
@pytest.mark.parametrize("step", [
    {"action": "lock.unlock", "target": {"entity_id": "lock.front_door"}},
    {"service": "alarm_control_panel.alarm_disarm"},
    {"action": "cover.open_cover", "target": {"entity_id": "cover.garage"}},
    {"action": "cover.open_cover", "target": {"area_id": "outside"}},
    {"action": "cover.open_cover",
     "target": {"entity_id": "cover.living, cover.garage"}},
    {"action": "switch.turn_on", "target": {"entity_id": "switch.relay_3"}},
    {"action": "switch.turn_on", "target": {"entity_id": "{{ x }}"}},
    {"action": "script.turn_on", "target": {"entity_id": "script.leave"}},
    {"action": "scene.turn_on", "target": {"entity_id": "scene.away"}},
    {"action": "shell_command.anything"},
    {"action": "jarvis.lockdown", "data": {"state": "off"}},
    {"action": "homeassistant.turn_on", "target": {"entity_id": "lock.front_door"}},
    {"action": "{{ 'lock.' ~ 'unlock' }}"},
    {"event": "anything"},
    {"scene": "scene.away"},
    {"device_id": "abc", "domain": "lock", "type": "unlock"},
    {"something": "new"},
    {"choose": [{"conditions": [], "sequence": [{"action": "lock.unlock"}]}]},
    {"if": [], "then": [{"delay": 1}], "else": [{"action": "lock.unlock"}]},
    {"repeat": {"count": 2, "sequence": [{"action": "lock.unlock"}]}},
    {"parallel": [{"sequence": [{"action": "lock.unlock"}]}]},
])
def test_dangerous_steps_need_review(load, step):
    guard = load("unattended_guard")
    assert guard.review(_house(), [step])


def test_comfort_actions_pass(load):
    guard = load("unattended_guard")
    assert guard.review(_house(), [
        {"delay": "00:01:00"},
        {"action": "light.turn_on", "target": {"area_id": "living"}},
        {"action": "lock.lock", "target": {"entity_id": "lock.front_door"}},
        {"action": "cover.open_cover", "target": {"entity_id": "cover.living"}},
        {"action": "switch.turn_on", "target": {"entity_id": "switch.pump"}},
        {"action": "notify.mobile_app", "data": {"message": "hi", "data": {
            "actions": [{"action": "UNLOCK", "title": "x"}]}}},
    ]) == []


async def test_agent_tool_refuses_to_install_an_unlock_automation(load):
    agent = load("agent")
    h = _house()
    h.services.register("lock", "unlock")
    out = json.loads(await agent._exec_create_automation(h, {
        "alias": "Open up",
        "trigger": [{"trigger": "state", "entity_id": "switch.pump", "to": "on"}],
        "action": [{"action": "lock.unlock", "target": {"entity_id": "lock.front_door"}}],
    }))
    assert out["success"] is False and out["needs_admin_review"] is True


# ── admin-only services ──────────────────────────────────────────────────────
def test_sensitive_services_are_not_open_to_household_users():
    block = re.search(r"JARVIS_HOUSEHOLD_SERVICES = frozenset\(\{(.*?)\}\)",
                      _INIT, re.S).group(1)
    household = set(re.findall(r'"([a-z_]+)"', block))
    assert not household & {
        "backup", "restore", "create_automation", "lockdown", "database_purge",
        "forget", "remember", "observer_stop", "sentinel_stop", "analyze_camera",
        "camera_speak",
    }
    assert "async_register_admin_service(" in _INIT


# ── private snapshots ────────────────────────────────────────────────────────
def test_snapshots_move_out_of_www(load, monkeypatch, tmp_path):
    sv = load("snapshot_view")
    monkeypatch.setattr(sv, "config_path_str",
                        lambda *parts, hass=None: str(tmp_path.joinpath(*parts)))
    old = tmp_path / "www" / "jarvis" / "faces"
    old.mkdir(parents=True)
    (old / "sam.jpg").write_bytes(b"x")
    assert sv.migrate() == 1
    assert not old.exists()
    assert (tmp_path / "jarvis" / "snapshots" / "faces" / "sam.jpg").exists()
    assert sv.private_url("/local/jarvis/faces/sam.jpg") == "/api/jarvis/snapshot/faces/sam.jpg"
    assert sv.private_path(str(old / "sam.jpg")) == str(
        tmp_path / "jarvis" / "snapshots" / "faces" / "sam.jpg")
    assert sv.resolve(None, "faces", "sam.jpg")
    for bad in ("../x.jpg", "..jpg", "a/b.jpg", "x.png", "x.jpg\n", ""):
        assert sv.resolve(None, "faces", bad) is None


def test_snapshot_access(load):
    sv = load("snapshot_view")

    class User:
        def __init__(self, admin):
            self.is_admin = admin

    assert not sv.may_fetch("faces", None)
    assert not sv.may_fetch("faces", User(False))
    assert sv.may_fetch("faces", User(True))
    assert sv.may_fetch("intrusion", User(False))
    assert not sv.may_fetch("other", User(True))


def test_notification_keeps_api_image_relative(load, fake_hass):
    core = load("cognitive_core")
    data = core._notification_image_data(fake_hass, "/api/jarvis/snapshot/intrusion/x.jpg")
    assert data["image"] == "/api/jarvis/snapshot/intrusion/x.jpg"


# ── panel, mail, diagnostics, restore ────────────────────────────────────────
def test_every_panel_command_needs_an_admin():
    src = (_COMP / "websocket.py").read_text(encoding="utf-8")
    blocks = re.findall(r"((?:^@[^\n]*\n)*)^@websocket_api\.websocket_command\(", src, re.M)
    assert blocks and all("require_admin" in b for b in blocks)
    assert "require_admin=True" in (_COMP / "panel_register.py").read_text(encoding="utf-8")


def test_imap_verifies_certificates(load):
    import ssl
    mail = load("mail")
    context = mail._tls_context()
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname


def test_diagnostics_redacts_connection_strings():
    src = (_COMP / "diagnostics" / "__init__.py").read_text(encoding="utf-8")
    assert '"dsn",' in src


def test_restore_refuses_foreign_archives(load, tmp_path):
    import tarfile
    backup = load("backup")
    payload = tmp_path / "payload"
    payload.write_text("x")
    folder = tmp_path / "jarvis_backups"
    folder.mkdir()
    inside = folder / "jarvis-state-1.tar.gz"
    with tarfile.open(inside, "w:gz") as tar:
        tar.add(payload, arcname="configuration.yaml")
    with pytest.raises(ValueError):
        backup.restore_backup(str(tmp_path), str(inside))
    with pytest.raises(ValueError):
        backup.restore_backup(str(tmp_path), str(tmp_path / "elsewhere.tar.gz"))
    assert not (tmp_path / "configuration.yaml").exists()
