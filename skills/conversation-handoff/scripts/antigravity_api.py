"""UTF-8-safe HTTP+JSON client for Antigravity's local ConversationService."""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from typing import Any

_SERVICE_PREFIX = "/product.v1.ConversationService"
_TIER_ALIASES = {"flash_lite", "flash", "pro"}


class ApiError(Exception):
    """Raised when ConversationService calls fail or are blocked by sandbox."""

    def __init__(self, message: str, *, status: int = 0, is_sandbox_blocked: bool = False):
        super().__init__(message)
        self.status = status
        self.is_sandbox_blocked = is_sandbox_blocked


_LITE_TOKEN_RE = re.compile(r"(?:^|[-_./])(lite|mini|haiku)(?:$|[-_./])")
_PRO_TOKEN_RE = re.compile(r"(?:^|[-_./])(neon|carbon|pro|opus|sonnet)(?:$|[-_./])")


def model_to_tier(model_id: str) -> str:
    """Map a concrete Antigravity model ID to a safe ConversationService tier alias."""
    low = (model_id or "").lower().strip()
    if low in _TIER_ALIASES:
        return low
    if _LITE_TOKEN_RE.search(low):
        return "flash_lite"
    if _PRO_TOKEN_RE.search(low):
        return "pro"
    return "flash"


class ConversationServiceClient:
    """Minimal Connect HTTP+JSON client using injected ANTIGRAVITY_* env vars."""

    def __init__(
        self,
        address: str | None = None,
        csrf_token: str | None = None,
        timeout: float = 15.0,
    ):
        self.address = (address or os.environ.get("ANTIGRAVITY_LS_ADDRESS", "")).strip()
        self.csrf_token = (csrf_token or os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "")).strip()
        self.timeout = timeout

    def is_configured(self) -> bool:
        return bool(self.address and self.csrf_token)

    def _post(self, method: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not self.is_configured():
            raise ApiError(
                "ANTIGRAVITY_LS_ADDRESS or ANTIGRAVITY_CSRF_TOKEN is not set in environment.",
                is_sandbox_blocked=True,
            )

        url = f"http://{self.address}{_SERVICE_PREFIX}/{method}"
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json; charset=utf-8",
                "Connect-Protocol-Version": "1",
                "x-antigravity-csrf-token": self.csrf_token,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return json.loads(raw) if raw.strip() else {}
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace") if exc.fp else str(exc)
            sandbox = exc.code == 403 or "not allowed for HTTP" in err_body
            raise ApiError(
                f"{method} failed (HTTP {exc.code}): {err_body}",
                status=exc.code,
                is_sandbox_blocked=sandbox,
            ) from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise ApiError(
                f"{method} connection failed: {exc}",
                is_sandbox_blocked=True,
            ) from exc

    def get_conversation(self, conversation_id: str) -> dict[str, Any]:
        return self._post("GetConversation", {"conversationId": conversation_id})

    def list_conversations(
        self,
        *,
        project_id: str | None = None,
        page_size: int = 20,
        include_archived: bool = False,
        tags: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        payload: dict[str, Any] = {
            "pageSize": min(max(page_size, 1), 100),
            "includeArchived": include_archived,
        }
        if project_id:
            payload["projectId"] = project_id
        if tags:
            payload["tags"] = tags
        res = self._post("ListConversations", payload)
        return list(res.get("conversations") or [])

    def create_conversation(
        self,
        *,
        title: str,
        prompt_text: str | None = None,
        project_id: str | None = None,
        environment_id: str | None = None,
        model: str | None = None,
        tags: list[str] | None = None,
    ) -> tuple[dict[str, Any], str]:
        """Create a conversation with automatic model-ID-to-tier fallback on HTTP 400."""
        base_payload: dict[str, Any] = {}
        if project_id:
            base_payload["projectId"] = project_id
            if environment_id:
                base_payload["environmentId"] = environment_id
        if title:
            base_payload["title"] = title
        if tags:
            base_payload["tags"] = tags
        if prompt_text:
            base_payload["prompt"] = [{"text": prompt_text}]

        requested = (model or "").strip()
        if requested:
            payload = {**base_payload, "model": requested}
            try:
                res = self._post("CreateConversation", payload)
                return res, requested
            except ApiError as exc:
                fallback = model_to_tier(requested)
                if exc.status == 400 and fallback != requested:
                    res = self._post("CreateConversation", {**base_payload, "model": fallback})
                    return res, fallback
                raise

        res = self._post("CreateConversation", base_payload)
        return res, "default"

    def update_conversation(
        self, conversation_id: str, annotations: dict[str, Any]
    ) -> dict[str, Any]:
        return self._post(
            "UpdateConversation",
            {"conversationId": conversation_id, "annotations": annotations},
        )
