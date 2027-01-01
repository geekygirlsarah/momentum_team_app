from __future__ import annotations

import json
import os
import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from django.conf import settings

from programs.models.fields import get_fernet

STAGING_TTL_SECONDS = 60 * 60
STAGING_ROOT = "private/import_staging"


@dataclass
class StagedImport:
    token: str
    path: Path
    payload: dict[str, Any]


def _staging_dir(org_id: int) -> Path:
    root = Path(settings.MEDIA_ROOT) / STAGING_ROOT / str(org_id)
    root.mkdir(parents=True, exist_ok=True)
    return root


def _path_for(org_id: int, token: str) -> Path:
    safe = "".join(ch for ch in token if ch.isalnum() or ch in "-_")
    if safe != token or len(token) < 20:
        raise ValueError("Invalid import token.")
    return _staging_dir(org_id) / f"{safe}.json.enc"


def cleanup_expired(org_id: int) -> None:
    directory = Path(settings.MEDIA_ROOT) / STAGING_ROOT / str(org_id)
    if not directory.exists():
        return
    now = time.time()
    for path in directory.glob("*.json.enc"):
        try:
            if now - path.stat().st_mtime > STAGING_TTL_SECONDS:
                path.unlink(missing_ok=True)
        except OSError:
            continue


def save_staged(org_id: int, user_id: int, payload: dict[str, Any]) -> str:
    cleanup_expired(org_id)
    token = secrets.token_urlsafe(24)
    payload = {
        **payload,
        "org_id": org_id,
        "user_id": user_id,
        "token": token,
        "created_at": time.time(),
    }
    data = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
    encrypted = get_fernet().encrypt(data)
    path = _path_for(org_id, token)
    path.write_bytes(encrypted)
    return token


def load_staged(org_id: int, user_id: int, token: str) -> dict[str, Any] | None:
    try:
        path = _path_for(org_id, token)
    except ValueError:
        return None
    if not path.exists():
        return None
    try:
        if time.time() - path.stat().st_mtime > STAGING_TTL_SECONDS:
            path.unlink(missing_ok=True)
            return None
        encrypted = path.read_bytes()
        payload = json.loads(get_fernet().decrypt(encrypted).decode("utf-8"))
    except Exception:
        return None
    if payload.get("org_id") != org_id or payload.get("user_id") != user_id:
        return None
    payload["token"] = token
    return payload


def delete_staged(org_id: int, token: str) -> None:
    try:
        path = _path_for(org_id, token)
    except ValueError:
        return
    try:
        path.unlink(missing_ok=True)
    except OSError:
        return
