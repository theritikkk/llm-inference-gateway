from __future__ import annotations

import hmac
from dataclasses import dataclass

from fastapi import Request

from .config import Settings, TenantConfig
from .errors import GatewayError


@dataclass(slots=True)
class TenantContext:
    tenant: str
    api_key: str
    rpm: int
    tpm: int
    request_burst: int
    token_burst: int
    models: list[str]
    hosted_calls_per_min: int = 0

    def allows_model(self, model: str) -> bool:
        return "*" in self.models or model in self.models


ANONYMOUS = TenantConfig(
    api_key="anonymous",
    tenant="anonymous",
    rpm=60,
    tpm=20_000,
    request_burst=10,
    token_burst=5_000,
)


def tenant_from_request(request: Request) -> TenantContext:
    settings: Settings = request.app.state.settings
    header = request.headers.get("authorization", "")
    key = header[7:].strip() if header.lower().startswith("bearer ") else ""
    if not key:
        key = request.headers.get("x-api-key", "").strip()

    if not key:
        if settings.allow_anonymous:
            cfg = ANONYMOUS
        else:
            raise GatewayError(
                401,
                "missing API key; pass Authorization: Bearer <key>",
                code="invalid_api_key",
                type="authentication_error",
            )
    else:
        cfg = _lookup_key(settings, key)
        if cfg is None:
            raise GatewayError(
                401,
                "invalid API key",
                code="invalid_api_key",
                type="authentication_error",
            )

    return TenantContext(
        tenant=cfg.tenant,
        api_key=cfg.api_key,
        rpm=cfg.rpm,
        tpm=cfg.tpm,
        request_burst=cfg.request_burst or max(1, cfg.rpm // 60),
        token_burst=cfg.token_burst or max(1, cfg.tpm // 60),
        models=list(cfg.models),
        hosted_calls_per_min=cfg.hosted_calls_per_min,
    )


def _lookup_key(settings: Settings, key: str) -> TenantConfig | None:
    # Constant-time comparison against every configured key. The map is small
    # and tenant keys are high entropy; this avoids a timing oracle on prefix.
    found: TenantConfig | None = None
    for candidate, cfg in settings.tenants.items():
        if hmac.compare_digest(candidate, key):
            found = cfg
    return found


async def require_admin(request: Request) -> None:
    settings: Settings = request.app.state.settings
    token = request.headers.get("x-admin-token", "")
    if not token:
        auth = request.headers.get("authorization", "")
        token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    if token and hmac.compare_digest(token, settings.admin_token):
        return

    sid = request.cookies.get("gw_admin", "")
    sessions = getattr(request.app.state, "sessions", None)
    if sid and sessions is not None and await sessions.valid(sid):
        return

    raise GatewayError(403, "admin token required", code="forbidden", type="permission_error")
