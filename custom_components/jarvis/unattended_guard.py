"""What an automation written by the AI may do without a person reviewing it.

An automation runs later, outside every confirmation gate. So an automation the
agent installs on its own is held to an allowlist: ordinary comfort actions pass,
anything that can open the house, or that can run other logic (scripts, scenes,
events, shell commands, ...), is refused. An administrator can still install such
an automation from the panel or in Home Assistant itself.

Fails closed: an unrecognised step, service or target is refused.
"""
from __future__ import annotations

from typing import Any

from . import voice_confirm

# Domains whose services cannot open the house or run other logic.
_FREE_DOMAINS = {
    "climate", "counter", "fan", "humidifier", "input_number", "input_select",
    "input_text", "light", "media_player", "notify", "persistent_notification",
    "timer", "tts", "vacuum",
}
# Individual services that only raise a guard or move a cover shut.
_FREE_SERVICES = {
    "alarm_control_panel.alarm_arm_away", "alarm_control_panel.alarm_arm_home",
    "alarm_control_panel.alarm_arm_night", "cover.close_cover",
    "cover.stop_cover", "lock.lock",
}
# Cover services that are fine on blinds and curtains only.
_COMFORT_COVER_SERVICES = {
    "cover.open_cover", "cover.set_cover_position", "cover.toggle",
}
# Switches and helper toggles often drive relays, so their names are checked.
_SWITCH_DOMAINS = {"input_boolean", "switch"}
_SECURITY_WORDS = (
    "alarm", "beveilig", "camera", "deur", "door", "garage", "gate", "hek",
    "lock", "poort", "security", "slot",
)
_BROAD_TARGETS = ("area_id", "device_id", "floor_id", "label_id")
# Steps that only wait, test or stop.
_PASSIVE_KEYS = {
    "condition", "delay", "stop", "variables", "wait_for_trigger", "wait_template",
}


def _as_list(value: Any) -> list:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _targets(step: dict) -> list[str] | None:
    """The explicit entity ids a service step acts on, or ``None`` when they
    cannot all be known up front (area/device targets, templates, ``all``)."""
    found: list[str] = []
    containers = [step]
    for key in ("target", "data", "data_template"):
        value = step.get(key)
        if value is None:
            continue
        if not isinstance(value, dict):
            return None
        containers.append(value)
    for container in containers:
        # ``device_id`` and friends widen the call beyond the named entities.
        if any(container.get(k) for k in _BROAD_TARGETS):
            return None
        for item in _as_list(container.get("entity_id")):
            if not isinstance(item, str) or "{" in item:
                return None
            found.extend(p.strip().lower() for p in item.split(",") if p.strip())
    if not found or any("." not in e for e in found):
        return None
    return found


def _looks_secure(hass, entity_id: str) -> bool:
    words = entity_id
    try:
        state = hass.states.get(entity_id)
        words += " " + str(state.attributes.get("friendly_name") or "")
    except Exception:
        pass
    return any(w in words.lower() for w in _SECURITY_WORDS)


def _service_problem(hass, service: Any, step: dict) -> str | None:
    if not isinstance(service, str) or "{" in service:
        return "a templated or unreadable service name"
    name = service.strip().lower()
    domain = name.split(".", 1)[0]
    if domain in _FREE_DOMAINS or name in _FREE_SERVICES:
        return None
    if name in _COMFORT_COVER_SERVICES:
        targets = _targets(step)
        if targets and all(voice_confirm.is_comfort_cover(hass, e) for e in targets):
            return None
        return f"{name} on a cover that is not known to be a blind or curtain"
    if domain in _SWITCH_DOMAINS:
        targets = _targets(step)
        if targets and not any(_looks_secure(hass, e) for e in targets):
            return None
        return f"{name} on a security-related or unnamed target"
    return f"the service {name}"


def _walk(hass, steps: Any, problems: list[str]) -> None:
    for step in _as_list(steps):
        if not isinstance(step, dict):
            problems.append("an unreadable action step")
            continue
        known = False
        if "service_template" in step:
            problems.append("a templated service name")
            known = True
        for key in ("action", "service"):
            if key in step:
                known = True
                problem = _service_problem(hass, step[key], step)
                if problem:
                    problems.append(problem)
        for key in ("sequence", "default", "then", "else"):
            if key in step:
                known = True
                _walk(hass, step[key], problems)
        if "if" in step:
            known = True
        if "choose" in step:
            known = True
            for branch in _as_list(step["choose"]):
                if isinstance(branch, dict):
                    _walk(hass, branch.get("sequence"), problems)
                else:
                    problems.append("an unreadable choose branch")
        if "repeat" in step:
            known = True
            repeat = step["repeat"]
            if isinstance(repeat, dict):
                _walk(hass, repeat.get("sequence"), problems)
            else:
                problems.append("an unreadable repeat block")
        if "parallel" in step:
            known = True
            _walk(hass, step["parallel"], problems)
        for key in ("event", "scene", "device_id", "set_conversation_response"):
            if key in step:
                known = True
                problems.append(f"a '{key}' step")
        if not known and not _PASSIVE_KEYS.intersection(step):
            problems.append("an action step of an unknown kind")


def review(hass, actions: Any) -> list[str]:
    """Reasons why ``actions`` need a person's review; empty means they may be
    installed unattended."""
    problems: list[str] = []
    try:
        _walk(hass, actions, problems)
    except Exception as exc:
        problems.append(f"actions that could not be checked ({exc})")
    return list(dict.fromkeys(problems))
