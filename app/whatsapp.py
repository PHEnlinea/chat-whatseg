from __future__ import annotations

import json
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from typing import Any

from .settings import Settings


@dataclass(frozen=True)
class SendResult:
    ok: bool
    status: str
    provider_id: str = ""
    error: str = ""
    raw: dict[str, Any] | None = None


class WhatsAppClient:
    def __init__(self, settings: Settings):
        self.settings = settings

    @property
    def endpoint(self) -> str:
        return (
            f"https://graph.facebook.com/{self.settings.whatsapp_graph_version}/"
            f"{self.settings.whatsapp_phone_number_id}/messages"
        )

    def send_text(self, to: str, body: str) -> SendResult:
        payload = {
            "messaging_product": "whatsapp",
            "to": to,
            "type": "text",
            "text": {"preview_url": False, "body": body},
        }
        return self._send(payload)

    def send_template(
        self, to: str, template_name: str, language_code: str = "es"
    ) -> SendResult:
        payload = {
            "messaging_product": "whatsapp",
            "to": to,
            "type": "template",
            "template": {
                "name": template_name,
                "language": {"code": language_code or "es"},
            },
        }
        return self._send(payload)

    def _send(self, payload: dict[str, Any]) -> SendResult:
        if self.settings.whatsapp_dry_run:
            return SendResult(
                ok=True,
                status="dry-run",
                provider_id=f"dry-run-{uuid.uuid4().hex[:12]}",
                raw={"dry_run": True, "payload": payload},
            )

        if not self.settings.whatsapp_configured:
            return SendResult(
                ok=False,
                status="failed",
                error="Missing WHATSAPP_ACCESS_TOKEN or WHATSAPP_PHONE_NUMBER_ID.",
            )

        data = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            self.endpoint,
            data=data,
            method="POST",
            headers={
                "Authorization": f"Bearer {self.settings.whatsapp_access_token}",
                "Content-Type": "application/json",
            },
        )

        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                raw_body = response.read().decode("utf-8")
                parsed = json.loads(raw_body) if raw_body else {}
        except urllib.error.HTTPError as exc:
            error_body = exc.read().decode("utf-8", errors="replace")
            return SendResult(
                ok=False,
                status="failed",
                error=f"HTTP {exc.code}: {error_body[:500]}",
            )
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            return SendResult(ok=False, status="failed", error=str(exc))

        message_id = ""
        messages = parsed.get("messages")
        if isinstance(messages, list) and messages:
            message_id = str(messages[0].get("id", ""))

        return SendResult(
            ok=True,
            status="sent",
            provider_id=message_id,
            raw=parsed,
        )


class WhatsAppWebClient:
    def __init__(self, settings: Settings, account_id: int = 1):
        self.settings = settings
        self.account_id = int(account_id or 1)

    def get_status(self) -> dict[str, Any]:
        return self._request("GET", "/status")

    def get_messages(self) -> list[dict[str, Any]]:
        payload = self._request("GET", "/messages")
        messages = payload.get("messages", [])
        return messages if isinstance(messages, list) else []

    def start(self) -> dict[str, Any]:
        return self._request("POST", "/start", {})

    def logout(self) -> dict[str, Any]:
        return self._request("POST", "/logout", {})

    def reset(self) -> dict[str, Any]:
        return self._request("POST", "/reset", {})

    def pairing_code(self, phone: str) -> dict[str, Any]:
        return self._request("POST", "/pairing-code", {"phone": phone})

    def profile_picture(
        self, phone: str, reply_jid: str = "", remote_jid: str = ""
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/profile-picture",
            {"phone": phone, "replyJid": reply_jid, "remoteJid": remote_jid},
        )

    def send_text(self, to: str, body: str, reply_jid: str = "") -> SendResult:
        try:
            payload = self._request(
                "POST",
                "/send",
                {"phone": to, "jid": reply_jid, "text": body},
            )
        except RuntimeError as exc:
            return SendResult(ok=False, status="failed", error=str(exc))
        return SendResult(
            ok=True,
            status="sent",
            provider_id=str(payload.get("id", "")),
            raw=payload,
        )

    def send_media(
        self,
        to: str,
        file_path: str,
        mime_type: str,
        file_name: str,
        caption: str = "",
        reply_jid: str = "",
    ) -> SendResult:
        try:
            payload = self._request(
                "POST",
                "/send-media",
                {
                    "phone": to,
                    "jid": reply_jid,
                    "filePath": file_path,
                    "mimeType": mime_type,
                    "fileName": file_name,
                    "caption": caption,
                },
            )
        except RuntimeError as exc:
            return SendResult(ok=False, status="failed", error=str(exc))
        return SendResult(
            ok=True,
            status="sent",
            provider_id=str(payload.get("id", "")),
            raw=payload,
        )

    def _request(
        self, method: str, path: str, payload: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        separator = "&" if "?" in path else "?"
        url = (
            self.settings.whatsapp_bridge_url.rstrip()
            .rstrip("/")
            + path
            + f"{separator}accountId={self.account_id}"
        )
        data = None
        if payload is not None:
            payload = {**payload, "accountId": self.account_id}
            data = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {self.settings.whatsapp_bridge_token}",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                raw_body = response.read().decode("utf-8")
                parsed = json.loads(raw_body) if raw_body else {}
        except urllib.error.HTTPError as exc:
            error_body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Bridge HTTP {exc.code}: {error_body[:300]}") from exc
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise RuntimeError(str(exc)) from exc

        if not parsed.get("ok", False):
            raise RuntimeError(str(parsed.get("error", "Bridge request failed")))
        return parsed
