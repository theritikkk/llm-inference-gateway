from __future__ import annotations

from typing import Any


class GatewayError(Exception):
    def __init__(
        self,
        status_code: int,
        message: str,
        *,
        code: str | None = None,
        type: str = "invalid_request_error",
        param: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.code = code
        self.type = type
        self.param = param
        self.headers = headers or {}

    def body(self) -> dict[str, Any]:
        return {
            "error": {
                "message": self.message,
                "type": self.type,
                "param": self.param,
                "code": self.code,
            }
        }


class UpstreamError(Exception):
    """Failure while talking to a model backend.

    `retryable` means "another backend *might* succeed". `kind` is used for
    metrics and for the in-band error event once headers are already out.
    """

    def __init__(
        self,
        message: str,
        *,
        kind: str = "upstream_error",
        status_code: int | None = None,
        retryable: bool = True,
        retry_after_s: float | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.kind = kind
        self.status_code = status_code
        self.retryable = retryable
        self.retry_after_s = retry_after_s


class NoBackendAvailable(GatewayError):
    def __init__(self, model: str, detail: str = "") -> None:
        msg = f"no healthy backend available for model {model!r}"
        if detail:
            msg += f": {detail}"
        super().__init__(503, msg, code="no_backend_available", type="server_error")
