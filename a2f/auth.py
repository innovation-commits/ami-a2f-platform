"""Authentication and role-based permissions.

Permissions are checked on the server for every endpoint (see `require`). The database adds a
second layer through row-level security (see sql/0001_core.sql).
"""
from __future__ import annotations

import hashlib
import secrets

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError

_ph = PasswordHasher()

ROLES = ("admin", "analyst", "reviewer", "publisher", "advisor", "external_viewer")

# Capability -> roles allowed. Single source of truth for the server and the UI menus.
PERMISSIONS: dict[str, tuple[str, ...]] = {
    "catalogue.read_internal": ("admin", "analyst", "reviewer", "publisher", "advisor"),
    "catalogue.read_published": ROLES,
    "catalogue.edit": ("admin", "analyst"),
    "catalogue.verify": ("admin", "reviewer"),
    "catalogue.publish": ("admin", "publisher"),
    "rules.approve": ("admin", "publisher"),
    "discovery.read": ("admin", "analyst", "reviewer", "publisher"),
    "discovery.triage": ("admin", "analyst", "reviewer"),
    "discovery.verify": ("admin", "reviewer"),
    "discovery.approve": ("admin", "publisher"),
    "sources.read": ("admin", "analyst", "reviewer", "publisher"),
    "sources.manage": ("admin", "analyst"),
    "sources.approve": ("admin",),
    "sources.run": ("admin", "analyst"),
    "match.use": ("admin", "advisor"),
    "admin.users": ("admin",),
    "admin.taxonomy": ("admin",),
    "admin.audit": ("admin", "publisher"),
    "admin.import": ("admin",),
    "programmes.manage": ("admin", "publisher"),
    "exports.published": ("admin", "publisher", "advisor", "external_viewer", "analyst", "reviewer"),
    "dashboard.read": ("admin", "analyst", "reviewer", "publisher", "advisor"),
}


def can(role: str | None, capability: str) -> bool:
    return bool(role) and role in PERMISSIONS.get(capability, ())


def hash_password(pw: str) -> str:
    return _ph.hash(pw)


def verify_password(hash_: str, pw: str) -> bool:
    try:
        return _ph.verify(hash_, pw)
    except (VerifyMismatchError, Exception):
        return False


def new_api_key() -> tuple[str, str]:
    raw = "a2f_" + secrets.token_urlsafe(32)
    return raw, hash_api_key(raw)


def hash_api_key(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()
