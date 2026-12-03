"""Private storage and authenticated serving of camera snapshots.

Face frames and intrusion stills used to live under ``<config>/www``, which Home
Assistant serves at ``/local`` without any authentication. They now live under
``<config>/jarvis/snapshots`` and are served at
``/api/jarvis/snapshot/<kind>/<file>``, which requires a signed-in user (face
frames: an administrator; intrusion stills are pushed to every household phone).

The approach follows the cknic fork of this integration (MIT).
"""
from __future__ import annotations

import logging
import os
import re
import shutil
from typing import Any, Optional

from .paths import config_path_str

_LOGGER = logging.getLogger(__name__)

URL_BASE = "/api/jarvis/snapshot"
KINDS = ("faces", "intrusion")
_ADMIN_KINDS = {"faces"}
_FILENAME = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*\.jpe?g")
_REGISTERED = "jarvis_snapshot_view"


def snapshot_dir(kind: str, hass: Any | None = None) -> str:
    return config_path_str("jarvis", "snapshots", kind, hass=hass)


def private_url(url: str) -> str:
    """Rewrite a stored pre-migration ``/local`` URL to the authenticated one."""
    for kind in KINDS:
        old = f"/local/jarvis/{kind}/"
        if url.startswith(old):
            return f"{URL_BASE}/{kind}/{url[len(old):]}"
    return url


def private_path(path: str) -> str:
    """Rewrite a stored pre-migration ``www`` file path to the private one."""
    for kind in KINDS:
        old = os.path.join("www", "jarvis", kind) + os.sep
        alt = old.replace(os.sep, "/")
        for marker in (old, alt):
            if marker in path:
                head, tail = path.split(marker, 1)
                return os.path.join(head, "jarvis", "snapshots", kind, tail)
    return path


def migrate(hass: Any | None = None) -> int:
    """Move snapshots out of the public ``www`` folder. Blocking; run on the
    executor. Returns the number of files moved. Never raises."""
    moved = 0
    for kind in KINDS:
        try:
            old = config_path_str("www", "jarvis", kind, hass=hass)
            if not os.path.isdir(old):
                continue
            new = snapshot_dir(kind, hass=hass)
            os.makedirs(new, exist_ok=True)
            for name in os.listdir(old):
                if name.lower().endswith((".jpg", ".jpeg")):
                    shutil.move(os.path.join(old, name), os.path.join(new, name))
                    moved += 1
            if not os.listdir(old):
                os.rmdir(old)
        except Exception as exc:
            _LOGGER.warning("JARVIS: could not move %s snapshots out of www: %s",
                            kind, exc)
    return moved


def resolve(hass: Any, kind: str, filename: str) -> Optional[str]:
    """The on-disk path for a request, or None when it is not acceptable."""
    if kind not in KINDS or not _FILENAME.fullmatch(filename or ""):
        return None
    base = os.path.realpath(snapshot_dir(kind, hass=hass))
    path = os.path.realpath(os.path.join(base, filename))
    return path if os.path.dirname(path) == base else None


def may_fetch(kind: str, user: Any) -> bool:
    if user is None or kind not in KINDS:
        return False
    return kind not in _ADMIN_KINDS or bool(getattr(user, "is_admin", False))


def _read(path: str) -> Optional[bytes]:
    try:
        with open(path, "rb") as handle:
            return handle.read()
    except OSError:
        return None


def register_view(hass: Any) -> None:
    """Register the HTTP view once."""
    if hass.data.get(_REGISTERED):
        return
    from aiohttp import web
    from homeassistant.components.http import HomeAssistantView

    class JarvisSnapshotView(HomeAssistantView):
        url = URL_BASE + "/{kind}/{filename}"
        name = "api:jarvis:snapshot"
        requires_auth = True

        async def get(self, request, kind: str, filename: str):
            if not may_fetch(kind, request.get("hass_user")):
                return web.Response(status=401)
            path = resolve(hass, kind, filename)
            data = await hass.async_add_executor_job(_read, path) if path else None
            if data is None:
                return web.Response(status=404)
            return web.Response(body=data, content_type="image/jpeg",
                                headers={"Cache-Control": "no-store"})

    hass.http.register_view(JarvisSnapshotView())
    hass.data[_REGISTERED] = True
