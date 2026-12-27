from __future__ import annotations

import json
import mimetypes
import re
import threading
import time
import uuid
from datetime import datetime
from email.parser import BytesParser
from email.policy import default as email_policy
from html import escape
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote_plus, urlparse

from . import ai
from . import database as db
from .settings import Settings, load_settings
from .whatsapp import WhatsAppClient, WhatsAppWebClient


SETTINGS = load_settings()
PHONE_RE = re.compile(r"\D+")
MAX_UPLOAD_BYTES = 50 * 1024 * 1024
MESSAGE_EVENTS = threading.Condition()
MESSAGE_VERSION = 0
PROFILE_SYNC_LOCK = threading.Lock()
PROFILE_SYNC_RUNNING = False
PROFILE_SYNC_LAST_AT = 0.0
PROPERTY_AUTO_CLOSE_SECONDS = 15 * 60
PROPERTY_STATE_LABELS = {
    "PENDIENTE_SELECCION": "Pendiente seleccion",
    "CONFIRMANDO_IDENTIFICACION": "Confirmando identidad",
    "PIDIENDO_NOMBRE": "Pidiendo nombre",
    "PIDIENDO_TORRE": "Pidiendo torre",
    "PIDIENDO_APARTAMENTO": "Pidiendo apartamento",
    "ESPERANDO_ASIGNACION": "Esperando asignacion",
    "ACTIVO": "Activo",
    "CERRADO": "Cerrado",
    "ARCHIVADO": "Archivado",
}


def normalize_phone(raw: str) -> str:
    return PHONE_RE.sub("", raw or "")


def clean_reply_jid(raw: str) -> str:
    value = str(raw or "").strip()
    return value if re.fullmatch(r"[0-9A-Za-z_.:-]+@(s\.whatsapp\.net|lid|g\.us)", value) else ""


def h(value: Any) -> str:
    return escape(str(value or ""), quote=True)


def short(value: str, length: int = 90) -> str:
    value = value or ""
    if len(value) <= length:
        return value
    return value[: length - 3] + "..."


def property_state_label(value: str) -> str:
    return PROPERTY_STATE_LABELS.get(value, value or "Sin estado")


def property_area_label(value: str) -> str:
    if value == "PORTERIA":
        return "Porteria"
    if value == "ADMINISTRACION":
        return "Administracion"
    return "Sin area"


def property_role_for_area(area: str) -> str:
    if area == "PORTERIA":
        return "PORTERIA"
    if area == "ADMINISTRACION":
        return "ADMINISTRADOR"
    return ""


def property_area_for_role(role: str) -> str:
    if role == "PORTERIA":
        return "PORTERIA"
    if role == "ADMINISTRADOR":
        return "ADMINISTRACION"
    return ""


def property_parse_area(text: str) -> str:
    value = str(text or "").strip().lower()
    if value in {"1", "porteria", "porteria", "seguridad", "guardia"}:
        return "PORTERIA"
    if value in {"2", "administracion", "administrador", "admin"}:
        return "ADMINISTRACION"
    return ""


def property_is_yes(text: str) -> bool:
    value = str(text or "").strip().lower()
    return value in {"si", "s", "ok", "continuar", "claro", "yes"}


def property_wants_close(text: str) -> bool:
    value = str(text or "").strip().lower()
    return value in {
        "cerrar",
        "cerrar chat",
        "cerrar sesion",
        "cerrar sesión",
        "finalizar",
        "finalizar chat",
        "terminar",
        "terminar chat",
    }


def property_plain_text(body: str) -> str:
    raw = str(body or "").strip()
    if not raw:
        return ""
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return raw
    if not isinstance(payload, dict):
        return raw
    return str(
        payload.get("text")
        or payload.get("mediaLabel")
        or payload.get("messageType")
        or ""
    ).strip()


def append_close_hint(text: str) -> str:
    base = str(text or "").strip()
    if not base:
        return "Si ya terminamos, responde CERRAR para finalizar la conversacion."
    hint = "Si ya terminamos, responde CERRAR para finalizar la conversacion."
    if "CERRAR" in base.upper():
        return base
    return f"{base}\n\n{hint}"


def message_display_text(message: dict[str, Any]) -> str:
    body = str(message.get("body", "") or "")
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        return body
    if not isinstance(payload, dict):
        return body
    return str(
        payload.get("text")
        or payload.get("mediaLabel")
        or payload.get("messageType")
        or body
    )


def render_message_content(message: dict[str, Any], limit: int = 180) -> str:
    body = str(message.get("body", "") or "")
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        return h(short(body, limit))
    if not isinstance(payload, dict):
        return h(short(body, limit))

    text = str(
        payload.get("text")
        or payload.get("mediaLabel")
        or payload.get("messageType")
        or ""
    )
    media_url = str(payload.get("mediaUrl", "") or "")
    media_kind = str(payload.get("mediaKind", "") or "")
    mime_type = str(payload.get("mimeType", "") or "")
    file_name = str(payload.get("fileName", "") or "")
    if media_url.startswith("/media/"):
        if media_kind == "image":
            return (
                f'<div class="media-message">'
                f'<a href="{h(media_url)}" data-image-modal="1" data-image-src="{h(media_url)}" data-image-alt="{h(text or "Imagen recibida")}">'
                f'<img class="media-thumb" src="{h(media_url)}" alt="{h(text or "Imagen recibida")}">'
                f"</a>"
                f'<span>{h(short(text or "Imagen recibida", limit))}</span>'
                f"</div>"
            )
        if media_kind == "video":
            return (
                f'<div class="media-message">'
                f'<video class="media-thumb" src="{h(media_url)}" controls></video>'
                f'<span>{h(short(text or "Video recibido", limit))}</span>'
                f"</div>"
            )
        if media_kind == "audio":
            return (
                f'<div class="media-message">'
                f'<audio src="{h(media_url)}" controls></audio>'
                f'<span>{h(short(text or "Audio recibido", limit))}</span>'
                f"</div>"
            )
        label = text or file_name or "Archivo recibido"
        return (
            f'<a class="media-link" href="{h(media_url)}" target="_blank" rel="noopener">'
            f'{h(short(label, limit))}'
            f"</a>"
        )

    fallback = text or {
        "image": "Imagen recibida",
        "video": "Video recibido",
        "audio": "Audio recibido",
        "document": "Documento recibido",
        "sticker": "Sticker recibido",
    }.get(media_kind, "")
    if not fallback and mime_type:
        fallback = f"Archivo recibido ({mime_type})"
    if not fallback and payload.get("id") and payload.get("remoteJid"):
        fallback = "Mensaje multimedia recibido"
    return h(short(fallback or body, limit))


def render_bridge_content(message: dict[str, Any], limit: int = 180) -> str:
    text = str(
        message.get("text")
        or message.get("mediaLabel")
        or message.get("messageType")
        or ""
    )
    media_url = str(message.get("mediaUrl", "") or "")
    media_kind = str(message.get("mediaKind", "") or "")
    file_name = str(message.get("fileName", "") or "")
    if media_url.startswith("/media/") and media_kind == "image":
        return (
            f'<div class="media-message">'
            f'<a href="{h(media_url)}" data-image-modal="1" data-image-src="{h(media_url)}" data-image-alt="{h(text or "Imagen recibida")}">'
            f'<img class="media-thumb" src="{h(media_url)}" alt="{h(text or "Imagen recibida")}">'
            f"</a>"
            f'<span>{h(short(text or "Imagen recibida", limit))}</span>'
            f"</div>"
        )
    if media_url.startswith("/media/") and media_kind == "video":
        return (
            f'<div class="media-message">'
            f'<video class="media-thumb" src="{h(media_url)}" controls></video>'
            f'<span>{h(short(text or "Video recibido", limit))}</span>'
            f"</div>"
        )
    if media_url.startswith("/media/") and media_kind == "audio":
        return (
            f'<div class="media-message">'
            f'<audio src="{h(media_url)}" controls></audio>'
            f'<span>{h(short(text or "Audio recibido", limit))}</span>'
            f"</div>"
        )
    if media_url.startswith("/media/"):
        return (
            f'<a class="media-link" href="{h(media_url)}" target="_blank" rel="noopener">'
            f'{h(short(text or file_name or "Archivo recibido", limit))}'
            f"</a>"
        )
    return h(short(text, limit))


def media_kind_for_mime(mime_type: str) -> str:
    if mime_type.startswith("image/"):
        return "image"
    if mime_type.startswith("video/"):
        return "video"
    if mime_type.startswith("audio/"):
        return "audio"
    return "document"


def media_label_for_kind(kind: str, direction: str = "inbound") -> str:
    suffix = "enviado" if direction == "outbound" else "recibido"
    return {
        "image": f"Imagen {suffix}",
        "video": f"Video {suffix}",
        "audio": f"Audio {suffix}",
        "document": f"Documento {suffix}",
        "sticker": f"Sticker {suffix}",
    }.get(kind, f"Archivo {suffix}")


def safe_upload_name(filename: str, mime_type: str) -> str:
    original = Path(filename or "archivo").name
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(original).stem).strip("._") or "archivo"
    ext = Path(original).suffix.lower()
    guessed = mimetypes.guess_extension(mime_type or "")
    if not ext and guessed:
        ext = guessed
    return f"{uuid.uuid4().hex}_{stem[:60]}{ext[:12]}"


def message_status_label(status: str) -> str:
    return {
        "sent": "Enviado",
        "received": "Recibido",
        "failed": "Fallido",
        "dry-run": "Simulado",
    }.get(status, status or "")


def notice_from_query(query: dict[str, list[str]]) -> str:
    raw = query.get("notice", [""])[0]
    return unquote_plus(raw) if raw else ""


def notify_message_change() -> None:
    global MESSAGE_VERSION
    with MESSAGE_EVENTS:
        MESSAGE_VERSION += 1
        MESSAGE_EVENTS.notify_all()


class App:
    def __init__(self, settings: Settings):
        self.settings = settings
        db.init_db(settings.db_path)

    def render_layout(
        self, title: str, active: str, body: str, account_id: int | None = None
    ) -> str:
        if account_id:
            account_qs = f"?account_id={int(account_id)}"
            nav_items = [
                ("devices", "/devices", "Dispositivos"),
                ("device", f"/device{account_qs}", "Panel"),
                ("messages", f"/messages{account_qs}", "Mensajes"),
                ("property", f"/property{account_qs}", "PH Chat"),
                ("contacts", f"/contacts{account_qs}", "Contactos"),
                ("campaigns", f"/campaigns{account_qs}", "Campanas"),
            ]
        else:
            nav_items = [
                ("devices", "/devices", "Dispositivos"),
                ("settings", "/settings", "Ajustes"),
            ]
        nav = "\n".join(
            f'<a class="{ "active" if key == active else "" }" href="{href}" title="{label}">'
            f'<span>{label[0]}</span><span>{label}</span></a>'
            for key, href, label in nav_items
        )
        mode = (
            '<span class="pill warn">Dry-run activo</span>'
            if self.settings.whatsapp_dry_run
            else '<span class="pill ok">Envio real</span>'
        )
        return f"""<!doctype html>
<html lang="es">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{h(title)} - {h(self.settings.app_name)}</title>
  <link rel="stylesheet" href="/static/app.css?v=20260602-01">
  <script src="/static/app.js?v=20260602-01" defer></script>
</head>
<body data-auto-refresh="{h(active)}">
  <div class="shell">
    <aside class="sidebar">
      <a class="brand" href="/devices">
        <span class="brand-mark">C</span>
        <span>{h(self.settings.app_name)}</span>
      </a>
      <nav class="nav" aria-label="Principal">{nav}</nav>
    </aside>
    <main class="main">
      <div class="topbar">
        <div>
          <h1>{h(title)}</h1>
          <p class="subtitle">Operacion propia para WhatsApp Cloud API.</p>
        </div>
        {mode}
      </div>
      <div id="page-content">{body}</div>
    </main>
  </div>
  <div id="image-modal" class="image-modal" hidden aria-hidden="true">
    <button type="button" class="image-modal-close" data-image-modal-close aria-label="Cerrar">x</button>
    <img alt="Vista previa">
  </div>
</body>
</html>"""

    def render_notice(self, text: str) -> str:
        if not text:
            return ""
        return f'<div class="notice">{h(text)}</div>'

    def render_chat_avatar(self, name: str, fallback: str, photo_url: str = "") -> str:
        label = (name or fallback or "C")[:1].upper()
        alt = name or fallback or "Contacto"
        if photo_url:
            return (
                f'<span class="chat-avatar has-photo">'
                f'<img src="{h(photo_url)}" alt="{h(alt)}" loading="lazy">'
                f"</span>"
            )
        return f'<span class="chat-avatar">{h(label)}</span>'

    def render_dashboard(self, query: dict[str, list[str]]) -> str:
        counts = db.get_counts(self.settings.db_path)
        messages = db.list_messages(self.settings.db_path, 8)
        campaigns = db.list_campaigns(self.settings.db_path, 5)
        stats = "".join(
            [
                f'<div class="stat"><strong>{counts["contacts"]}</strong><span>Contactos activos</span></div>',
                f'<div class="stat"><strong>{counts["opted_in"]}</strong><span>Con opt-in</span></div>',
                f'<div class="stat"><strong>{counts["campaigns"]}</strong><span>Campanas</span></div>',
                f'<div class="stat"><strong>{counts["messages"]}</strong><span>Mensajes registrados</span></div>',
            ]
        )
        campaign_rows = self.render_campaign_rows(campaigns, compact=True)
        message_rows = self.render_message_rows(messages)
        body = f"""
{self.render_notice(notice_from_query(query))}
<section class="grid stats">{stats}</section>
<section class="panel">
  <div class="panel-head">
    <h2>Campanas recientes</h2>
    <a class="button" href="/campaigns">Abrir</a>
  </div>
  <div class="table-wrap">
    {campaign_rows}
  </div>
</section>
<section class="panel">
  <div class="panel-head">
    <h2>Actividad</h2>
    <a class="button" href="/messages">Ver todo</a>
  </div>
  <div class="table-wrap">
    {message_rows}
  </div>
</section>
"""
        return self.render_layout("Panel", "dashboard", body)

    def render_contacts(self, query: dict[str, list[str]]) -> str:
        accounts = db.list_whatsapp_accounts(self.settings.db_path)
        selected_account_id = self.selected_account_id(query)
        contacts = db.list_contacts(self.settings.db_path, account_id=selected_account_id)
        rows = "".join(
            f"""
<tr>
  <td><strong>{h(contact["name"])}</strong><br><span class="muted">{h(contact["tag"])}</span></td>
  <td>{h(contact["phone"])}</td>
  <td><span class="status">{'Opt-in' if contact["opt_in"] else 'Sin opt-in'}</span></td>
  <td>{h(contact["updated_at"])}</td>
  <td>
    <form action="/contacts/{contact["id"]}/archive" method="post">
      <input type="hidden" name="account_id" value="{int(selected_account_id)}">
      <button class="danger" type="submit">Archivar</button>
    </form>
  </td>
</tr>
"""
            for contact in contacts
        )
        table = (
            f"""
<table>
  <thead>
    <tr><th>Contacto</th><th>Telefono</th><th>Permiso</th><th>Actualizado</th><th></th></tr>
  </thead>
  <tbody>{rows}</tbody>
</table>
"""
            if contacts
            else '<div class="empty">Sin contactos activos.</div>'
        )
        body = f"""
{self.render_notice(notice_from_query(query))}
{self.render_account_selector(accounts, selected_account_id, "/contacts")}
<section class="panel">
  <div class="panel-head"><h2>Nuevo contacto</h2></div>
  <div class="panel-body">
    <form class="form-grid" action="/contacts" method="post">
      <input type="hidden" name="account_id" value="{int(selected_account_id)}">
      <div class="field">
        <label for="name">Nombre</label>
        <input id="name" name="name" autocomplete="name" required>
      </div>
      <div class="field">
        <label for="phone">Telefono</label>
        <input id="phone" name="phone" inputmode="tel" placeholder="573001112233" required>
      </div>
      <div class="field">
        <label for="tag">Etiqueta</label>
        <input id="tag" name="tag" placeholder="cliente">
      </div>
      <label class="check">
        <input name="opt_in" type="checkbox" checked>
        <span>Opt-in</span>
      </label>
      <button class="primary" type="submit">+ Guardar</button>
    </form>
  </div>
</section>
<section class="panel">
  <div class="panel-head"><h2>Contactos</h2><span class="pill">{len(contacts)} activos</span></div>
  <div class="table-wrap">{table}</div>
</section>
"""
        return self.render_layout("Contactos", "contacts", body, selected_account_id)

    def render_devices(self, query: dict[str, list[str]]) -> str:
        accounts = db.list_whatsapp_accounts(self.settings.db_path)
        state_labels = {
            "open": "Activo",
            "qr": "Esperando escaneo",
            "starting": "Iniciando",
            "logged_out": "Sesion cerrada",
            "closed": "Desconectado",
            "restarting": "Reiniciando",
            "bridge_offline": "Puente apagado",
            "stopped": "Inactivo",
            "pairing_code": "Codigo generado",
        }
        enriched_accounts = []
        for account in accounts:
            connection = "bridge_offline"
            try:
                status = WhatsAppWebClient(self.settings, int(account["id"])).get_status()
                connection = str(status.get("connection", "unknown") or "unknown")
            except RuntimeError:
                connection = "bridge_offline"
            enriched_accounts.append((account, connection, state_labels.get(connection, connection)))
        rows = "".join(
            f"""
<tr>
  <td>
    <strong>{h(account["name"])}</strong><br>
    <span class="muted">{h(account["phone"] or "Pendiente de vincular")}</span>
  </td>
  <td><span class="status {h(connection)}">{h(state_label)}</span></td>
  <td>{h(account["updated_at"])}</td>
  <td>
    <div class="device-row-actions">
      <a class="button primary" href="/device?account_id={int(account["id"])}">Entrar al panel</a>
      <form action="/device/accounts/delete" method="post">
        <input type="hidden" name="account_id" value="{int(account["id"])}">
        <button class="danger" type="submit">Eliminar</button>
      </form>
    </div>
  </td>
</tr>
"""
            for account, connection, state_label in enriched_accounts
        )
        table = (
            f"""
<table>
  <thead>
    <tr><th>Dispositivo</th><th>Estado</th><th>Actualizado</th><th>Acciones</th></tr>
  </thead>
  <tbody>{rows}</tbody>
</table>
"""
            if accounts
            else '<div class="empty">Aun no hay dispositivos.</div>'
        )
        body = f"""
{self.render_notice(notice_from_query(query))}
<section class="panel">
  <div class="panel-head"><h2>Agregar dispositivo</h2></div>
  <div class="panel-body">
    <form class="device-account-form" action="/device/accounts" method="post">
      <div class="field">
        <label for="device_name">Nombre del dispositivo</label>
        <input id="device_name" name="name" placeholder="WhatsApp ventas">
      </div>
      <button class="primary" type="submit">Agregar dispositivo</button>
    </form>
  </div>
</section>
<section class="panel">
  <div class="panel-head"><h2>Dispositivos</h2><span class="pill">{len(accounts)} activos</span></div>
  <div class="table-wrap">{table}</div>
</section>
"""
        return self.render_layout("Dispositivos", "devices", body)

    def render_device(self, query: dict[str, list[str]]) -> str:
        accounts = db.list_whatsapp_accounts(self.settings.db_path)
        selected_account_id = self.selected_account_id(query)
        client = WhatsAppWebClient(self.settings, selected_account_id)
        status: dict[str, Any]
        error = ""
        try:
            status = client.get_status()
            if status.get("connection") == "stopped" and not status.get("hasQr"):
                client.start()
                time.sleep(2)
                status = client.get_status()
            elif status.get("connection") == "logged_out" and not status.get("hasQr"):
                client.reset()
                time.sleep(2)
                status = client.get_status()
        except RuntimeError as exc:
            status = {"connection": "bridge_offline", "hasQr": False, "me": None}
            error = str(exc)

        connection = str(status.get("connection", "unknown"))
        me = status.get("me") or {}
        profile = status.get("profile") or {}
        qr = str(status.get("qrDataUrl", ""))
        state_label = {
            "open": "Activo",
            "qr": "Esperando escaneo",
            "starting": "Iniciando",
            "logged_out": "Sesion cerrada",
            "closed": "Desconectado",
            "restarting": "Reiniciando",
            "bridge_offline": "Puente apagado",
            "stopped": "Detenido",
            "pairing_code": "Codigo generado",
        }.get(connection, connection)
        state_class = "open" if connection == "open" else connection
        qr_block = ""
        if qr:
            qr_block = f"""
<div class="qr-wrap">
  <img src="{h(qr)}" alt="QR para vincular WhatsApp">
</div>
"""
        elif connection == "open":
            qr_block = '<div class="empty">WhatsApp conectado. Ya puedes enviar y recibir mensajes.</div>'
        elif connection == "bridge_offline":
            qr_block = '<div class="empty">El puente WhatsApp Web no esta iniciado.</div>'
        else:
            qr_block = '<div class="empty">Pulsa iniciar QR y espera unos segundos.</div>'

        error_block = (
            f'<div class="notice danger-note">{h(error)}</div>' if error else ""
        )
        profile_name = str(profile.get("name", "") or me.get("name", "") or "Sin nombre")
        profile_phone = str(profile.get("phone", "") or "")
        profile_id = str(profile.get("id", "") or me.get("id", "") or "Pendiente")
        connected_at = str(status.get("lastConnectedAt", "") or "Pendiente")
        changed_at = str(status.get("lastStateAt", "") or "Pendiente")
        last_error = str(status.get("lastError", "") or "Sin errores recientes")
        pairing_code = str(status.get("pairingCode", "") or "")
        pairing_phone = str(status.get("pairingPhone", "") or "")
        account = db.get_whatsapp_account(self.settings.db_path, selected_account_id) or {}
        bot_enabled = bool(int(account.get("bot_enabled") or 0))
        bot_prompt = str(account.get("bot_prompt") or ai.DEFAULT_BOT_PROMPT)
        ai_configured = ai.configured(self.settings)
        bot_state = "Activo" if bot_enabled and ai_configured else "Apagado"
        if bot_enabled and not ai_configured:
            bot_state = "Falta configurar IA"
        pairing_block = ""
        if pairing_code:
            pairing_block = f"""
<div class="pairing-code-box">
  <span>Codigo para {h(pairing_phone)}</span>
  <strong>{h(pairing_code)}</strong>
</div>
"""
        active_text = "Si, listo para enviar y recibir" if connection == "open" else "No"
        body = f"""
{self.render_notice(notice_from_query(query))}
{error_block}
<section class="panel">
  <div class="panel-head">
    <h2>Dispositivo seleccionado</h2>
    <a class="button" href="/devices">Volver a dispositivos</a>
  </div>
  <div class="panel-body">
    {self.render_account_selector(accounts, selected_account_id, "/device")}
  </div>
</section>
<section class="panel">
  <div class="panel-head">
    <h2>Vincular WhatsApp</h2>
    <span id="device-status-badge" class="status {h(state_class)}">{h(state_label)}</span>
  </div>
  <div class="panel-body device-grid">
    <div class="profile-card">
      <div id="device-profile-avatar" class="profile-avatar">{h((profile_name or profile_phone or "W")[:1].upper())}</div>
      <div>
        <strong id="device-profile-name">{h(profile_name)}</strong>
        <span id="device-profile-phone">{h(profile_phone or profile_id)}</span>
      </div>
    </div>
    <div class="pairing-card">
      <div>
        <strong>Vincular por codigo</strong>
        <span>Escribe el numero y genera el codigo para enlazarlo desde WhatsApp.</span>
      </div>
      <form class="pairing-form" action="/device/pairing-code" method="post">
        <input type="hidden" name="account_id" value="{int(selected_account_id)}">
        <div class="field">
          <label for="pairing_phone">Numero con codigo de pais</label>
          <input id="pairing_phone" name="phone" inputmode="tel" placeholder="573001112233">
        </div>
        <button class="primary" type="submit">Generar codigo</button>
      </form>
      {pairing_block}
    </div>
    <div class="device-link-grid">
      <div id="device-qr-panel">
        {qr_block}
      </div>
      <div class="device-actions">
        <div>
          <strong>QR y sesion</strong>
          <span>Usa estas acciones para iniciar, renovar o cerrar la sesion de WhatsApp Web.</span>
        </div>
        <div class="device-action-row">
          <form class="actions" action="/device/start" method="post">
            <input type="hidden" name="account_id" value="{int(selected_account_id)}">
            <button class="primary" type="submit">Iniciar QR</button>
          </form>
          <form class="actions" action="/device/reset" method="post">
            <input type="hidden" name="account_id" value="{int(selected_account_id)}">
            <button type="submit">Nuevo QR</button>
          </form>
          <form class="actions" action="/device/logout" method="post">
            <input type="hidden" name="account_id" value="{int(selected_account_id)}">
            <button class="danger" type="submit">Cerrar sesion</button>
          </form>
        </div>
      </div>
    </div>
    <div class="settings-list compact">
      <strong>Estado</strong><span id="device-state-text">{h(state_label)}</span>
      <strong>Activo</strong><span id="device-active-text">{h(active_text)}</span>
      <strong>Perfil</strong><span id="device-profile-id">{h(profile_id)}</span>
      <strong>Ultima conexion</strong><span id="device-connected-at">{h(connected_at)}</span>
      <strong>Ultimo cambio</strong><span id="device-changed-at">{h(changed_at)}</span>
      <strong>Ultimo error</strong><span id="device-last-error">{h(last_error)}</span>
      <strong>Puente</strong><span><code>{h(self.settings.whatsapp_bridge_url)}</code></span>
    </div>
  </div>
</section>
<section class="panel">
  <div class="panel-head">
    <h2>Bot IA</h2>
    <span class="status {'open' if bot_enabled and ai_configured else 'stopped'}">{h(bot_state)}</span>
  </div>
  <div class="panel-body">
    <form class="form-grid campaign" action="/device/bot" method="post">
      <input type="hidden" name="account_id" value="{int(selected_account_id)}">
      <label class="check">
        <input name="bot_enabled" type="checkbox" {'checked' if bot_enabled else ''}>
        <span>Activar respuestas automaticas para este dispositivo</span>
      </label>
      <div class="field wide">
        <label for="bot_prompt">Instrucciones del bot</label>
        <textarea id="bot_prompt" name="bot_prompt" rows="5">{h(bot_prompt)}</textarea>
      </div>
      <div class="settings-list compact">
        <strong>Modelo</strong><span>{h(self.settings.ai_model)}</span>
        <strong>Proveedor</strong><span>{h(self.settings.ai_provider)}</span>
        <strong>Imagenes</strong><span>{h(self.settings.ai_image_provider)} / {h(self.settings.ai_image_model)}</span>
        <strong>Audio a acta</strong><span>{h(self.settings.ai_transcription_provider)} / {h(self.settings.ai_transcription_model)}</span>
        <strong>Conexion</strong><span>{'Lista' if ai_configured else 'Pendiente en .env'}</span>
      </div>
      <div class="actions">
        <button class="primary" type="submit">Guardar bot</button>
      </div>
    </form>
  </div>
</section>
<section class="panel">
  <div class="panel-head"><h2>Enviar prueba</h2></div>
  <div class="panel-body">
    <form class="form-grid campaign" action="/device/send" method="post">
      <input type="hidden" name="account_id" value="{int(selected_account_id)}">
      <div class="field">
        <label for="phone">Telefono</label>
        <input id="phone" name="phone" inputmode="tel" placeholder="573001112233" required>
      </div>
      <div class="field wide">
        <label for="text">Mensaje</label>
        <textarea id="text" name="text" required></textarea>
      </div>
      <div class="actions">
        <button class="primary" type="submit">Enviar</button>
      </div>
    </form>
  </div>
</section>
"""
        return self.render_layout("Dispositivo", "device", body, selected_account_id)

    def render_campaigns(self, query: dict[str, list[str]]) -> str:
        accounts = db.list_whatsapp_accounts(self.settings.db_path)
        selected_account_id = self.selected_account_id(query)
        campaigns = db.list_campaigns(self.settings.db_path, account_id=selected_account_id)
        body = f"""
{self.render_notice(notice_from_query(query))}
{self.render_account_selector(accounts, selected_account_id, "/campaigns")}
<section class="panel">
  <div class="panel-head"><h2>Nueva campana</h2></div>
  <div class="panel-body">
    <form class="form-grid campaign" action="/campaigns" method="post">
      <input type="hidden" name="account_id" value="{int(selected_account_id)}">
      <div class="field">
        <label for="campaign_name">Nombre</label>
        <input id="campaign_name" name="name" required>
      </div>
      <div class="field">
        <label for="campaign_type">Tipo</label>
        <select id="campaign_type" name="campaign_type">
          <option value="template">Plantilla aprobada</option>
          <option value="text">Texto de servicio</option>
        </select>
      </div>
      <div class="field" data-template-field>
        <label for="template_name">Plantilla</label>
        <input id="template_name" name="template_name" placeholder="nombre_plantilla">
      </div>
      <div class="field" data-template-field>
        <label for="template_language">Idioma</label>
        <input id="template_language" name="template_language" value="es">
      </div>
      <div class="field wide">
        <label for="message">Mensaje</label>
        <textarea id="message" name="message" placeholder="Texto interno o mensaje de servicio"></textarea>
      </div>
      <div class="actions">
        <button class="primary" type="submit">+ Crear</button>
      </div>
    </form>
  </div>
</section>
<section class="panel">
  <div class="panel-head"><h2>Campanas</h2><span class="pill">{len(campaigns)} total</span></div>
  <div class="table-wrap">{self.render_campaign_rows(campaigns)}</div>
</section>
"""
        return self.render_layout("Campanas", "campaigns", body, selected_account_id)

    def render_campaign_rows(
        self, campaigns: list[dict[str, Any]], compact: bool = False
    ) -> str:
        if not campaigns:
            return '<div class="empty">Sin campanas.</div>'
        rows = ""
        for campaign in campaigns:
            detail = (
                f"Plantilla: {campaign['template_name']}"
                if campaign["campaign_type"] == "template"
                else short(campaign["message"], 70)
            )
            send_form = ""
            if not compact:
                send_form = f"""
<form action="/campaigns/{campaign["id"]}/send" method="post">
  <button class="primary" type="submit">Enviar</button>
</form>
"""
            rows += f"""
<tr>
  <td><strong>{h(campaign["name"])}</strong><br><span class="muted">{h(detail)}</span></td>
  <td>{h(campaign["campaign_type"])}</td>
  <td><span class="status {h(campaign["status"])}">{h(campaign["status"])}</span></td>
  <td>{h(campaign["last_sent_at"] or campaign["created_at"])}</td>
  <td>{send_form}</td>
</tr>
"""
        return f"""
<table>
  <thead>
    <tr><th>Campana</th><th>Tipo</th><th>Estado</th><th>Fecha</th><th></th></tr>
  </thead>
  <tbody>{rows}</tbody>
</table>
"""

    def render_messages(self, query: dict[str, list[str]]) -> str:
        self.start_profile_picture_sync()
        selected_account_id = self.selected_account_id(query)
        body = self.render_messages_partial(query)
        return self.render_layout("Mensajes", "messages", body, selected_account_id)

    def start_profile_picture_sync(self) -> None:
        global PROFILE_SYNC_LAST_AT, PROFILE_SYNC_RUNNING
        now = time.time()
        with PROFILE_SYNC_LOCK:
            if PROFILE_SYNC_RUNNING or now - PROFILE_SYNC_LAST_AT < 120:
                return
            PROFILE_SYNC_RUNNING = True
            PROFILE_SYNC_LAST_AT = now
        thread = threading.Thread(target=self.sync_missing_profile_pictures, daemon=True)
        thread.start()

    def sync_missing_profile_pictures(self) -> None:
        global PROFILE_SYNC_RUNNING
        try:
            contacts = db.list_contacts_missing_profile_pics(self.settings.db_path, 20)
            if not contacts:
                return
            client = WhatsAppWebClient(self.settings)
            for contact in contacts:
                phone = normalize_phone(str(contact.get("phone", "")))
                if not phone:
                    continue
                try:
                    result = client.profile_picture(
                        phone, str(contact.get("reply_jid") or "")
                    )
                except RuntimeError:
                    continue
                photo_url = str(result.get("url", "") or "")
                if photo_url:
                    db.update_contact_profile_pic(
                        self.settings.db_path, int(contact["id"]), photo_url
                    )
                    notify_message_change()
        finally:
            with PROFILE_SYNC_LOCK:
                PROFILE_SYNC_RUNNING = False

    def render_messages_partial(self, query: dict[str, list[str]]) -> str:
        accounts = db.list_whatsapp_accounts(self.settings.db_path)
        selected_account_id = self.selected_account_id(query)
        conversations = db.list_conversations(
            self.settings.db_path, 100, selected_account_id
        )
        selected_phone = normalize_phone(query.get("phone", [""])[0])
        if not selected_phone and conversations:
            selected_phone = str(conversations[0]["phone"])
        chat_messages = (
            db.list_conversation_messages(
                self.settings.db_path, selected_phone, 250, selected_account_id
            )
            if selected_phone
            else []
        )
        if selected_phone:
            db.mark_conversation_read(
                self.settings.db_path, selected_phone, selected_account_id
            )
            conversations = db.list_conversations(
                self.settings.db_path, 100, selected_account_id
            )
        selected = next(
            (
                conversation
                for conversation in conversations
                if str(conversation["phone"]) == selected_phone
            ),
            None,
        )
        return f"""
{self.render_notice(notice_from_query(query))}
<section class="chat-shell">
  <aside class="conversation-list">
    <div class="conversation-head">
      <h2>Conecta</h2>
      <div class="conversation-head-actions">
        <button class="icon-button" type="button" data-open-new-chat>Nuevo</button>
      </div>
    </div>
    {self.render_account_selector(accounts, selected_account_id)}
    <div class="conversation-tools">
      <label class="chat-search">
        <span>Buscar</span>
        <input type="search" placeholder="Buscar un chat o iniciar uno nuevo" data-chat-search>
      </label>
      <div class="chat-filters" aria-label="Filtros">
        <button type="button" class="active">Todos</button>
        <button type="button">No leidos</button>
        <button type="button">Favoritos</button>
      </div>
    </div>
    {self.render_new_chat_form(selected_account_id)}
    {self.render_conversation_list(conversations, selected_phone, selected_account_id)}
  </aside>
  <div class="chat-panel">
    {self.render_chat_panel(selected, selected_phone, chat_messages, selected_account_id)}
  </div>
</section>
"""

    def render_property(self, query: dict[str, list[str]]) -> str:
        account_id = self.selected_account_id(query)
        body = self.render_property_partial(query)
        return self.render_layout(
            "Propiedad Horizontal", "property", body, account_id
        )

    def render_property_partial(self, query: dict[str, list[str]]) -> str:
        account_id = self.selected_account_id(query)
        accounts = db.list_whatsapp_accounts(self.settings.db_path)
        role = str(query.get("role", ["PORTERIA"])[0] or "PORTERIA").upper()
        if role not in {"PORTERIA", "ADMINISTRADOR", "SUPER_ADMIN"}:
            role = "PORTERIA"
        open_sessions = db.list_chat_sessions(
            self.settings.db_path, account_id, "", include_closed=False
        )
        for stale_session in open_sessions:
            if self.session_is_stale(stale_session):
                self.finalize_property_session(
                    stale_session,
                    closed_by="inactividad",
                    closing_text=(
                        "La conversacion fue cerrada por inactividad.\n\n"
                        "Si necesitas ayuda de nuevo, escribe un nuevo mensaje y con gusto te atendemos."
                    ),
                )
        operators = db.list_internal_users(
            self.settings.db_path,
            None if role == "SUPER_ADMIN" else account_id,
            "" if role == "SUPER_ADMIN" else role,
        )
        operator_id = str(query.get("operator_id", [""])[0])
        if not operator_id and operators:
            operator_id = str(operators[0]["id"])
        area = "" if role == "SUPER_ADMIN" else property_area_for_role(role)
        sessions = db.list_chat_sessions(
            self.settings.db_path,
            account_id,
            area,
            include_closed=(role == "SUPER_ADMIN"),
        )
        session_id = str(query.get("session_id", [""])[0])
        selected = next(
            (item for item in sessions if str(item["id"]) == session_id),
            None,
        )
        if not selected and sessions:
            selected = sessions[0]
            session_id = str(selected["id"])
        elif not selected:
            session_id = ""
        messages = (
            db.list_chat_session_messages(
                self.settings.db_path, int(selected["id"]), 250
            )
            if selected
            else []
        )
        notifications = (
            []
            if role == "SUPER_ADMIN"
            else db.list_operator_notifications(
                self.settings.db_path, account_id, role, 12
            )
        )
        body = f"""
{self.render_notice(notice_from_query(query))}
<section class="chat-shell">
  <aside class="conversation-list">
    <div class="conversation-head">
      <h2>PH Chat</h2>
    </div>
    {self.render_account_selector(accounts, account_id, '/property')}
    <form class="new-chat-form" method="get" action="/property">
      <input type="hidden" name="account_id" value="{int(account_id)}">
      <input type="hidden" name="session_id" value="{h(session_id)}">
      <label>
        <span>Rol interno</span>
        <select name="role" onchange="this.form.submit()">
          <option value="PORTERIA" {"selected" if role == "PORTERIA" else ""}>Porteria</option>
          <option value="ADMINISTRADOR" {"selected" if role == "ADMINISTRADOR" else ""}>Administracion</option>
          <option value="SUPER_ADMIN" {"selected" if role == "SUPER_ADMIN" else ""}>Super Admin</option>
        </select>
      </label>
      <label>
        <span>Operador</span>
        <select name="operator_id" onchange="this.form.submit()">
          {"".join(f'<option value="{int(user["id"])}" {"selected" if str(user["id"]) == operator_id else ""}>{h(str(user["name"]))}</option>' for user in operators) if operators else '<option value="">Sin operadores</option>'}
        </select>
      </label>
    </form>
    {self.render_property_session_list(sessions, selected, account_id, role, operator_id)}
  </aside>
  <div class="chat-panel">
    {self.render_property_chat_panel(selected, messages, account_id, role, operator_id, notifications)}
  </div>
</section>
"""
        return body

    def render_property_session_list(
        self,
        sessions: list[dict[str, Any]],
        selected: dict[str, Any] | None,
        account_id: int,
        role: str,
        operator_id: str,
    ) -> str:
        if not sessions:
            return '<div class="empty">No hay chats para este rol.</div>'
        items = ""
        for session in sessions:
            active = "active" if selected and int(session["id"]) == int(selected["id"]) else ""
            resident_name = str(
                session.get("resident_name")
                or session.get("contact_name")
                or session.get("pending_name")
                or session.get("phone")
            )
            resident_tower = str(session.get("resident_tower") or session.get("pending_tower") or "")
            resident_apartment = str(session.get("resident_apartment") or session.get("pending_apartment") or "")
            preview = property_plain_text(str(session.get("last_body") or ""))
            status_class = (
                "ok"
                if str(session.get("state")) == "ACTIVO"
                else "warn" if str(session.get("state")) == "ESPERANDO_ASIGNACION" else ""
            )
            items += f"""
<div class="conversation-item-wrap {active}">
  <a class="conversation-item" href="/property?account_id={int(account_id)}&role={h(role)}&operator_id={h(operator_id)}&session_id={int(session["id"])}">
    <span class="chat-avatar">{h(resident_name[:1].upper())}</span>
    <span class="conversation-main">
      <span class="conversation-row">
        <strong>{h(resident_name)}</strong>
        <time>{h(short(str(session.get("last_message_at") or session.get("created_at") or ""), 16))}</time>
      </span>
      <span class="conversation-row">
        <span class="conversation-preview">{h(short(f"Torre {resident_tower} · Apto {resident_apartment} · {preview}", 58))}</span>
      </span>
      <span class="conversation-row">
        <span class="status {status_class}">{h(property_state_label(str(session.get("state") or "")))}</span>
      </span>
    </span>
  </a>
</div>
"""
        return f'<div class="conversation-scroll">{items}</div>'

    def render_property_chat_panel(
        self,
        session: dict[str, Any] | None,
        messages: list[dict[str, Any]],
        account_id: int,
        role: str,
        operator_id: str,
        notifications: list[dict[str, Any]],
    ) -> str:
        if not session:
            return '<div class="chat-empty">Selecciona un chat para verlo aqui.</div>'
        resident_name = str(
            session.get("resident_name")
            or session.get("contact_name")
            or session.get("pending_name")
            or "Residente"
        )
        tower = str(session.get("resident_tower") or session.get("pending_tower") or "Pendiente")
        apartment = str(session.get("resident_apartment") or session.get("pending_apartment") or "Pendiente")
        conjunto = db.get_whatsapp_account(self.settings.db_path, account_id) or {}
        assigned_name = str(session.get("assigned_user_name") or "Sin asignar")
        can_claim = (
            role in {"PORTERIA", "ADMINISTRADOR"}
            and not session.get("assigned_user_id")
            and str(session.get("state")) == "ESPERANDO_ASIGNACION"
            and property_role_for_area(str(session.get("area") or "")) == role
        )
        can_reply = (
            role in {"PORTERIA", "ADMINISTRADOR"}
            and str(session.get("state")) == "ACTIVO"
            and str(session.get("assigned_user_id") or "") == operator_id
        )
        claim_block = (
            f"""
<form action="/property/claim" method="post">
  <input type="hidden" name="account_id" value="{int(account_id)}">
  <input type="hidden" name="role" value="{h(role)}">
  <input type="hidden" name="operator_id" value="{h(operator_id)}">
  <input type="hidden" name="session_id" value="{int(session["id"])}">
  <button class="primary" type="submit">Atender chat</button>
</form>
"""
            if can_claim
            else f'<div class="muted">Asignado a: {h(assigned_name)}</div>'
        )
        close_block = (
            f"""
<form action="/property/close" method="post">
  <input type="hidden" name="account_id" value="{int(account_id)}">
  <input type="hidden" name="role" value="{h(role)}">
  <input type="hidden" name="operator_id" value="{h(operator_id)}">
  <input type="hidden" name="session_id" value="{int(session["id"])}">
  <button type="submit">Finalizar chat</button>
</form>
"""
            if can_reply
            else ""
        )
        notification_html = (
            "".join(
                f'<li>{h(str(item.get("created_at") or ""))} · {h(str(item.get("body") or ""))}</li>'
                for item in notifications
            )
            if notifications
            else "<li>Sin notificaciones recientes.</li>"
        )
        return f"""
<div class="chat-header">
  <span class="chat-avatar">{h(resident_name[:1].upper())}</span>
  <div>
    <strong>{h(resident_name)}</strong>
    <span>{h(str(conjunto.get("name") or "Conjunto"))} · Torre {h(tower)} · Apto {h(apartment)}</span>
  </div>
  <div class="chat-header-actions">
    <span class="status">{h(property_area_label(str(session.get("area") or "")))}</span>
    <span class="status">{h(property_state_label(str(session.get("state") or "")))}</span>
  </div>
</div>
<div class="chat-thread">
  {self.render_chat_bubbles(messages)}
  <div class="chat-bottom-anchor" aria-hidden="true"></div>
</div>
<section class="cards two-up">
  <article class="card">
    <h3>Detalle</h3>
    <p><strong>Conjunto:</strong> {h(str(conjunto.get("name") or ""))}</p>
    <p><strong>Area:</strong> {h(property_area_label(str(session.get("area") or "")))}</p>
    <p><strong>Estado:</strong> {h(property_state_label(str(session.get("state") or "")))}</p>
    <p><strong>Operador:</strong> {h(assigned_name)}</p>
    <p><strong>Telefono:</strong> Oculto para el operador</p>
    {claim_block}
    {close_block}
  </article>
  <article class="card">
    <h3>Push del rol</h3>
    <ul>{notification_html}</ul>
  </article>
</section>
<form class="chat-compose property-compose" action="/property/send" method="post" enctype="multipart/form-data">
  <input type="hidden" name="account_id" value="{int(account_id)}">
  <input type="hidden" name="role" value="{h(role)}">
  <input type="hidden" name="operator_id" value="{h(operator_id)}">
  <input type="hidden" name="session_id" value="{int(session["id"])}">
  <div class="attachment-preview" data-attachment-preview hidden></div>
  <div class="attach-menu-wrap">
    <button class="compose-icon attach-trigger" type="button" data-toggle-attach-menu title="Adjuntar">+</button>
    <div class="attach-menu" data-attach-menu hidden>
      <button type="button" data-attach-kind="media">
        <span class="attach-menu-icon">IMG</span>
        <span>Fotos y videos</span>
      </button>
      <button type="button" data-attach-kind="document">
        <span class="attach-menu-icon">DOC</span>
        <span>Documento</span>
      </button>
    </div>
  </div>
  <textarea name="text" placeholder="Responder al residente" {"disabled" if not can_reply else ""}></textarea>
  <input id="property-attachment" class="chat-file-input" type="file" name="attachment" accept="image/*,video/*,audio/*,.heic,.heif,.pdf,.doc,.docx,.xls,.xlsx,.ppt,.pptx,.txt,.csv,.zip" {"disabled" if not can_reply else ""}>
  <button class="compose-send" type="submit" title="Enviar" {"disabled" if not can_reply else ""}>&gt;</button>
</form>
"""

    def selected_account_id(self, query_or_form: dict[str, list[str]]) -> int:
        default_id = db.default_whatsapp_account_id(self.settings.db_path)
        raw = query_or_form.get("account_id", [str(default_id)])[0]
        try:
            account_id = int(raw)
        except (TypeError, ValueError):
            account_id = default_id
        return (
            account_id
            if db.get_whatsapp_account(self.settings.db_path, account_id)
            else default_id
        )

    def render_account_selector(
        self, accounts: list[dict[str, Any]], selected_account_id: int, action: str = "/messages"
    ) -> str:
        options = "".join(
            f'<option value="{int(account["id"])}" {"selected" if int(account["id"]) == selected_account_id else ""}>'
            f'{h(str(account["name"]))}</option>'
            for account in accounts
        )
        return f"""
<form class="account-selector" method="get" action="{h(action)}">
  <label>
    <span>Cliente</span>
    <select name="account_id" onchange="this.form.submit()">{options}</select>
  </label>
</form>
"""

    def render_new_chat_form(self, account_id: int) -> str:
        return f"""
<form class="new-chat-form" action="/messages/new" method="post" hidden>
  <input type="hidden" name="account_id" value="{int(account_id)}">
  <label>
    <span>Telefono</span>
    <input name="phone" placeholder="573001112233" required>
  </label>
  <label>
    <span>Nombre</span>
    <input name="name" placeholder="Nombre opcional">
  </label>
  <label>
    <span>Mensaje</span>
    <textarea name="text" placeholder="Mensaje opcional"></textarea>
  </label>
  <div class="new-chat-actions">
    <button class="primary" type="submit">Crear</button>
    <button type="button" data-close-new-chat>Cancelar</button>
  </div>
</form>
"""

    def render_conversation_list(
        self, conversations: list[dict[str, Any]], selected_phone: str, account_id: int
    ) -> str:
        if not conversations:
            return '<div class="empty">Aun no hay conversaciones.</div>'
        items = ""
        for conversation in conversations:
            phone = str(conversation["phone"])
            name = str(conversation.get("contact_name") or phone)
            photo_url = str(conversation.get("contact_profile_pic_url") or "")
            preview = message_display_text({"body": conversation.get("last_body", "")})
            direction = "Tu: " if conversation.get("last_direction") == "outbound" else ""
            active = "active" if phone == selected_phone else ""
            inbound_count = int(conversation.get("inbound_count") or 0)
            count = f'<span class="chat-count">{inbound_count}</span>' if inbound_count else ""
            items += f"""
<div class="conversation-item-wrap {active}">
<a class="conversation-item" href="/messages?account_id={int(account_id)}&phone={h(phone)}">
  {self.render_chat_avatar(name, phone, photo_url)}
  <span class="conversation-main">
    <span class="conversation-row">
      <strong>{h(name)}</strong>
      <time>{h(short(str(conversation.get("last_at", "")), 16))}</time>
    </span>
    <span class="conversation-row">
      <span class="conversation-preview">{h(short(direction + preview, 58))}</span>
      {count}
    </span>
  </span>
</a>
<form class="conversation-delete-form" action="/messages/delete" method="post">
  <input type="hidden" name="account_id" value="{int(account_id)}">
  <input type="hidden" name="phone" value="{h(phone)}">
  <button class="icon-button danger conversation-delete-button" type="submit" title="Eliminar chat" aria-label="Eliminar chat">Eliminar</button>
</form>
</div>
"""
        return f'<div class="conversation-scroll">{items}</div>'

    def render_chat_panel(
        self,
        selected: dict[str, Any] | None,
        selected_phone: str,
        messages: list[dict[str, Any]],
        account_id: int,
    ) -> str:
        if not selected_phone:
            return '<div class="chat-empty">Selecciona una conversacion para verla aqui.</div>'
        display_name = str((selected or {}).get("contact_name") or selected_phone)
        photo_url = str((selected or {}).get("contact_profile_pic_url") or "")
        reply_jid = str((selected or {}).get("reply_jid") or "")
        bubbles = self.render_chat_bubbles(messages)
        return f"""
<div class="chat-header">
  {self.render_chat_avatar(display_name, selected_phone, photo_url)}
  <div>
    <strong>{h(display_name)}</strong>
    <span>{h(selected_phone)}</span>
  </div>
  <div class="chat-header-actions">
    <button type="button" title="Buscar">Buscar</button>
    <button type="button" title="Mas opciones">Mas</button>
  </div>
</div>
<div class="chat-thread">
  {bubbles}
  <div class="chat-bottom-anchor" aria-hidden="true"></div>
</div>
<form class="chat-compose" action="/messages/send" method="post" enctype="multipart/form-data">
  <input type="hidden" name="account_id" value="{int(account_id)}">
  <input type="hidden" name="phone" value="{h(selected_phone)}">
  <input type="hidden" name="reply_jid" value="{h(reply_jid)}">
  <div class="attachment-preview" data-attachment-preview hidden></div>
  <div class="attach-menu-wrap">
    <button class="compose-icon attach-trigger" type="button" data-toggle-attach-menu title="Adjuntar">+</button>
    <div class="attach-menu" data-attach-menu hidden>
      <button type="button" data-attach-kind="media">
        <span class="attach-menu-icon">IMG</span>
        <span>Fotos y videos</span>
      </button>
      <button type="button" data-attach-kind="document">
        <span class="attach-menu-icon">DOC</span>
        <span>Documento</span>
      </button>
    </div>
  </div>
  <button class="compose-icon emoji-button" type="button" title="Emoji">:)</button>
  <textarea name="text" placeholder="Escribe un mensaje"></textarea>
  <input id="chat-attachment" class="chat-file-input" type="file" name="attachment" accept="image/*,video/*,audio/*,.heic,.heif,.pdf,.doc,.docx,.xls,.xlsx,.ppt,.pptx,.txt,.csv,.zip">
  <button class="compose-icon voice-button" type="button" data-voice-record title="Grabar audio" aria-label="Grabar audio">
    <span class="voice-icon" aria-hidden="true"></span>
  </button>
  <button class="compose-send" type="submit" title="Enviar">&gt;</button>
</form>
"""

    def render_chat_bubbles(self, messages: list[dict[str, Any]]) -> str:
        if not messages:
            return '<div class="chat-empty">Sin mensajes en esta conversacion.</div>'
        bubbles = ""
        for message in messages:
            direction = str(message.get("direction", "inbound"))
            side = "out" if direction == "outbound" else "in"
            status = str(message.get("status", ""))
            status_text = (
                f'<span class="bubble-status">{h(message_status_label(status))}</span>'
                if side == "out"
                else ""
            )
            bubbles += f"""
<div class="bubble-row {side}">
  <div class="bubble">
    <div class="bubble-body">{render_message_content(message, 600)}</div>
    <div class="bubble-meta">
      <time>{h(str(message.get("created_at", "")))}</time>
      {status_text}
    </div>
  </div>
</div>
"""
        return bubbles

    def render_inbox_rows(self, messages: list[dict[str, Any]]) -> str:
        if not messages:
            return '<div class="empty">Aun no hay mensajes entrantes de clientes.</div>'
        rows = "".join(
            f"""
<tr>
  <td><strong>{h(message["contact_name"] or message["phone"])}</strong><br><span class="muted">{h(message["phone"])}</span></td>
  <td class="message-body">{render_message_content(message, 220)}</td>
  <td><span class="status received">Recibido</span></td>
  <td>{h(message["created_at"])}</td>
</tr>
"""
            for message in messages
        )
        return f"""
<table>
  <thead>
    <tr><th>Cliente</th><th>Mensaje</th><th>Estado</th><th>Fecha</th></tr>
  </thead>
  <tbody>{rows}</tbody>
</table>
"""

    def render_bridge_message_rows(self, messages: list[dict[str, Any]]) -> str:
        if not messages:
            return '<div class="empty">Sin mensajes del puente o puente apagado.</div>'
        rows = "".join(
            f"""
<tr>
  <td><span class="status">{h(message.get("direction", ""))}</span></td>
  <td>{h(message.get("remoteJid", ""))}<br><span class="muted">{h(message.get("pushName", ""))}</span></td>
  <td class="message-body">{render_bridge_content(message)}</td>
  <td>{h(message.get("at", ""))}</td>
</tr>
"""
            for message in messages
        )
        return f"""
<table>
  <thead>
    <tr><th>Flujo</th><th>Chat</th><th>Contenido</th><th>Fecha</th></tr>
  </thead>
  <tbody>{rows}</tbody>
</table>
"""

    def render_message_rows(self, messages: list[dict[str, Any]]) -> str:
        if not messages:
            return '<div class="empty">Sin mensajes registrados.</div>'
        rows = "".join(
            f"""
<tr>
  <td><span class="status {h(message["status"])}">{h(message["status"])}</span></td>
  <td>{h(message["direction"])}</td>
  <td>{h(message["phone"])}<br><span class="muted">{h(message["contact_name"])}</span></td>
  <td class="message-body">{render_message_content(message, 180)}</td>
  <td>{h(message["created_at"])}</td>
</tr>
"""
            for message in messages
        )
        return f"""
<table>
  <thead>
    <tr><th>Estado</th><th>Flujo</th><th>Telefono</th><th>Contenido</th><th>Fecha</th></tr>
  </thead>
  <tbody>{rows}</tbody>
</table>
"""

    def render_settings(self, query: dict[str, list[str]]) -> str:
        configured = "Si" if self.settings.whatsapp_configured else "No"
        dry_run = "Si" if self.settings.whatsapp_dry_run else "No"
        template_required = (
            "Si" if self.settings.require_approved_template_for_campaigns else "No"
        )
        body = f"""
{self.render_notice(notice_from_query(query))}
<section class="panel">
  <div class="panel-head"><h2>Configuracion</h2></div>
  <div class="panel-body settings-list">
    <strong>Base de datos</strong><span><code>{h(self.settings.db_path)}</code></span>
    <strong>Dry-run</strong><span>{dry_run}</span>
    <strong>WhatsApp configurado</strong><span>{configured}</span>
    <strong>Graph version</strong><span>{h(self.settings.whatsapp_graph_version)}</span>
    <strong>Phone number ID</strong><span>{'Definido' if self.settings.whatsapp_phone_number_id else 'Pendiente'}</span>
    <strong>Access token</strong><span>{'Definido' if self.settings.whatsapp_access_token else 'Pendiente'}</span>
    <strong>Limite por envio</strong><span>{self.settings.campaign_batch_limit}</span>
    <strong>Plantilla obligatoria</strong><span>{template_required}</span>
    <strong>IA proveedor</strong><span>{h(self.settings.ai_provider)}</span>
    <strong>IA modelo</strong><span>{h(self.settings.ai_model)}</span>
    <strong>IA conexion</strong><span>{'Lista' if ai.configured(self.settings) else 'Pendiente'}</span>
    <strong>Webhook URL</strong><span><code>/webhook</code></span>
  </div>
</section>
"""
        return self.render_layout("Ajustes", "settings", body)

    def create_contact(self, form: dict[str, list[str]]) -> str:
        account_id = self.selected_account_id(form)
        name = form.get("name", [""])[0].strip()
        phone = normalize_phone(form.get("phone", [""])[0])
        tag = form.get("tag", [""])[0].strip()
        opt_in = "opt_in" in form
        if not name or len(phone) < 8:
            return f"/contacts?account_id={account_id}&notice=" + quote("Nombre y telefono valido son requeridos.")
        db.save_contact(self.settings.db_path, name, phone, tag, opt_in, account_id)
        return f"/contacts?account_id={account_id}&notice=" + quote("Contacto guardado.")

    def create_campaign(self, form: dict[str, list[str]]) -> str:
        account_id = self.selected_account_id(form)
        name = form.get("name", [""])[0].strip()
        campaign_type = form.get("campaign_type", ["template"])[0].strip()
        message = form.get("message", [""])[0].strip()
        template_name = form.get("template_name", [""])[0].strip()
        template_language = form.get("template_language", ["es"])[0].strip() or "es"

        if campaign_type not in {"template", "text"}:
            campaign_type = "template"
        if not name:
            return f"/campaigns?account_id={account_id}&notice=" + quote("El nombre es requerido.")
        if campaign_type == "template" and not template_name:
            return f"/campaigns?account_id={account_id}&notice=" + quote("La plantilla es requerida.")
        if campaign_type == "text" and not message:
            return f"/campaigns?account_id={account_id}&notice=" + quote("El mensaje es requerido.")

        db.create_campaign(
            self.settings.db_path,
            account_id,
            name,
            campaign_type,
            message,
            template_name,
            template_language,
        )
        return f"/campaigns?account_id={account_id}&notice=" + quote("Campana creada.")

    def device_url(self, account_id: int, notice: str = "") -> str:
        url = f"/device?account_id={int(account_id)}"
        return url + ("&notice=" + quote(notice) if notice else "")

    def device_account_create(self, form: dict[str, list[str]]) -> str:
        name = form.get("name", [""])[0].strip() or "Nuevo WhatsApp"
        db.create_whatsapp_account(self.settings.db_path, name)
        return "/devices?notice=" + quote("Dispositivo agregado. Usa Entrar al panel para vincularlo.")

    def device_account_delete(self, form: dict[str, list[str]]) -> str:
        account_id = self.selected_account_id(form)
        if len(db.list_whatsapp_accounts(self.settings.db_path)) <= 1:
            return "/devices?notice=" + quote("No se puede eliminar el unico dispositivo activo.")
        try:
            WhatsAppWebClient(self.settings, account_id).logout()
        except RuntimeError:
            pass
        if db.archive_whatsapp_account(self.settings.db_path, account_id):
            return "/devices?notice=" + quote("Dispositivo eliminado.")
        return "/devices?notice=" + quote("No se puede eliminar el unico dispositivo activo.")

    def device_start(self, form: dict[str, list[str]]) -> str:
        account_id = self.selected_account_id(form)
        try:
            client = WhatsAppWebClient(self.settings, account_id)
            status = client.get_status()
            if status.get("connection") == "open":
                return self.device_url(account_id, "WhatsApp ya esta activo.")
            client.start()
            return self.device_url(account_id, "QR iniciado. La pantalla se actualiza sola.")
        except RuntimeError as exc:
            return self.device_url(account_id, f"No se pudo iniciar el puente: {exc}")

    def device_reset(self, form: dict[str, list[str]]) -> str:
        account_id = self.selected_account_id(form)
        try:
            WhatsAppWebClient(self.settings, account_id).reset()
            return self.device_url(account_id, "Sesion reiniciada. Se generara un QR nuevo.")
        except RuntimeError as exc:
            return self.device_url(account_id, f"No se pudo reiniciar la sesion: {exc}")

    def device_pairing_code(self, form: dict[str, list[str]]) -> str:
        account_id = self.selected_account_id(form)
        phone = normalize_phone(form.get("phone", [""])[0])
        if len(phone) < 8:
            return self.device_url(account_id, "Escribe el numero con codigo de pais.")
        try:
            result = WhatsAppWebClient(self.settings, account_id).pairing_code(phone)
            code = str(result.get("code", ""))
            return self.device_url(
                account_id,
                f"Codigo generado: {code}. En WhatsApp toca Vincular con numero de telefono.",
            )
        except RuntimeError as exc:
            return self.device_url(account_id, f"No se pudo generar codigo: {exc}")

    def device_logout(self, form: dict[str, list[str]]) -> str:
        account_id = self.selected_account_id(form)
        try:
            WhatsAppWebClient(self.settings, account_id).logout()
            return self.device_url(account_id, "Sesion cerrada.")
        except RuntimeError as exc:
            return self.device_url(account_id, f"No se pudo cerrar sesion: {exc}")

    def device_bot(self, form: dict[str, list[str]]) -> str:
        account_id = self.selected_account_id(form)
        enabled = form.get("bot_enabled", [""])[0] == "on"
        prompt = str(form.get("bot_prompt", [""])[0]).strip() or ai.DEFAULT_BOT_PROMPT
        db.update_whatsapp_account_bot(self.settings.db_path, account_id, enabled, prompt)
        if enabled and not ai.configured(self.settings):
            return self.device_url(
                account_id,
                "Bot guardado, pero falta configurar la IA.",
            )
        return self.device_url(account_id, "Bot IA actualizado.")

    def device_send(self, form: dict[str, list[str]]) -> str:
        account_id = self.selected_account_id(form)
        phone = normalize_phone(form.get("phone", [""])[0])
        text = form.get("text", [""])[0].strip()
        if len(phone) < 8 or not text:
            return self.device_url(account_id, "Telefono y mensaje son requeridos.")
        result = WhatsAppWebClient(self.settings, account_id).send_text(phone, text)
        db.create_message(
            self.settings.db_path,
            direction="outbound",
            phone=phone,
            body=text,
            status=result.status if result.ok else "failed",
            account_id=account_id,
            provider_id=result.provider_id,
            error=result.error,
        )
        notify_message_change()
        if result.ok:
            return f"/messages?account_id={account_id}&phone={quote(phone)}&notice=" + quote("Mensaje enviado por WhatsApp Web.")
        return self.device_url(account_id, f"No se pudo enviar: {result.error}")

    def conversation_send(self, form: dict[str, list[str]]) -> str:
        account_id = self.selected_account_id(form)
        phone = normalize_phone(form.get("phone", [""])[0])
        reply_jid = clean_reply_jid(form.get("reply_jid", [""])[0])
        best_reply_jid = clean_reply_jid(
            db.best_reply_jid_for_phone(self.settings.db_path, phone, account_id)
        )
        if best_reply_jid and (
            not reply_jid
            or reply_jid.endswith("@s.whatsapp.net")
            or best_reply_jid.endswith("@lid")
        ):
            reply_jid = best_reply_jid
        text = form.get("text", [""])[0].strip()
        target = f"/messages?account_id={account_id}&phone={quote(phone)}"
        if len(phone) < 8 or not text:
            return target + "&notice=" + quote("Telefono y mensaje son requeridos.")

        contact_id = db.upsert_contact_from_message(
            self.settings.db_path, phone, account_id=account_id
        )
        session = db.get_open_chat_session(self.settings.db_path, account_id, phone)
        result = WhatsAppWebClient(self.settings, account_id).send_text(phone, text, reply_jid)
        db.create_message(
            self.settings.db_path,
            direction="outbound",
            phone=phone,
            body=text,
            status=result.status if result.ok else "failed",
            account_id=account_id,
            contact_id=contact_id,
            provider_id=result.provider_id,
            error=result.error,
            reply_jid=reply_jid,
            session_id=int(session["id"]) if session else None,
        )
        notify_message_change()
        if result.ok:
            return target + "&notice=" + quote("Mensaje enviado.")
        return target + "&notice=" + quote(f"No se pudo enviar: {result.error}")

    def conversation_send_upload(
        self, form: dict[str, list[str]], files: dict[str, dict[str, Any]]
    ) -> str:
        account_id = self.selected_account_id(form)
        phone = normalize_phone(form.get("phone", [""])[0])
        reply_jid = clean_reply_jid(form.get("reply_jid", [""])[0])
        best_reply_jid = clean_reply_jid(
            db.best_reply_jid_for_phone(self.settings.db_path, phone, account_id)
        )
        if best_reply_jid and (
            not reply_jid
            or reply_jid.endswith("@s.whatsapp.net")
            or best_reply_jid.endswith("@lid")
        ):
            reply_jid = best_reply_jid
        text = form.get("text", [""])[0].strip()
        target = f"/messages?account_id={account_id}&phone={quote(phone)}"
        attachment = files.get("attachment")
        if len(phone) < 8:
            return target + "&notice=" + quote("Telefono requerido.")
        if not text and not attachment:
            return target + "&notice=" + quote("Escribe un mensaje o adjunta un archivo.")

        contact_id = db.upsert_contact_from_message(
            self.settings.db_path, phone, account_id=account_id
        )
        session = db.get_open_chat_session(self.settings.db_path, account_id, phone)
        if attachment:
            content = bytes(attachment.get("content") or b"")
            if len(content) > MAX_UPLOAD_BYTES:
                return target + "&notice=" + quote("El archivo supera 50 MB.")
            original_name = str(attachment.get("filename") or "archivo")
            mime_type = str(attachment.get("content_type") or "")
            if not mime_type or mime_type == "application/octet-stream":
                mime_type = mimetypes.guess_type(original_name)[0] or "application/octet-stream"
            media_dir = self.settings.db_path.parent / "media"
            media_dir.mkdir(parents=True, exist_ok=True)
            stored_name = safe_upload_name(original_name, mime_type)
            stored_path = media_dir / stored_name
            stored_path.write_bytes(content)
            media_kind = media_kind_for_mime(mime_type)
            media_url = f"/media/{stored_name}"
            result = WhatsAppWebClient(self.settings, account_id).send_media(
                phone,
                str(stored_path.resolve()),
                mime_type,
                original_name,
                append_close_hint(text),
                reply_jid,
            )
            payload = {
                "text": append_close_hint(text or media_label_for_kind(media_kind, "outbound")),
                "mediaKind": media_kind,
                "mediaLabel": media_label_for_kind(media_kind, "outbound"),
                "mimeType": mime_type,
                "mediaUrl": media_url,
                "fileName": original_name,
                "mediaError": "" if result.ok else result.error,
            }
            db.create_message(
                self.settings.db_path,
                direction="outbound",
                phone=phone,
                body=json.dumps(payload, ensure_ascii=False),
                status=result.status if result.ok else "failed",
                account_id=account_id,
                contact_id=contact_id,
                provider_id=result.provider_id,
                error=result.error,
                reply_jid=reply_jid,
                session_id=int(session["id"]) if session else None,
            )
            notify_message_change()
            if result.ok:
                return target + "&notice=" + quote("Archivo enviado.")
            return target + "&notice=" + quote(f"No se pudo enviar archivo: {result.error}")

        result = WhatsAppWebClient(self.settings, account_id).send_text(phone, text, reply_jid)
        db.create_message(
            self.settings.db_path,
            direction="outbound",
            phone=phone,
            body=text,
            status=result.status if result.ok else "failed",
            account_id=account_id,
            contact_id=contact_id,
            provider_id=result.provider_id,
            error=result.error,
            reply_jid=reply_jid,
            session_id=int(session["id"]) if session else None,
        )
        notify_message_change()
        if result.ok:
            return target + "&notice=" + quote("Mensaje enviado.")
        return target + "&notice=" + quote(f"No se pudo enviar: {result.error}")

    def conversation_delete(self, form: dict[str, list[str]]) -> str:
        account_id = self.selected_account_id(form)
        phone = normalize_phone(form.get("phone", [""])[0])
        deleted = db.delete_conversation(self.settings.db_path, phone, account_id)
        notify_message_change()
        if deleted:
            return f"/messages?account_id={account_id}&notice=" + quote("Chat eliminado.")
        return f"/messages?account_id={account_id}&notice=" + quote("No se encontro el chat.")

    def conversation_new(self, form: dict[str, list[str]]) -> str:
        account_id = self.selected_account_id(form)
        phone = normalize_phone(form.get("phone", [""])[0])
        name = form.get("name", [""])[0].strip()
        text = form.get("text", [""])[0].strip()
        if len(phone) < 8:
            return f"/messages?account_id={account_id}&notice=" + quote("Telefono requerido.")
        contact_id = db.upsert_contact_from_message(
            self.settings.db_path, phone, name, account_id=account_id
        )
        if text:
            result = WhatsAppWebClient(self.settings, account_id).send_text(phone, text)
            db.create_message(
                self.settings.db_path,
                direction="outbound",
                phone=phone,
                body=text,
                status=result.status if result.ok else "failed",
                account_id=account_id,
                contact_id=contact_id,
                provider_id=result.provider_id,
                error=result.error,
            )
            notify_message_change()
            if not result.ok:
                return f"/messages?account_id={account_id}&phone={quote(phone)}&notice=" + quote(
                    f"Chat creado, pero no se pudo enviar: {result.error}"
                )
        else:
            db.create_message(
                self.settings.db_path,
                direction="outbound",
                phone=phone,
                body="Chat creado",
                status="draft",
                account_id=account_id,
                contact_id=contact_id,
            )
            notify_message_change()
        return f"/messages?account_id={account_id}&phone={quote(phone)}&notice=" + quote("Chat agregado.")

    def send_campaign(self, campaign_id: int) -> str:
        campaign = db.get_campaign(self.settings.db_path, campaign_id)
        if not campaign:
            return "/campaigns?notice=" + quote("Campana no encontrada.")
        account_id = int(campaign.get("account_id") or 1)
        campaign_target = f"/campaigns?account_id={account_id}"

        if (
            campaign["campaign_type"] != "template"
            and self.settings.require_approved_template_for_campaigns
            and not self.settings.whatsapp_dry_run
        ):
            return campaign_target + "&notice=" + quote(
                "Las campanas reales requieren plantilla aprobada."
            )

        contacts = db.eligible_contacts(
            self.settings.db_path, self.settings.campaign_batch_limit, account_id
        )
        if not contacts:
            return campaign_target + "&notice=" + quote("No hay contactos con opt-in.")

        web_client = WhatsAppWebClient(self.settings, account_id)
        cloud_client = WhatsAppClient(self.settings)
        sent = 0
        failed = 0
        for contact in contacts:
            if campaign["campaign_type"] == "template":
                body = f"template:{campaign['template_name']}:{campaign['template_language']}"
                if self.settings.whatsapp_dry_run:
                    result = cloud_client.send_template(
                        contact["phone"],
                        campaign["template_name"],
                        campaign["template_language"],
                    )
                else:
                    result = web_client.send_text(contact["phone"], body)
            else:
                body = campaign["message"]
                if self.settings.whatsapp_dry_run:
                    result = cloud_client.send_text(contact["phone"], campaign["message"])
                else:
                    result = web_client.send_text(contact["phone"], campaign["message"])

            status = result.status if result.ok else "failed"
            db.create_message(
                self.settings.db_path,
                direction="outbound",
                phone=contact["phone"],
                body=body,
                status=status,
                campaign_id=campaign["id"],
                contact_id=contact["id"],
                account_id=account_id,
                provider_id=result.provider_id,
                error=result.error,
            )
            notify_message_change()
            if result.ok:
                sent += 1
            else:
                failed += 1

        db.mark_campaign_sent(
            self.settings.db_path,
            campaign["id"],
            "sent" if failed == 0 else "partial",
        )
        return f"/messages?account_id={account_id}&notice=" + quote(
            f"Envio procesado: {sent} correctos, {failed} fallidos."
        )

    def handle_webhook_get(self, query: dict[str, list[str]]) -> tuple[int, str, str]:
        mode = query.get("hub.mode", [""])[0]
        token = query.get("hub.verify_token", [""])[0]
        challenge = query.get("hub.challenge", [""])[0]
        if mode == "subscribe" and token == self.settings.whatsapp_webhook_verify_token:
            return HTTPStatus.OK, "text/plain", challenge
        return HTTPStatus.FORBIDDEN, "text/plain", "Verification failed"

    def handle_webhook_post(self, payload: dict[str, Any]) -> dict[str, str]:
        event_type = "unknown"
        try:
            entry = payload.get("entry", [])
            changes = entry[0].get("changes", []) if entry else []
            value = changes[0].get("value", {}) if changes else {}
            if value.get("messages"):
                event_type = "message"
                for message in value.get("messages", []):
                    phone = str(message.get("from", ""))
                    body = extract_inbound_text(message)
                    db.create_message(
                        self.settings.db_path,
                        direction="inbound",
                        phone=phone,
                        body=body,
                        status="received",
                        provider_id=str(message.get("id", "")),
                    )
                    notify_message_change()
            elif value.get("statuses"):
                event_type = "status"
                for status in value.get("statuses", []):
                    db.update_message_status(
                        self.settings.db_path,
                        str(status.get("id", "")),
                        str(status.get("status", "")),
                    )
        finally:
            db.record_webhook_event(self.settings.db_path, event_type, payload)
        return {"status": "ok"}

    def handle_bridge_message(self, payload: dict[str, Any]) -> dict[str, str]:
        provider_id = str(payload.get("id", ""))
        account_phone = normalize_phone(str(payload.get("accountPhone", "")))
        account_name = str(payload.get("accountName", "") or "WhatsApp principal")
        try:
            payload_account_id = int(str(payload.get("accountId", "") or "0"))
        except ValueError:
            payload_account_id = 0
        if payload_account_id and db.get_whatsapp_account(
            self.settings.db_path, payload_account_id
        ):
            account_id = payload_account_id
            db.update_whatsapp_account_profile(
                self.settings.db_path, account_id, account_phone, account_name
            )
        else:
            account_id = db.ensure_whatsapp_account(
                self.settings.db_path,
                account_phone,
                account_name,
            )
        phone = normalize_phone(str(payload.get("phone", "")))
        sender_phone = normalize_phone(str(payload.get("senderPn", "")))
        body = str(payload.get("text", "")).strip()
        if not phone:
            phone = normalize_phone(str(payload.get("remoteJid", "")))
        if not body and payload.get("mediaLabel"):
            body = str(payload.get("mediaLabel", "")).strip()
        if payload.get("mediaKind"):
            body = json.dumps(payload, ensure_ascii=False)
        elif not body:
            body = json.dumps(payload, ensure_ascii=False)
        reply_jid = clean_reply_jid(
            str(payload.get("replyJid") or payload.get("remoteJid") or "")
        )
        push_name = str(payload.get("pushName", ""))
        profile_pic_url = str(payload.get("profilePicUrl", "") or "")
        existing = db.find_message_by_provider(self.settings.db_path, provider_id)
        if sender_phone:
            phone = sender_phone
            db.merge_jid_conversation(
                self.settings.db_path,
                reply_jid,
                sender_phone,
                push_name,
            )
        elif reply_jid:
            aliased_phone = db.resolve_phone_for_jid(self.settings.db_path, reply_jid)
            if aliased_phone:
                phone = aliased_phone

        contact_id = db.upsert_contact_from_message(
            self.settings.db_path,
            phone,
            push_name,
            profile_pic_url,
            account_id,
        )
        if existing:
            db.update_message_identity(
                self.settings.db_path,
                provider_id,
                phone,
                reply_jid,
                contact_id,
                body if body.startswith("{") else "",
            )
            notify_message_change()
            return {"status": "updated"}

        direction = str(payload.get("direction", "inbound"))
        if direction not in {"inbound", "outbound"}:
            direction = "inbound"
        db.create_message(
            self.settings.db_path,
            direction=direction,
            phone=phone,
            body=body,
            status="received" if direction == "inbound" else "sent",
            account_id=account_id,
            contact_id=contact_id,
            provider_id=provider_id,
            reply_jid=reply_jid,
        )
        notify_message_change()
        if direction == "inbound":
            self.maybe_start_ai_reply(account_id, phone, push_name)
        return {"status": "stored"}

    def maybe_start_ai_reply(
        self, account_id: int, phone: str, contact_name: str = ""
    ) -> None:
        account = db.get_whatsapp_account(self.settings.db_path, account_id) or {}
        if not int(account.get("bot_enabled") or 0):
            return
        service_mode = str(account.get("service_mode") or "property_horizontal")
        if service_mode != "property_horizontal" and not ai.configured(self.settings):
            return
        target = (
            self.send_property_flow
            if service_mode == "property_horizontal"
            else self.send_ai_reply
        )
        thread = threading.Thread(
            target=target,
            args=(account_id, phone, contact_name, str(account.get("bot_prompt") or "")),
            daemon=True,
        )
        thread.start()

    def send_property_text(
        self,
        account_id: int,
        phone: str,
        text: str,
        reply_jid: str,
        *,
        session_id: int | None = None,
        contact_id: int | None = None,
    ) -> None:
        result = WhatsAppWebClient(self.settings, account_id).send_text(
            phone, text, reply_jid
        )
        db.create_message(
            self.settings.db_path,
            direction="outbound",
            phone=phone,
            body=text,
            status=result.status if result.ok else "failed",
            provider_id=result.provider_id,
            error=result.error,
            account_id=account_id,
            contact_id=contact_id,
            reply_jid=reply_jid,
            session_id=session_id,
        )
        notify_message_change()

    def finalize_property_session(
        self,
        session: dict[str, Any],
        *,
        closed_by: str = "system",
        closing_text: str = "",
    ) -> None:
        session_id = int(session["id"])
        account_id = int(session["account_id"])
        phone = normalize_phone(str(session.get("phone") or ""))
        contact_id = (
            int(session.get("contact_id"))
            if session.get("contact_id") is not None
            else None
        )
        if closing_text:
            reply_jid = clean_reply_jid(
                db.best_reply_jid_for_phone(self.settings.db_path, phone, account_id)
            )
            self.send_property_text(
                account_id,
                phone,
                closing_text,
                reply_jid,
                session_id=session_id,
                contact_id=contact_id,
            )
        created = str(session.get("created_at") or "")
        duration_seconds = 0
        if created:
            duration_seconds = max(
                1,
                int(
                    time.time()
                    - datetime.fromisoformat(created.replace("Z", "+00:00")).timestamp()
                ),
            )
        db.update_chat_session(
            self.settings.db_path,
            session_id,
            state="CERRADO",
            workflow_step="closed",
            closed_at=db.utcnow(),
            duration_seconds=duration_seconds,
        )
        area = str(session.get("area") or "")
        role = property_role_for_area(area)
        if role:
            db.create_operator_notification(
                self.settings.db_path,
                account_id,
                role,
                f"El chat fue cerrado por {closed_by}.",
                session_id,
            )
        notify_message_change()

    def session_is_stale(self, session: dict[str, Any]) -> bool:
        if str(session.get("state") or "") not in {"ACTIVO", "ESPERANDO_ASIGNACION"}:
            return False
        last_message_at = db.get_chat_session_last_message_at(
            self.settings.db_path, int(session["id"])
        )
        if not last_message_at:
            last_message_at = str(session.get("created_at") or "")
        if not last_message_at:
            return False
        try:
            stamp = datetime.fromisoformat(last_message_at.replace("Z", "+00:00"))
        except ValueError:
            return False
        return (time.time() - stamp.timestamp()) >= PROPERTY_AUTO_CLOSE_SECONDS

    def send_property_flow(
        self, account_id: int, phone: str, contact_name: str, prompt: str
    ) -> None:
        del prompt
        history = db.list_conversation_messages(
            self.settings.db_path, phone, 32, account_id
        )
        if not history:
            return
        latest = history[-1]
        if str(latest.get("direction") or "") != "inbound":
            return
        reply_jid = clean_reply_jid(
            str(latest.get("reply_jid") or db.best_reply_jid_for_phone(self.settings.db_path, phone, account_id))
        )
        latest_text = property_plain_text(str(latest.get("body") or ""))
        latest_message_id = int(latest.get("id") or 0)
        contact_id = (
            int(latest.get("contact_id"))
            if latest.get("contact_id") is not None
            else None
        )
        session = db.get_open_chat_session(self.settings.db_path, account_id, phone)
        if session and self.session_is_stale(session):
            self.finalize_property_session(
                session,
                closed_by="inactividad",
                closing_text=(
                    "La conversacion anterior fue cerrada por inactividad.\n\n"
                    "Vamos a iniciar una nueva atencion."
                ),
            )
            session = None
        if not session:
            resident = db.find_resident_profile_by_phone(
                self.settings.db_path, account_id, phone
            )
            session_id = db.create_chat_session(
                self.settings.db_path,
                account_id,
                phone,
                contact_id,
                int(resident["id"]) if resident else None,
            )
            db.attach_message_to_session(
                self.settings.db_path, latest_message_id, session_id
            )
            session = db.get_chat_session(self.settings.db_path, session_id)
            account = db.get_whatsapp_account(self.settings.db_path, account_id) or {}
            welcome = (
                f"Bienvenido a {str(account.get('name') or 'tu unidad residencial')}.\n\n"
                "Seleccione una opcion:\n"
                "1. Porteria\n"
                "2. Administracion"
            )
            self.send_property_text(
                account_id,
                phone,
                welcome,
                reply_jid,
                session_id=session_id,
                contact_id=contact_id,
            )
            return

        db.attach_message_to_session(
            self.settings.db_path, latest_message_id, int(session["id"])
        )
        session_state = str(session.get("state") or "")
        workflow_step = str(session.get("workflow_step") or "")
        if session_state == "ACTIVO" and property_wants_close(latest_text):
            account = db.get_whatsapp_account(self.settings.db_path, account_id) or {}
            self.finalize_property_session(
                session,
                closed_by="residente",
                closing_text=(
                    "Su solicitud ha sido atendida.\n\n"
                    "La conversacion ha sido finalizada.\n\n"
                    f"Gracias por comunicarse con {str(account.get('name') or 'tu unidad residencial')}."
                ),
            )
            return
        if session_state in {"ACTIVO", "ESPERANDO_ASIGNACION"}:
            if session_state == "ESPERANDO_ASIGNACION":
                role = property_role_for_area(str(session.get("area") or ""))
                if role:
                    db.create_operator_notification(
                        self.settings.db_path,
                        account_id,
                        role,
                        "El residente envio un nuevo mensaje mientras el chat seguia en cola.",
                        int(session["id"]),
                    )
                    notify_message_change()
            return

        if workflow_step == "awaiting_area":
            area = property_parse_area(latest_text)
            if not area:
                self.send_property_text(
                    account_id,
                    phone,
                    "Por favor responde 1 para Porteria o 2 para Administracion.",
                    reply_jid,
                    session_id=int(session["id"]),
                    contact_id=contact_id,
                )
                return
            resident = db.find_resident_profile_by_phone(
                self.settings.db_path, account_id, phone
            )
            if resident:
                db.update_chat_session(
                    self.settings.db_path,
                    int(session["id"]),
                    area=area,
                    state="CONFIRMANDO_IDENTIFICACION",
                    workflow_step="confirm_resident",
                    resident_profile_id=int(resident["id"]),
                    contact_id=contact_id,
                )
                self.send_property_text(
                    account_id,
                    phone,
                    f"Apartamento identificado: Torre {resident['tower']} - Apto {resident['apartment']}.\n\nDesea continuar?",
                    reply_jid,
                    session_id=int(session["id"]),
                    contact_id=contact_id,
                )
                return
            db.update_chat_session(
                self.settings.db_path,
                int(session["id"]),
                area=area,
                state="PIDIENDO_NOMBRE",
                workflow_step="ask_name",
                contact_id=contact_id,
                pending_name="",
                pending_tower="",
                pending_apartment="",
            )
            self.send_property_text(
                account_id,
                phone,
                "No encontramos tu numero registrado.\n\nPor favor escribe tu nombre completo.",
                reply_jid,
                session_id=int(session["id"]),
                contact_id=contact_id,
            )
            return

        if workflow_step == "confirm_resident":
            if property_is_yes(latest_text):
                db.update_chat_session(
                    self.settings.db_path,
                    int(session["id"]),
                    state="ESPERANDO_ASIGNACION",
                    workflow_step="waiting_assignment",
                    contact_id=contact_id,
                )
                role = property_role_for_area(str(session.get("area") or ""))
                if role:
                    db.create_operator_notification(
                        self.settings.db_path,
                        account_id,
                        role,
                        f"Nuevo chat pendiente para {property_area_label(str(session.get('area') or ''))}.",
                        int(session["id"]),
                    )
                self.send_property_text(
                    account_id,
                    phone,
                    f"Tu solicitud fue enviada al equipo de {property_area_label(str(session.get('area') or '')).lower()}. En breve tomaran tu chat.",
                    reply_jid,
                    session_id=int(session["id"]),
                    contact_id=contact_id,
                )
                notify_message_change()
                return
            db.update_chat_session(
                self.settings.db_path,
                int(session["id"]),
                resident_profile_id=None,
                state="PIDIENDO_NOMBRE",
                workflow_step="ask_name",
                pending_name="",
                pending_tower="",
                pending_apartment="",
                contact_id=contact_id,
            )
            self.send_property_text(
                account_id,
                phone,
                "Entendido. Por favor escribe tu nombre completo.",
                reply_jid,
                session_id=int(session["id"]),
                contact_id=contact_id,
            )
            return

        if workflow_step == "ask_name":
            db.update_chat_session(
                self.settings.db_path,
                int(session["id"]),
                state="PIDIENDO_TORRE",
                workflow_step="ask_tower",
                pending_name=latest_text,
                contact_id=contact_id,
            )
            self.send_property_text(
                account_id,
                phone,
                "Gracias. Ahora escribe la torre.",
                reply_jid,
                session_id=int(session["id"]),
                contact_id=contact_id,
            )
            return

        if workflow_step == "ask_tower":
            db.update_chat_session(
                self.settings.db_path,
                int(session["id"]),
                state="PIDIENDO_APARTAMENTO",
                workflow_step="ask_apartment",
                pending_tower=latest_text,
                contact_id=contact_id,
            )
            self.send_property_text(
                account_id,
                phone,
                "Perfecto. Ahora escribe el apartamento.",
                reply_jid,
                session_id=int(session["id"]),
                contact_id=contact_id,
            )
            return

        if workflow_step == "ask_apartment":
            resident_profile_id = db.upsert_resident_profile(
                self.settings.db_path,
                account_id,
                phone,
                str(session.get("pending_name") or contact_name or phone),
                str(session.get("pending_tower") or ""),
                latest_text,
                contact_id,
            )
            db.update_chat_session(
                self.settings.db_path,
                int(session["id"]),
                resident_profile_id=resident_profile_id,
                state="ESPERANDO_ASIGNACION",
                workflow_step="waiting_assignment",
                contact_id=contact_id,
            )
            role = property_role_for_area(str(session.get("area") or ""))
            if role:
                db.create_operator_notification(
                    self.settings.db_path,
                    account_id,
                    role,
                    f"Nuevo chat pendiente para {property_area_label(str(session.get('area') or ''))}.",
                    int(session["id"]),
                )
            self.send_property_text(
                account_id,
                phone,
                f"Tu solicitud fue enviada al equipo de {property_area_label(str(session.get('area') or '')).lower()}. En breve tomaran tu chat.",
                reply_jid,
                session_id=int(session["id"]),
                contact_id=contact_id,
            )
            notify_message_change()

    def send_ai_reply(
        self, account_id: int, phone: str, contact_name: str, prompt: str
    ) -> None:
        try:
            history = db.list_conversation_messages(
                self.settings.db_path, phone, 16, account_id
            )
            reply_jid = next(
                (
                    clean_reply_jid(str(message.get("reply_jid") or ""))
                    for message in reversed(history)
                    if message.get("direction") == "inbound"
                    and clean_reply_jid(str(message.get("reply_jid") or ""))
                ),
                "",
            )
            menu_reply = ai.menu_choice_reply(ai.latest_inbound_text(history))
            if menu_reply:
                result = WhatsAppWebClient(self.settings, account_id).send_text(
                    phone, menu_reply, reply_jid
                )
                db.create_message(
                    self.settings.db_path,
                    direction="outbound",
                    phone=phone,
                    body=menu_reply,
                    status=result.status if result.ok else "failed",
                    provider_id=result.provider_id,
                    error=result.error,
                    account_id=account_id,
                    reply_jid=reply_jid,
                )
                notify_message_change()
                return
            if ai.should_ask_what_to_do(history):
                reply = ai.what_to_do_question()
                result = WhatsAppWebClient(self.settings, account_id).send_text(
                    phone, reply, reply_jid
                )
                db.create_message(
                    self.settings.db_path,
                    direction="outbound",
                    phone=phone,
                    body=reply,
                    status=result.status if result.ok else "failed",
                    provider_id=result.provider_id,
                    error=result.error,
                    account_id=account_id,
                    reply_jid=reply_jid,
                )
                notify_message_change()
                return

            audio_message = ai.latest_audio_message(history)
            if not audio_message and ai.wants_minutes_or_report(history):
                audio_message = ai.recent_audio_message(history)
            if audio_message:
                media_url = str(audio_message.get("media_url") or "")
                audio_path = (
                    self.settings.db_path.parent / "media" / Path(media_url).name
                    if media_url.startswith("/media/")
                    else Path("")
                )
                if ai.transcription_configured(self.settings):
                    transcript = ai.transcribe_audio(
                        self.settings,
                        audio_path,
                        str(audio_message.get("mime_type") or "audio/ogg"),
                    )
                    reply = ai.generate_minutes_from_transcript(
                        self.settings, prompt, transcript, contact_name
                    )
                    document = ai.generate_document_file(
                        self.settings.db_path.parent / "media",
                        "Acta de reunion",
                        reply,
                        "acta",
                    )
                    caption = "Adjunto acta generada desde audio."
                    result = WhatsAppWebClient(self.settings, account_id).send_media(
                        phone,
                        document["path"],
                        document["mime_type"],
                        document["file_name"],
                        caption,
                        reply_jid,
                    )
                    payload = {
                        "text": caption,
                        "mediaKind": "document",
                        "mediaLabel": "Acta en Word",
                        "mimeType": document["mime_type"],
                        "mediaUrl": document["media_url"],
                        "fileName": document["file_name"],
                        "mediaError": "" if result.ok else result.error,
                    }
                    db.create_message(
                        self.settings.db_path,
                        direction="outbound",
                        phone=phone,
                        body=json.dumps(payload, ensure_ascii=False),
                        status=result.status if result.ok else "failed",
                        provider_id=result.provider_id,
                        error=result.error,
                        account_id=account_id,
                        reply_jid=reply_jid,
                    )
                    notify_message_change()
                    return
                else:
                    reply = (
                        "Recibi el audio, pero aun falta configurar la transcripcion "
                        "para convertirlo en acta. Activa AI_TRANSCRIPTION_PROVIDER "
                        "y una clave de transcripcion para que pueda escuchar el audio "
                        "y redactar el acta automaticamente."
                    )
                result = WhatsAppWebClient(self.settings, account_id).send_text(
                    phone, reply, reply_jid
                )
                db.create_message(
                    self.settings.db_path,
                    direction="outbound",
                    phone=phone,
                    body=reply,
                    status=result.status if result.ok else "failed",
                    provider_id=result.provider_id,
                    error=result.error,
                    account_id=account_id,
                    reply_jid=reply_jid,
                )
                notify_message_change()
                return

            notice_request = ai.latest_notice_board_request(history)
            comunicado_request = ai.latest_comunicado_request(history)
            notice_followup = ai.latest_notice_board_followup(history)
            resource_followup = ai.latest_resource_followup(history)
            pending_notice_request = ai.pending_notice_board_request(history)
            pending_comunicado_request = ai.pending_comunicado_request(history)
            if comunicado_request:
                if not resource_followup:
                    reply = ai.comunicado_followup_question()
                    result = WhatsAppWebClient(self.settings, account_id).send_text(
                        phone, reply, reply_jid
                    )
                    db.create_message(
                        self.settings.db_path,
                        direction="outbound",
                        phone=phone,
                        body=reply,
                        status=result.status if result.ok else "failed",
                        provider_id=result.provider_id,
                        error=result.error,
                        account_id=account_id,
                        reply_jid=reply_jid,
                    )
                    notify_message_change()
                    return
                recent_images = ai.recent_image_messages(history)
                source_paths = [
                    str((self.settings.db_path.parent / "media" / Path(item["media_url"]).name).resolve())
                    for item in recent_images
                    if str(item.get("media_url") or "").startswith("/media/")
                ]
                if ai.resource_answer_has_images(resource_followup["answer"]) and not source_paths:
                    reply = (
                        "Perfecto. Enviame las imagenes y, si tambien tienes texto, "
                        "me lo compartes para integrarlo en el comunicado."
                    )
                    result = WhatsAppWebClient(self.settings, account_id).send_text(
                        phone, reply, reply_jid
                    )
                    db.create_message(
                        self.settings.db_path,
                        direction="outbound",
                        phone=phone,
                        body=reply,
                        status=result.status if result.ok else "failed",
                        provider_id=result.provider_id,
                        error=result.error,
                        account_id=account_id,
                        reply_jid=reply_jid,
                    )
                    notify_message_change()
                    return
                poster = ai.generate_notice_board(
                    self.settings,
                    ai.merge_notice_request(comunicado_request, resource_followup["answer"]),
                    self.settings.db_path.parent / "media",
                    contact_name,
                    source_paths,
                )
                caption = "Comunicado generado."
                result = WhatsAppWebClient(self.settings, account_id).send_media(
                    phone,
                    poster["path"],
                    poster["mime_type"],
                    poster["file_name"],
                    caption,
                    reply_jid,
                )
                payload = {
                    "text": caption,
                    "mediaKind": "image",
                    "mediaLabel": "Comunicado generado",
                    "mimeType": poster["mime_type"],
                    "mediaUrl": poster["media_url"],
                    "fileName": poster["file_name"],
                    "mediaError": "" if result.ok else result.error,
                }
                db.create_message(
                    self.settings.db_path,
                    direction="outbound",
                    phone=phone,
                    body=json.dumps(payload, ensure_ascii=False),
                    status=result.status if result.ok else "failed",
                    provider_id=result.provider_id,
                    error=result.error,
                    account_id=account_id,
                    reply_jid=reply_jid,
                )
                notify_message_change()
                return
            if pending_comunicado_request:
                recent_images = ai.recent_image_messages(history)
                source_paths = [
                    str((self.settings.db_path.parent / "media" / Path(item["media_url"]).name).resolve())
                    for item in recent_images
                    if str(item.get("media_url") or "").startswith("/media/")
                ]
                if source_paths:
                    supplemental = ai.latest_nonmedia_inbound_text(history)
                    poster = ai.generate_notice_board(
                        self.settings,
                        ai.merge_notice_request(pending_comunicado_request, supplemental),
                        self.settings.db_path.parent / "media",
                        contact_name,
                        source_paths,
                    )
                    caption = "Comunicado generado."
                    result = WhatsAppWebClient(self.settings, account_id).send_media(
                        phone,
                        poster["path"],
                        poster["mime_type"],
                        poster["file_name"],
                        caption,
                        reply_jid,
                    )
                    payload = {
                        "text": caption,
                        "mediaKind": "image",
                        "mediaLabel": "Comunicado generado",
                        "mimeType": poster["mime_type"],
                        "mediaUrl": poster["media_url"],
                        "fileName": poster["file_name"],
                        "mediaError": "" if result.ok else result.error,
                    }
                    db.create_message(
                        self.settings.db_path,
                        direction="outbound",
                        phone=phone,
                        body=json.dumps(payload, ensure_ascii=False),
                        status=result.status if result.ok else "failed",
                        provider_id=result.provider_id,
                        error=result.error,
                        account_id=account_id,
                        reply_jid=reply_jid,
                    )
                    notify_message_change()
                    return
            if pending_notice_request:
                recent_images = ai.recent_image_messages(history)
                source_paths = [
                    str((self.settings.db_path.parent / "media" / Path(item["media_url"]).name).resolve())
                    for item in recent_images
                    if str(item.get("media_url") or "").startswith("/media/")
                ]
                if source_paths:
                    supplemental = ai.latest_nonmedia_inbound_text(history)
                    poster = ai.generate_notice_board(
                        self.settings,
                        ai.merge_notice_request(pending_notice_request, supplemental),
                        self.settings.db_path.parent / "media",
                        contact_name,
                        source_paths,
                    )
                    caption = "Cartelera generada para ascensor."
                    result = WhatsAppWebClient(self.settings, account_id).send_media(
                        phone,
                        poster["path"],
                        poster["mime_type"],
                        poster["file_name"],
                        caption,
                        reply_jid,
                    )
                    payload = {
                        "text": caption,
                        "mediaKind": "image",
                        "mediaLabel": "Cartelera generada",
                        "mimeType": poster["mime_type"],
                        "mediaUrl": poster["media_url"],
                        "fileName": poster["file_name"],
                        "mediaError": "" if result.ok else result.error,
                    }
                    db.create_message(
                        self.settings.db_path,
                        direction="outbound",
                        phone=phone,
                        body=json.dumps(payload, ensure_ascii=False),
                        status=result.status if result.ok else "failed",
                        provider_id=result.provider_id,
                        error=result.error,
                        account_id=account_id,
                        reply_jid=reply_jid,
                    )
                    notify_message_change()
                    return
            if notice_request:
                if not resource_followup:
                    reply = ai.notice_board_followup_question()
                    result = WhatsAppWebClient(self.settings, account_id).send_text(
                        phone, reply, reply_jid
                    )
                    db.create_message(
                        self.settings.db_path,
                        direction="outbound",
                        phone=phone,
                        body=reply,
                        status=result.status if result.ok else "failed",
                        provider_id=result.provider_id,
                        error=result.error,
                        account_id=account_id,
                        reply_jid=reply_jid,
                    )
                    notify_message_change()
                    return
                recent_images = ai.recent_image_messages(history)
                source_paths = [
                    str((self.settings.db_path.parent / "media" / Path(item["media_url"]).name).resolve())
                    for item in recent_images
                    if str(item.get("media_url") or "").startswith("/media/")
                ]
                if ai.resource_answer_has_images(resource_followup["answer"]) and not source_paths:
                    reply = (
                        f"{ai.NOTICE_BOARD_ASK_MARKER} Perfecto. Enviame las imagenes "
                        "y, si tambien tienes texto, me lo compartes para integrarlo."
                    )
                    result = WhatsAppWebClient(self.settings, account_id).send_text(
                        phone, reply, reply_jid
                    )
                    db.create_message(
                        self.settings.db_path,
                        direction="outbound",
                        phone=phone,
                        body=reply,
                        status=result.status if result.ok else "failed",
                        provider_id=result.provider_id,
                        error=result.error,
                        account_id=account_id,
                        reply_jid=reply_jid,
                    )
                    notify_message_change()
                    return
                poster = ai.generate_notice_board(
                    self.settings,
                    ai.merge_notice_request(notice_request, resource_followup["answer"]),
                    self.settings.db_path.parent / "media",
                    contact_name,
                    source_paths,
                )
                caption = "Cartelera generada para ascensor."
                result = WhatsAppWebClient(self.settings, account_id).send_media(
                    phone,
                    poster["path"],
                    poster["mime_type"],
                    poster["file_name"],
                    caption,
                    reply_jid,
                )
                payload = {
                    "text": caption,
                    "mediaKind": "image",
                    "mediaLabel": "Cartelera generada",
                    "mimeType": poster["mime_type"],
                    "mediaUrl": poster["media_url"],
                    "fileName": poster["file_name"],
                    "mediaError": "" if result.ok else result.error,
                }
                db.create_message(
                    self.settings.db_path,
                    direction="outbound",
                    phone=phone,
                    body=json.dumps(payload, ensure_ascii=False),
                    status=result.status if result.ok else "failed",
                    provider_id=result.provider_id,
                    error=result.error,
                    account_id=account_id,
                    reply_jid=reply_jid,
                )
                notify_message_change()
                return
            if notice_followup:
                recent_images = ai.recent_image_messages(history)
                source_paths = [
                    str((self.settings.db_path.parent / "media" / Path(item["media_url"]).name).resolve())
                    for item in recent_images
                    if str(item.get("media_url") or "").startswith("/media/")
                ]
                if ai.resource_answer_has_images(notice_followup["answer"]) and not source_paths:
                    reply = (
                        f"{ai.NOTICE_BOARD_ASK_MARKER} Perfecto. Enviame las fotos y en "
                        "seguida te armo la cartelera."
                    )
                    result = WhatsAppWebClient(self.settings, account_id).send_text(
                        phone, reply, reply_jid
                    )
                    db.create_message(
                        self.settings.db_path,
                        direction="outbound",
                        phone=phone,
                        body=reply,
                        status=result.status if result.ok else "failed",
                        provider_id=result.provider_id,
                        error=result.error,
                        account_id=account_id,
                        reply_jid=reply_jid,
                    )
                    notify_message_change()
                    return
                if ai.resource_answer_has_text(notice_followup["answer"]) and not source_paths:
                    reply = (
                        f"{ai.NOTICE_BOARD_ASK_MARKER} Perfecto. Si tambien tienes imagenes "
                        "me las puedes enviar; si no, con ese texto te la propongo yo."
                    )
                    result = WhatsAppWebClient(self.settings, account_id).send_text(
                        phone, reply, reply_jid
                    )
                    db.create_message(
                        self.settings.db_path,
                        direction="outbound",
                        phone=phone,
                        body=reply,
                        status=result.status if result.ok else "failed",
                        provider_id=result.provider_id,
                        error=result.error,
                        account_id=account_id,
                        reply_jid=reply_jid,
                    )
                    notify_message_change()
                    return
                poster = ai.generate_notice_board(
                    self.settings,
                    ai.merge_notice_request(
                        notice_followup["request"], notice_followup["answer"]
                    ),
                    self.settings.db_path.parent / "media",
                    contact_name,
                    source_paths,
                )
                caption = "Cartelera generada para ascensor."
                result = WhatsAppWebClient(self.settings, account_id).send_media(
                    phone,
                    poster["path"],
                    poster["mime_type"],
                    poster["file_name"],
                    caption,
                    reply_jid,
                )
                payload = {
                    "text": caption,
                    "mediaKind": "image",
                    "mediaLabel": "Cartelera generada",
                    "mimeType": poster["mime_type"],
                    "mediaUrl": poster["media_url"],
                    "fileName": poster["file_name"],
                    "mediaError": "" if result.ok else result.error,
                }
                db.create_message(
                    self.settings.db_path,
                    direction="outbound",
                    phone=phone,
                    body=json.dumps(payload, ensure_ascii=False),
                    status=result.status if result.ok else "failed",
                    provider_id=result.provider_id,
                    error=result.error,
                    account_id=account_id,
                    reply_jid=reply_jid,
                )
                notify_message_change()
                return

            if ai.wants_minutes_or_report(history):
                reply = ai.generate_reply(
                    self.settings,
                    prompt,
                    history,
                    contact_name,
                    timeout_seconds=max(self.settings.ai_timeout_seconds, 90),
                )
                kind = ai.document_kind(history)
                title = {
                    "informe": "Informe Administrativo",
                    "pqrs": "Respuesta PQR",
                    "acta": "Acta",
                }.get(kind, "Documento")
                document = ai.generate_document_file(
                    self.settings.db_path.parent / "media",
                    title,
                    reply,
                    kind,
                )
                caption = f"Adjunto {title.lower()} en Word."
                result = WhatsAppWebClient(self.settings, account_id).send_media(
                    phone,
                    document["path"],
                    document["mime_type"],
                    document["file_name"],
                    caption,
                    reply_jid,
                )
                payload = {
                    "text": caption,
                    "mediaKind": "document",
                    "mediaLabel": f"{title} en Word",
                    "mimeType": document["mime_type"],
                    "mediaUrl": document["media_url"],
                    "fileName": document["file_name"],
                    "mediaError": "" if result.ok else result.error,
                }
                db.create_message(
                    self.settings.db_path,
                    direction="outbound",
                    phone=phone,
                    body=json.dumps(payload, ensure_ascii=False),
                    status=result.status if result.ok else "failed",
                    provider_id=result.provider_id,
                    error=result.error,
                    account_id=account_id,
                    reply_jid=reply_jid,
                )
                notify_message_change()
                return

            image_prompt = ai.latest_image_prompt(history)
            if image_prompt:
                image = ai.generate_image(
                    self.settings, image_prompt, self.settings.db_path.parent / "media"
                )
                caption = short(f"Imagen generada: {image_prompt}", 900)
                result = WhatsAppWebClient(self.settings, account_id).send_media(
                    phone,
                    image["path"],
                    image["mime_type"],
                    image["file_name"],
                    caption,
                    reply_jid,
                )
                payload = {
                    "text": caption,
                    "mediaKind": "image",
                    "mediaLabel": "Imagen generada",
                    "mimeType": image["mime_type"],
                    "mediaUrl": image["media_url"],
                    "fileName": image["file_name"],
                    "mediaError": "" if result.ok else result.error,
                }
                db.create_message(
                    self.settings.db_path,
                    direction="outbound",
                    phone=phone,
                    body=json.dumps(payload, ensure_ascii=False),
                    status=result.status if result.ok else "failed",
                    provider_id=result.provider_id,
                    error=result.error,
                    account_id=account_id,
                    reply_jid=reply_jid,
                )
                notify_message_change()
                return

            if ai.wants_minutes_or_report(history):
                reply = ai.generate_reply(
                    self.settings,
                    prompt,
                    history,
                    contact_name,
                    timeout_seconds=max(self.settings.ai_timeout_seconds, 90),
                )
                kind = ai.document_kind(history)
                title = "Informe" if kind == "informe" else "Acta"
                document = ai.generate_document_file(
                    self.settings.db_path.parent / "media",
                    title,
                    reply,
                    kind,
                )
                caption = f"Adjunto {kind} generado en Word."
                result = WhatsAppWebClient(self.settings, account_id).send_media(
                    phone,
                    document["path"],
                    document["mime_type"],
                    document["file_name"],
                    caption,
                    reply_jid,
                )
                payload = {
                    "text": caption,
                    "mediaKind": "document",
                    "mediaLabel": f"{title} en Word",
                    "mimeType": document["mime_type"],
                    "mediaUrl": document["media_url"],
                    "fileName": document["file_name"],
                    "mediaError": "" if result.ok else result.error,
                }
                db.create_message(
                    self.settings.db_path,
                    direction="outbound",
                    phone=phone,
                    body=json.dumps(payload, ensure_ascii=False),
                    status=result.status if result.ok else "failed",
                    provider_id=result.provider_id,
                    error=result.error,
                    account_id=account_id,
                    reply_jid=reply_jid,
                )
                notify_message_change()
                return

            reply = ai.generate_reply(self.settings, prompt, history, contact_name)
            result = WhatsAppWebClient(self.settings, account_id).send_text(
                phone, reply, reply_jid
            )
            db.create_message(
                self.settings.db_path,
                direction="outbound",
                phone=phone,
                body=reply,
                status=result.status if result.ok else "failed",
                provider_id=result.provider_id,
                error=result.error,
                account_id=account_id,
                reply_jid=reply_jid,
            )
            notify_message_change()
        except ai.AiReplyError as exc:
            db.create_message(
                self.settings.db_path,
                direction="outbound",
                phone=phone,
                body="[Bot IA] No se pudo responder automaticamente.",
                status="failed",
                error=str(exc),
                account_id=account_id,
            )
            notify_message_change()
        except RuntimeError as exc:
            db.create_message(
                self.settings.db_path,
                direction="outbound",
                phone=phone,
                body="[Bot IA] No se pudo enviar la respuesta automatica.",
                status="failed",
                error=str(exc),
                account_id=account_id,
            )
        finally:
            notify_message_change()

    def property_target_url(
        self, account_id: int, role: str, operator_id: str, session_id: int | str = ""
    ) -> str:
        base = f"/property?account_id={account_id}&role={quote(role)}&operator_id={quote(operator_id)}"
        return base + (f"&session_id={int(session_id)}" if str(session_id).isdigit() else "")

    def property_send(
        self, form: dict[str, list[str]], files: dict[str, dict[str, Any]] | None = None
    ) -> str:
        account_id = self.selected_account_id(form)
        role = str(form.get("role", ["PORTERIA"])[0] or "PORTERIA").upper()
        operator_id = str(form.get("operator_id", [""])[0])
        session_id_raw = str(form.get("session_id", [""])[0] or "")
        target = self.property_target_url(account_id, role, operator_id, session_id_raw)
        if not session_id_raw.isdigit():
            return target + "&notice=" + quote("Sesion invalida.")
        session = db.get_chat_session(self.settings.db_path, int(session_id_raw))
        operator = db.row_to_dict(
            next(
                (
                    row
                    for row in db.list_internal_users(
                        self.settings.db_path, None if role == "SUPER_ADMIN" else account_id, ""
                    )
                    if str(row["id"]) == operator_id
                ),
                None,
            )
        )
        if not session or not operator:
            return target + "&notice=" + quote("No se encontro la sesion u operador.")
        if str(session.get("assigned_user_id") or "") != operator_id or str(session.get("state") or "") != "ACTIVO":
            return target + "&notice=" + quote("El chat no esta asignado a este operador.")

        text = form.get("text", [""])[0].strip()
        attachment = (files or {}).get("attachment")
        if not text and not attachment:
            return target + "&notice=" + quote("Escribe un mensaje o adjunta un archivo.")

        phone = normalize_phone(str(session.get("phone") or ""))
        reply_jid = clean_reply_jid(
            db.best_reply_jid_for_phone(self.settings.db_path, phone, account_id)
        )
        contact_id = (
            int(session.get("contact_id"))
            if session.get("contact_id") is not None
            else None
        )
        if attachment:
            content = bytes(attachment.get("content") or b"")
            if len(content) > MAX_UPLOAD_BYTES:
                return target + "&notice=" + quote("El archivo supera 50 MB.")
            original_name = str(attachment.get("filename") or "archivo")
            mime_type = str(attachment.get("content_type") or "")
            if not mime_type or mime_type == "application/octet-stream":
                mime_type = mimetypes.guess_type(original_name)[0] or "application/octet-stream"
            media_dir = self.settings.db_path.parent / "media"
            media_dir.mkdir(parents=True, exist_ok=True)
            stored_name = safe_upload_name(original_name, mime_type)
            stored_path = media_dir / stored_name
            stored_path.write_bytes(content)
            media_kind = media_kind_for_mime(mime_type)
            media_url = f"/media/{stored_name}"
            result = WhatsAppWebClient(self.settings, account_id).send_media(
                phone,
                str(stored_path.resolve()),
                mime_type,
                original_name,
                text,
                reply_jid,
            )
            payload = {
                "text": text or media_label_for_kind(media_kind, "outbound"),
                "mediaKind": media_kind,
                "mediaLabel": media_label_for_kind(media_kind, "outbound"),
                "mimeType": mime_type,
                "mediaUrl": media_url,
                "fileName": original_name,
                "mediaError": "" if result.ok else result.error,
            }
            db.create_message(
                self.settings.db_path,
                direction="outbound",
                phone=phone,
                body=json.dumps(payload, ensure_ascii=False),
                status=result.status if result.ok else "failed",
                account_id=account_id,
                contact_id=contact_id,
                provider_id=result.provider_id,
                error=result.error,
                reply_jid=reply_jid,
                session_id=int(session_id_raw),
            )
        else:
            text = append_close_hint(text)
            result = WhatsAppWebClient(self.settings, account_id).send_text(
                phone, text, reply_jid
            )
            db.create_message(
                self.settings.db_path,
                direction="outbound",
                phone=phone,
                body=text,
                status=result.status if result.ok else "failed",
                account_id=account_id,
                contact_id=contact_id,
                provider_id=result.provider_id,
                error=result.error,
                reply_jid=reply_jid,
                session_id=int(session_id_raw),
            )
        add_body = f"{operator['name']} respondio al residente."
        db.create_operator_notification(
            self.settings.db_path,
            account_id,
            operator["role"],
            add_body,
            int(session_id_raw),
        )
        notify_message_change()
        return target + "&notice=" + quote("Mensaje enviado al residente.")

    def property_claim(self, form: dict[str, list[str]]) -> str:
        account_id = self.selected_account_id(form)
        role = str(form.get("role", ["PORTERIA"])[0] or "PORTERIA").upper()
        operator_id = str(form.get("operator_id", [""])[0])
        session_id_raw = str(form.get("session_id", [""])[0] or "")
        target = self.property_target_url(account_id, role, operator_id, session_id_raw)
        if not session_id_raw.isdigit():
            return target + "&notice=" + quote("Sesion invalida.")
        session = db.get_chat_session(self.settings.db_path, int(session_id_raw))
        operator = None
        for candidate in db.list_internal_users(
            self.settings.db_path, None if role == "SUPER_ADMIN" else account_id, ""
        ):
            if str(candidate["id"]) == operator_id:
                operator = candidate
                break
        if not session or not operator:
            return target + "&notice=" + quote("No se encontro la sesion u operador.")
        expected_role = property_role_for_area(str(session.get("area") or ""))
        if operator["role"] != expected_role:
            return target + "&notice=" + quote("El operador no pertenece al area del chat.")
        if str(session.get("assigned_user_id") or "") not in {"", operator_id}:
            return target + "&notice=" + quote("El chat ya esta en atencion.")
        db.update_chat_session(
            self.settings.db_path,
            int(session_id_raw),
            assigned_user_id=int(operator_id),
            assigned_at=db.utcnow(),
            state="ACTIVO",
            workflow_step="active",
        )
        db.create_operator_notification(
            self.settings.db_path,
            account_id,
            operator["role"],
            f"{operator['name']} tomo el chat.",
            int(session_id_raw),
        )
        notify_message_change()
        return target + "&notice=" + quote("Chat asignado al operador.")

    def property_close(self, form: dict[str, list[str]]) -> str:
        account_id = self.selected_account_id(form)
        role = str(form.get("role", ["PORTERIA"])[0] or "PORTERIA").upper()
        operator_id = str(form.get("operator_id", [""])[0])
        session_id_raw = str(form.get("session_id", [""])[0] or "")
        target = self.property_target_url(account_id, role, operator_id, session_id_raw)
        if not session_id_raw.isdigit():
            return target + "&notice=" + quote("Sesion invalida.")
        session = db.get_chat_session(self.settings.db_path, int(session_id_raw))
        if not session or str(session.get("assigned_user_id") or "") != operator_id:
            return target + "&notice=" + quote("El chat no pertenece a este operador.")
        account = db.get_whatsapp_account(self.settings.db_path, account_id) or {}
        close_text = (
            f"Su solicitud ha sido atendida.\n\n"
            "La conversacion ha sido finalizada.\n\n"
            f"Gracias por comunicarse con {str(account.get('name') or 'tu unidad residencial')}."
        )
        self.finalize_property_session(
            session,
            closed_by="operador",
            closing_text=close_text,
        )
        return target + "&notice=" + quote("Chat finalizado.")

    def api_send(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        phone = normalize_phone(str(payload.get("phone", "")))
        body = str(payload.get("body", "")).strip()
        if len(phone) < 8 or not body:
            return HTTPStatus.BAD_REQUEST, {"error": "phone and body are required"}
        client = WhatsAppClient(self.settings)
        result = client.send_text(phone, body)
        db.create_message(
            self.settings.db_path,
            direction="outbound",
            phone=phone,
            body=body,
            status=result.status if result.ok else "failed",
            provider_id=result.provider_id,
            error=result.error,
        )
        notify_message_change()
        return (
            HTTPStatus.OK if result.ok else HTTPStatus.BAD_GATEWAY,
            {
                "ok": result.ok,
                "status": result.status,
                "provider_id": result.provider_id,
                "error": result.error,
            },
        )


def extract_inbound_text(message: dict[str, Any]) -> str:
    if message.get("type") == "text":
        return str(message.get("text", {}).get("body", ""))
    return json.dumps(message, ensure_ascii=False)


APP = App(SETTINGS)


class Handler(BaseHTTPRequestHandler):
    server_version = "ConectaSuite/0.1"

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        path = parsed.path

        if path == "/":
            self.redirect("/devices")
            return
        if path == "/static/app.css":
            self.send_file(Path(__file__).parent / "static" / "app.css", "text/css")
            return
        if path == "/static/app.js":
            self.send_file(
                Path(__file__).parent / "static" / "app.js", "application/javascript"
            )
            return
        if path.startswith("/media/"):
            self.send_media(path)
            return
        if path == "/api/health":
            self.send_json({"status": "ok", "dry_run": SETTINGS.whatsapp_dry_run})
            return
        if path == "/api/device/status":
            try:
                account_id = APP.selected_account_id(query)
                self.send_json(WhatsAppWebClient(SETTINGS, account_id).get_status())
            except RuntimeError as exc:
                self.send_json(
                    {"ok": False, "connection": "bridge_offline", "error": str(exc)}
                )
            return
        if path == "/api/messages/partial":
            self.send_html(APP.render_messages_partial(query))
            return
        if path == "/api/property/partial":
            self.send_html(APP.render_property_partial(query))
            return
        if path == "/api/messages/events":
            self.stream_message_events()
            return
        if path == "/webhook":
            status, content_type, body = APP.handle_webhook_get(query)
            self.send_text(body, status=status, content_type=content_type)
            return

        routes = {
            "/dashboard": APP.render_dashboard,
            "/contacts": APP.render_contacts,
            "/devices": APP.render_devices,
            "/device": APP.render_device,
            "/campaigns": APP.render_campaigns,
            "/messages": APP.render_messages,
            "/property": APP.render_property,
            "/settings": APP.render_settings,
        }
        renderer = routes.get(path)
        if renderer:
            self.send_html(renderer(query))
            return

        self.send_text("Not found", status=HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/contacts":
            self.redirect(APP.create_contact(self.read_form()))
            return

        if path == "/device/start":
            self.redirect(APP.device_start(self.read_form()))
            return

        if path == "/device/accounts":
            self.redirect(APP.device_account_create(self.read_form()))
            return

        if path == "/device/accounts/delete":
            self.redirect(APP.device_account_delete(self.read_form()))
            return

        if path == "/device/logout":
            self.redirect(APP.device_logout(self.read_form()))
            return

        if path == "/device/reset":
            self.redirect(APP.device_reset(self.read_form()))
            return

        if path == "/device/pairing-code":
            self.redirect(APP.device_pairing_code(self.read_form()))
            return

        if path == "/device/bot":
            self.redirect(APP.device_bot(self.read_form()))
            return

        if path == "/device/send":
            self.redirect(APP.device_send(self.read_form()))
            return

        if path == "/messages/send":
            if self.headers.get("Content-Type", "").startswith("multipart/form-data"):
                form, files = self.read_multipart_form()
                self.redirect(APP.conversation_send_upload(form, files))
            else:
                self.redirect(APP.conversation_send(self.read_form()))
            return

        if path == "/messages/delete":
            self.redirect(APP.conversation_delete(self.read_form()))
            return

        if path == "/messages/new":
            self.redirect(APP.conversation_new(self.read_form()))
            return

        if path == "/property/send":
            if self.headers.get("Content-Type", "").startswith("multipart/form-data"):
                form, files = self.read_multipart_form()
                self.redirect(APP.property_send(form, files))
            else:
                self.redirect(APP.property_send(self.read_form()))
            return

        if path == "/property/claim":
            self.redirect(APP.property_claim(self.read_form()))
            return

        if path == "/property/close":
            self.redirect(APP.property_close(self.read_form()))
            return

        contact_match = re.fullmatch(r"/contacts/(\d+)/archive", path)
        if contact_match:
            form = self.read_form()
            account_id = APP.selected_account_id(form)
            db.archive_contact(SETTINGS.db_path, int(contact_match.group(1)), account_id)
            self.redirect(f"/contacts?account_id={account_id}&notice=" + quote("Contacto archivado."))
            return

        if path == "/campaigns":
            self.redirect(APP.create_campaign(self.read_form()))
            return

        campaign_match = re.fullmatch(r"/campaigns/(\d+)/send", path)
        if campaign_match:
            self.redirect(APP.send_campaign(int(campaign_match.group(1))))
            return

        if path == "/webhook":
            payload = self.read_json()
            self.send_json(APP.handle_webhook_post(payload))
            return

        if path == "/api/send":
            status, payload = APP.api_send(self.read_json())
            self.send_json(payload, status=status)
            return

        if path == "/api/bridge/messages":
            auth = self.headers.get("Authorization", "")
            token = auth[7:] if auth.startswith("Bearer ") else ""
            if token != SETTINGS.app_ingest_token:
                self.send_json({"error": "unauthorized"}, status=HTTPStatus.UNAUTHORIZED)
                return
            self.send_json(APP.handle_bridge_message(self.read_json()))
            return

        self.send_text("Not found", status=HTTPStatus.NOT_FOUND)

    def read_body(self) -> bytes:
        length = int(self.headers.get("Content-Length", "0") or "0")
        return self.rfile.read(length) if length else b""

    def read_form(self) -> dict[str, list[str]]:
        body = self.read_body().decode("utf-8", errors="replace")
        return parse_qs(body, keep_blank_values=True)

    def read_json(self) -> dict[str, Any]:
        body = self.read_body()
        if not body:
            return {}
        return json.loads(body.decode("utf-8"))

    def read_multipart_form(
        self,
    ) -> tuple[dict[str, list[str]], dict[str, dict[str, Any]]]:
        content_type = self.headers.get("Content-Type", "")
        body = self.read_body()
        raw = (
            f"Content-Type: {content_type}\r\n"
            "MIME-Version: 1.0\r\n\r\n"
        ).encode("utf-8") + body
        message = BytesParser(policy=email_policy).parsebytes(raw)
        form: dict[str, list[str]] = {}
        files: dict[str, dict[str, Any]] = {}
        if not message.is_multipart():
            return form, files
        for part in message.iter_parts():
            disposition = part.get_content_disposition()
            if disposition != "form-data":
                continue
            name = part.get_param("name", header="content-disposition") or ""
            filename = part.get_filename()
            content = part.get_payload(decode=True) or b""
            if filename:
                if not content:
                    continue
                files[name] = {
                    "filename": filename,
                    "content_type": part.get_content_type(),
                    "content": content,
                }
            else:
                form.setdefault(name, []).append(content.decode("utf-8", errors="replace"))
        return form, files

    def send_html(self, body: str, status: int = HTTPStatus.OK) -> None:
        self.send_text(body, status=status, content_type="text/html; charset=utf-8")

    def send_text(
        self,
        body: str,
        status: int = HTTPStatus.OK,
        content_type: str = "text/plain; charset=utf-8",
    ) -> None:
        encoded = body.encode("utf-8")
        self.send_response(int(status))
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def send_json(self, payload: dict[str, Any], status: int = HTTPStatus.OK) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(int(status))
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_file(self, path: Path, content_type: str) -> None:
        if not path.exists():
            self.send_text("Not found", status=HTTPStatus.NOT_FOUND)
            return
        body = path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_media(self, request_path: str) -> None:
        media_name = Path(request_path).name
        media_path = SETTINGS.db_path.parent / "media" / media_name
        content_type = mimetypes.guess_type(media_path.name)[0] or "application/octet-stream"
        self.send_file(media_path, content_type)

    def stream_message_events(self) -> None:
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        last_seen = MESSAGE_VERSION
        try:
            self.wfile.write(f"event: ready\ndata: {last_seen}\n\n".encode("utf-8"))
            self.wfile.flush()
            while True:
                with MESSAGE_EVENTS:
                    MESSAGE_EVENTS.wait(timeout=25)
                    current = MESSAGE_VERSION
                if current != last_seen:
                    last_seen = current
                    payload = f"event: messages\ndata: {current}\n\n"
                else:
                    payload = f": keepalive {int(time.time())}\n\n"
                self.wfile.write(payload.encode("utf-8"))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            return

    def redirect(self, location: str) -> None:
        self.send_response(HTTPStatus.SEE_OTHER)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format: str, *args: Any) -> None:
        return


def main() -> None:
    httpd = ThreadingHTTPServer((SETTINGS.host, SETTINGS.port), Handler)
    print(f"{SETTINGS.app_name} running on http://{SETTINGS.host}:{SETTINGS.port}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping server")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
