"""Scope helpers for fleet-deployer initiator tokens."""

from __future__ import annotations

DEPLOY_SCOPES = frozenset(
    {"deploy:read", "deploy:plan", "deploy:execute", "deploy:confirm", "deploy:admin"}
)
DEPLOY_READ = "deploy:read"
DEPLOY_PLAN = "deploy:plan"
DEPLOY_EXECUTE = "deploy:execute"
DEPLOY_CONFIRM = "deploy:confirm"
DEPLOY_ADMIN = "deploy:admin"


def has_deploy_scope(scopes: frozenset[str] | set[str], required: str) -> bool:
    have = frozenset(scopes)
    if DEPLOY_ADMIN in have:
        return required in DEPLOY_SCOPES
    return required in have


def is_deployer_scope(scope: str) -> bool:
    return scope in DEPLOY_SCOPES
