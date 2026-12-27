from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def clean_reply_jid(raw: str) -> str:
    value = str(raw or "").strip()
    return value if re.fullmatch(r"[0-9A-Za-z_.:-]+@(s\.whatsapp\.net|lid|g\.us)", value) else ""


def phone_from_jid(raw: str) -> str:
    return re.sub(r"\D+", "", str(raw or "").split("@", 1)[0])


def connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(db_path: Path) -> None:
    with connect(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS contacts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                phone TEXT NOT NULL UNIQUE,
                profile_pic_url TEXT NOT NULL DEFAULT '',
                tag TEXT NOT NULL DEFAULT '',
                opt_in INTEGER NOT NULL DEFAULT 1,
                status TEXT NOT NULL DEFAULT 'active',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS whatsapp_accounts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                phone TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'active',
                bot_enabled INTEGER NOT NULL DEFAULT 0,
                bot_prompt TEXT NOT NULL DEFAULT '',
                service_mode TEXT NOT NULL DEFAULT 'property_horizontal',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS campaigns (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id INTEGER NOT NULL DEFAULT 1,
                name TEXT NOT NULL,
                campaign_type TEXT NOT NULL DEFAULT 'template',
                message TEXT NOT NULL DEFAULT '',
                template_name TEXT NOT NULL DEFAULT '',
                template_language TEXT NOT NULL DEFAULT 'es',
                status TEXT NOT NULL DEFAULT 'draft',
                created_at TEXT NOT NULL,
                last_sent_at TEXT
            );

            CREATE TABLE IF NOT EXISTS contact_accounts (
                account_id INTEGER NOT NULL,
                contact_id INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                PRIMARY KEY (account_id, contact_id),
                FOREIGN KEY (account_id) REFERENCES whatsapp_accounts(id) ON DELETE CASCADE,
                FOREIGN KEY (contact_id) REFERENCES contacts(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                campaign_id INTEGER,
                contact_id INTEGER,
                account_id INTEGER NOT NULL DEFAULT 1,
                session_id INTEGER,
                direction TEXT NOT NULL,
                phone TEXT NOT NULL,
                body TEXT NOT NULL,
                status TEXT NOT NULL,
                provider_id TEXT NOT NULL DEFAULT '',
                error TEXT NOT NULL DEFAULT '',
                reply_jid TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                FOREIGN KEY (campaign_id) REFERENCES campaigns(id) ON DELETE SET NULL,
                FOREIGN KEY (contact_id) REFERENCES contacts(id) ON DELETE SET NULL,
                FOREIGN KEY (account_id) REFERENCES whatsapp_accounts(id) ON DELETE SET DEFAULT
            );

            CREATE TABLE IF NOT EXISTS webhook_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_type TEXT NOT NULL,
                payload TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS jid_aliases (
                reply_jid TEXT PRIMARY KEY,
                phone TEXT NOT NULL,
                display_name TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS conversation_reads (
                account_id INTEGER NOT NULL DEFAULT 1,
                phone TEXT NOT NULL,
                last_read_message_id INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (account_id, phone)
            );

            CREATE TABLE IF NOT EXISTS resident_profiles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id INTEGER NOT NULL,
                contact_id INTEGER,
                phone TEXT NOT NULL,
                full_name TEXT NOT NULL,
                tower TEXT NOT NULL DEFAULT '',
                apartment TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(account_id, phone),
                FOREIGN KEY (contact_id) REFERENCES contacts(id) ON DELETE SET NULL,
                FOREIGN KEY (account_id) REFERENCES whatsapp_accounts(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS internal_users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id INTEGER,
                name TEXT NOT NULL,
                role TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (account_id) REFERENCES whatsapp_accounts(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS chat_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id INTEGER NOT NULL,
                phone TEXT NOT NULL,
                contact_id INTEGER,
                resident_profile_id INTEGER,
                area TEXT NOT NULL DEFAULT '',
                state TEXT NOT NULL DEFAULT 'PENDIENTE_SELECCION',
                workflow_step TEXT NOT NULL DEFAULT 'awaiting_area',
                assigned_user_id INTEGER,
                pending_name TEXT NOT NULL DEFAULT '',
                pending_tower TEXT NOT NULL DEFAULT '',
                pending_apartment TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                assigned_at TEXT,
                closed_at TEXT,
                duration_seconds INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY (account_id) REFERENCES whatsapp_accounts(id) ON DELETE CASCADE,
                FOREIGN KEY (contact_id) REFERENCES contacts(id) ON DELETE SET NULL,
                FOREIGN KEY (resident_profile_id) REFERENCES resident_profiles(id) ON DELETE SET NULL,
                FOREIGN KEY (assigned_user_id) REFERENCES internal_users(id) ON DELETE SET NULL
            );

            CREATE TABLE IF NOT EXISTS operator_notifications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id INTEGER NOT NULL,
                session_id INTEGER,
                role TEXT NOT NULL,
                body TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY (account_id) REFERENCES whatsapp_accounts(id) ON DELETE CASCADE,
                FOREIGN KEY (session_id) REFERENCES chat_sessions(id) ON DELETE CASCADE
            );

            CREATE INDEX IF NOT EXISTS idx_contacts_status
                ON contacts(status, opt_in);
            CREATE INDEX IF NOT EXISTS idx_messages_created
                ON messages(created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_messages_provider
                ON messages(provider_id);
            CREATE INDEX IF NOT EXISTS idx_messages_reply_jid
                ON messages(reply_jid);
            CREATE INDEX IF NOT EXISTS idx_resident_profiles_account_phone
                ON resident_profiles(account_id, phone);
            CREATE INDEX IF NOT EXISTS idx_chat_sessions_account_phone
                ON chat_sessions(account_id, phone, created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_chat_sessions_account_state
                ON chat_sessions(account_id, state, created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_operator_notifications_account_role
                ON operator_notifications(account_id, role, created_at DESC);
            """
        )
        columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(messages)").fetchall()
        }
        now = utcnow()
        conn.execute(
            """
            INSERT INTO whatsapp_accounts (id, name, phone, status, created_at, updated_at)
            VALUES (1, 'WhatsApp principal', '', 'active', ?, ?)
            ON CONFLICT(id) DO NOTHING
            """,
            (now, now),
        )
        if "account_id" not in columns:
            conn.execute("ALTER TABLE messages ADD COLUMN account_id INTEGER NOT NULL DEFAULT 1")
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_messages_account_phone
                ON messages(account_id, phone, id DESC)
            """
        )
        if "reply_jid" not in columns:
            conn.execute("ALTER TABLE messages ADD COLUMN reply_jid TEXT NOT NULL DEFAULT ''")
        if "session_id" not in columns:
            conn.execute("ALTER TABLE messages ADD COLUMN session_id INTEGER")
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_messages_session
                ON messages(session_id, id DESC)
            """
        )
        contact_columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(contacts)").fetchall()
        }
        if "profile_pic_url" not in contact_columns:
            conn.execute("ALTER TABLE contacts ADD COLUMN profile_pic_url TEXT NOT NULL DEFAULT ''")
        account_columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(whatsapp_accounts)").fetchall()
        }
        if "bot_enabled" not in account_columns:
            conn.execute("ALTER TABLE whatsapp_accounts ADD COLUMN bot_enabled INTEGER NOT NULL DEFAULT 0")
        if "bot_prompt" not in account_columns:
            conn.execute("ALTER TABLE whatsapp_accounts ADD COLUMN bot_prompt TEXT NOT NULL DEFAULT ''")
        if "service_mode" not in account_columns:
            conn.execute(
                "ALTER TABLE whatsapp_accounts ADD COLUMN service_mode TEXT NOT NULL DEFAULT 'property_horizontal'"
            )
        conn.execute(
            """
            UPDATE whatsapp_accounts
            SET service_mode = 'property_horizontal'
            WHERE service_mode = ''
            """
        )
        campaign_columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(campaigns)").fetchall()
        }
        if "account_id" not in campaign_columns:
            conn.execute("ALTER TABLE campaigns ADD COLUMN account_id INTEGER NOT NULL DEFAULT 1")
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_campaigns_account
                ON campaigns(account_id, created_at DESC)
            """
        )
        conn.execute(
            """
            INSERT OR IGNORE INTO contact_accounts (account_id, contact_id, created_at)
            SELECT 1, id, created_at
            FROM contacts
            WHERE status = 'active'
            """
        )
        conn.execute(
            """
            INSERT OR IGNORE INTO contact_accounts (account_id, contact_id, created_at)
            SELECT DISTINCT messages.account_id, messages.contact_id, contacts.created_at
            FROM messages
            JOIN contacts ON contacts.id = messages.contact_id
            WHERE messages.contact_id IS NOT NULL
            """
        )
        read_columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(conversation_reads)").fetchall()
        }
        read_pk = [
            row["name"]
            for row in conn.execute("PRAGMA table_info(conversation_reads)").fetchall()
            if int(row["pk"] or 0)
        ]
        if "account_id" not in read_columns or read_pk == ["phone"]:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS conversation_reads_new (
                    account_id INTEGER NOT NULL DEFAULT 1,
                    phone TEXT NOT NULL,
                    last_read_message_id INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (account_id, phone)
                );
                INSERT OR IGNORE INTO conversation_reads_new (
                    account_id, phone, last_read_message_id, updated_at
                )
                SELECT 1, phone, last_read_message_id, updated_at
                FROM conversation_reads;
                DROP TABLE conversation_reads;
                ALTER TABLE conversation_reads_new RENAME TO conversation_reads;
                """
            )
        rows = conn.execute(
            """
            SELECT id, body
            FROM messages
            WHERE reply_jid = '' AND body LIKE '{%'
            ORDER BY id DESC
            LIMIT 1000
            """
        ).fetchall()
        for row in rows:
            try:
                payload = json.loads(str(row["body"] or ""))
            except json.JSONDecodeError:
                continue
            if not isinstance(payload, dict):
                continue
            reply_jid = clean_reply_jid(
                str(payload.get("replyJid") or payload.get("remoteJid") or "")
            )
            if reply_jid:
                conn.execute(
                    "UPDATE messages SET reply_jid = ? WHERE id = ?",
                    (reply_jid, row["id"]),
                )
        accounts = rows_to_dicts(
            conn.execute(
                "SELECT id, created_at, updated_at FROM whatsapp_accounts WHERE status = 'active'"
            ).fetchall()
        )
        for account in accounts:
            account_id = int(account["id"])
            created_at = str(account.get("created_at") or now)
            updated_at = str(account.get("updated_at") or now)
            conn.execute(
                """
                INSERT OR IGNORE INTO internal_users (
                    account_id, name, role, status, created_at, updated_at
                )
                VALUES (?, 'Porteria principal', 'PORTERIA', 'active', ?, ?)
                """,
                (account_id, created_at, updated_at),
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO internal_users (
                    account_id, name, role, status, created_at, updated_at
                )
                VALUES (?, 'Administracion principal', 'ADMINISTRADOR', 'active', ?, ?)
                """,
                (account_id, created_at, updated_at),
            )


def remember_jid_alias(
    db_path: Path, reply_jid: str, phone: str, display_name: str = ""
) -> None:
    reply_jid = clean_reply_jid(reply_jid)
    phone = re.sub(r"\D+", "", phone or "")
    if not reply_jid or not phone:
        return
    now = utcnow()
    with connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO jid_aliases (reply_jid, phone, display_name, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(reply_jid) DO UPDATE SET
                phone = excluded.phone,
                display_name = COALESCE(NULLIF(excluded.display_name, ''), jid_aliases.display_name),
                updated_at = excluded.updated_at
            """,
            (reply_jid, phone, display_name.strip(), now),
        )


def resolve_phone_for_jid(db_path: Path, reply_jid: str) -> str:
    reply_jid = clean_reply_jid(reply_jid)
    if not reply_jid:
        return ""
    with connect(db_path) as conn:
        row = conn.execute(
            "SELECT phone FROM jid_aliases WHERE reply_jid = ? LIMIT 1",
            (reply_jid,),
        ).fetchone()
        if row:
            return str(row["phone"])
        row = conn.execute(
            """
            SELECT phone
            FROM messages
            WHERE reply_jid = ?
              AND phone <> ''
              AND phone <> REPLACE(REPLACE(reply_jid, '@lid', ''), '@s.whatsapp.net', '')
            ORDER BY id DESC
            LIMIT 1
            """,
            (reply_jid,),
        ).fetchone()
        return str(row["phone"]) if row else ""


def best_reply_jid_for_phone(db_path: Path, phone: str, account_id: int = 1) -> str:
    phone = re.sub(r"\D+", "", phone or "")
    if not phone:
        return ""
    with connect(db_path) as conn:
        row = conn.execute(
            """
            SELECT reply_jid
            FROM messages
            WHERE phone = ?
              AND account_id = ?
              AND reply_jid <> ''
            ORDER BY
              CASE
                WHEN direction = 'inbound' AND reply_jid LIKE '%@lid' THEN 0
                WHEN direction = 'inbound' THEN 1
                WHEN reply_jid LIKE '%@lid' THEN 2
                ELSE 3
              END,
              id DESC
            LIMIT 1
            """,
            (phone, account_id),
        ).fetchone()
        return str(row["reply_jid"]) if row else ""


def merge_jid_conversation(
    db_path: Path, reply_jid: str, canonical_phone: str, display_name: str = ""
) -> None:
    reply_jid = clean_reply_jid(reply_jid)
    canonical_phone = re.sub(r"\D+", "", canonical_phone or "")
    if not reply_jid or not canonical_phone:
        return
    remember_jid_alias(db_path, reply_jid, canonical_phone, display_name)
    jid_phone = phone_from_jid(reply_jid)
    with connect(db_path) as conn:
        conn.execute(
            """
            UPDATE messages
            SET phone = ?,
                reply_jid = CASE WHEN reply_jid = '' THEN ? ELSE reply_jid END
            WHERE phone <> ?
              AND (
                reply_jid = ?
                OR phone = ?
                OR body LIKE ?
              )
            """,
            (
                canonical_phone,
                reply_jid,
                canonical_phone,
                reply_jid,
                jid_phone,
                f'%"{reply_jid}"%',
            ),
        )
        if display_name.strip():
            existing = conn.execute(
                "SELECT id, name FROM contacts WHERE phone = ?",
                (canonical_phone,),
            ).fetchone()
            if existing and (
                str(existing["name"]) == canonical_phone
                or str(existing["name"] or "").isdigit()
            ):
                conn.execute(
                    "UPDATE contacts SET name = ?, updated_at = ? WHERE id = ?",
                    (display_name.strip(), utcnow(), existing["id"]),
                )


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return dict(row)


def rows_to_dicts(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
    return [dict(row) for row in rows]


def list_internal_users(
    db_path: Path, account_id: int | None = None, role: str = ""
) -> list[dict[str, Any]]:
    sql = """
        SELECT *
        FROM internal_users
        WHERE status = 'active'
    """
    params: list[Any] = []
    if account_id is not None:
        sql += " AND (account_id = ? OR account_id IS NULL)"
        params.append(account_id)
    if role:
        sql += " AND role = ?"
        params.append(role)
    sql += " ORDER BY COALESCE(account_id, 0), role, name"
    with connect(db_path) as conn:
        return rows_to_dicts(conn.execute(sql, tuple(params)).fetchall())


def find_resident_profile_by_phone(
    db_path: Path, account_id: int, phone: str
) -> dict[str, Any] | None:
    phone = re.sub(r"\D+", "", phone or "")
    if not phone:
        return None
    with connect(db_path) as conn:
        return row_to_dict(
            conn.execute(
                """
                SELECT *
                FROM resident_profiles
                WHERE account_id = ? AND phone = ?
                LIMIT 1
                """,
                (account_id, phone),
            ).fetchone()
        )


def upsert_resident_profile(
    db_path: Path,
    account_id: int,
    phone: str,
    full_name: str,
    tower: str,
    apartment: str,
    contact_id: int | None = None,
) -> int:
    phone = re.sub(r"\D+", "", phone or "")
    now = utcnow()
    with connect(db_path) as conn:
        existing = conn.execute(
            """
            SELECT id
            FROM resident_profiles
            WHERE account_id = ? AND phone = ?
            LIMIT 1
            """,
            (account_id, phone),
        ).fetchone()
        if existing:
            conn.execute(
                """
                UPDATE resident_profiles
                SET contact_id = COALESCE(?, contact_id),
                    full_name = ?,
                    tower = ?,
                    apartment = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    contact_id,
                    full_name.strip(),
                    tower.strip(),
                    apartment.strip(),
                    now,
                    existing["id"],
                ),
            )
            return int(existing["id"])
        cur = conn.execute(
            """
            INSERT INTO resident_profiles (
                account_id, contact_id, phone, full_name, tower, apartment, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                account_id,
                contact_id,
                phone,
                full_name.strip(),
                tower.strip(),
                apartment.strip(),
                now,
                now,
            ),
        )
        return int(cur.lastrowid)


def get_open_chat_session(
    db_path: Path, account_id: int, phone: str
) -> dict[str, Any] | None:
    phone = re.sub(r"\D+", "", phone or "")
    if not phone:
        return None
    with connect(db_path) as conn:
        return row_to_dict(
            conn.execute(
                """
                SELECT *
                FROM chat_sessions
                WHERE account_id = ?
                  AND phone = ?
                  AND state NOT IN ('CERRADO', 'ARCHIVADO')
                ORDER BY id DESC
                LIMIT 1
                """,
                (account_id, phone),
            ).fetchone()
        )


def get_chat_session(db_path: Path, session_id: int) -> dict[str, Any] | None:
    if not session_id:
        return None
    with connect(db_path) as conn:
        return row_to_dict(
            conn.execute(
                "SELECT * FROM chat_sessions WHERE id = ? LIMIT 1",
                (session_id,),
            ).fetchone()
        )


def create_chat_session(
    db_path: Path,
    account_id: int,
    phone: str,
    contact_id: int | None = None,
    resident_profile_id: int | None = None,
    area: str = "",
    state: str = "PENDIENTE_SELECCION",
    workflow_step: str = "awaiting_area",
) -> int:
    phone = re.sub(r"\D+", "", phone or "")
    now = utcnow()
    with connect(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO chat_sessions (
                account_id, phone, contact_id, resident_profile_id, area, state, workflow_step,
                created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                account_id,
                phone,
                contact_id,
                resident_profile_id,
                area,
                state,
                workflow_step,
                now,
            ),
        )
        return int(cur.lastrowid)


def update_chat_session(
    db_path: Path,
    session_id: int,
    *,
    contact_id: int | None = None,
    resident_profile_id: int | None = None,
    area: str | None = None,
    state: str | None = None,
    workflow_step: str | None = None,
    assigned_user_id: int | None = None,
    assigned_at: str | None = None,
    closed_at: str | None = None,
    duration_seconds: int | None = None,
    pending_name: str | None = None,
    pending_tower: str | None = None,
    pending_apartment: str | None = None,
) -> None:
    updates: list[str] = []
    params: list[Any] = []
    if contact_id is not None:
        updates.append("contact_id = ?")
        params.append(contact_id)
    if resident_profile_id is not None:
        updates.append("resident_profile_id = ?")
        params.append(resident_profile_id)
    if area is not None:
        updates.append("area = ?")
        params.append(area)
    if state is not None:
        updates.append("state = ?")
        params.append(state)
    if workflow_step is not None:
        updates.append("workflow_step = ?")
        params.append(workflow_step)
    if assigned_user_id is not None:
        updates.append("assigned_user_id = ?")
        params.append(assigned_user_id)
    if assigned_at is not None:
        updates.append("assigned_at = ?")
        params.append(assigned_at)
    if closed_at is not None:
        updates.append("closed_at = ?")
        params.append(closed_at)
    if duration_seconds is not None:
        updates.append("duration_seconds = ?")
        params.append(duration_seconds)
    if pending_name is not None:
        updates.append("pending_name = ?")
        params.append(pending_name)
    if pending_tower is not None:
        updates.append("pending_tower = ?")
        params.append(pending_tower)
    if pending_apartment is not None:
        updates.append("pending_apartment = ?")
        params.append(pending_apartment)
    if not updates:
        return
    params.append(session_id)
    with connect(db_path) as conn:
        conn.execute(
            f"UPDATE chat_sessions SET {', '.join(updates)} WHERE id = ?",
            tuple(params),
        )


def attach_message_to_session(db_path: Path, message_id: int, session_id: int) -> None:
    if not message_id or not session_id:
        return
    with connect(db_path) as conn:
        conn.execute(
            "UPDATE messages SET session_id = ? WHERE id = ?",
            (session_id, message_id),
        )


def list_chat_sessions(
    db_path: Path,
    account_id: int,
    area: str = "",
    include_closed: bool = False,
) -> list[dict[str, Any]]:
    sql = """
        SELECT
            chat_sessions.*,
            resident_profiles.full_name AS resident_name,
            resident_profiles.tower AS resident_tower,
            resident_profiles.apartment AS resident_apartment,
            contacts.name AS contact_name,
            internal_users.name AS assigned_user_name,
            latest.body AS last_body,
            latest.created_at AS last_message_at
        FROM chat_sessions
        LEFT JOIN resident_profiles ON resident_profiles.id = chat_sessions.resident_profile_id
        LEFT JOIN contacts ON contacts.id = chat_sessions.contact_id
        LEFT JOIN internal_users ON internal_users.id = chat_sessions.assigned_user_id
        LEFT JOIN messages AS latest ON latest.id = (
            SELECT m2.id
            FROM messages AS m2
            WHERE m2.session_id = chat_sessions.id
            ORDER BY m2.id DESC
            LIMIT 1
        )
        WHERE chat_sessions.account_id = ?
    """
    params: list[Any] = [account_id]
    if area:
        sql += " AND chat_sessions.area = ?"
        params.append(area)
    if not include_closed:
        sql += " AND chat_sessions.state NOT IN ('CERRADO', 'ARCHIVADO')"
    sql += " ORDER BY COALESCE(latest.created_at, chat_sessions.created_at) DESC, chat_sessions.id DESC"
    with connect(db_path) as conn:
        return rows_to_dicts(conn.execute(sql, tuple(params)).fetchall())


def list_chat_session_messages(
    db_path: Path, session_id: int, limit: int = 250
) -> list[dict[str, Any]]:
    with connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT
                messages.*,
                contacts.name AS contact_name
            FROM messages
            LEFT JOIN contacts ON contacts.id = messages.contact_id
            WHERE messages.session_id = ?
            ORDER BY messages.id DESC
            LIMIT ?
            """,
            (session_id, limit),
        ).fetchall()
    return list(reversed(rows_to_dicts(rows)))


def get_chat_session_last_message_at(db_path: Path, session_id: int) -> str:
    if not session_id:
        return ""
    with connect(db_path) as conn:
        row = conn.execute(
            """
            SELECT COALESCE(MAX(created_at), '') AS last_message_at
            FROM messages
            WHERE session_id = ?
            """,
            (session_id,),
        ).fetchone()
        return str(row["last_message_at"] or "") if row else ""


def create_operator_notification(
    db_path: Path, account_id: int, role: str, body: str, session_id: int | None = None
) -> int:
    with connect(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO operator_notifications (account_id, session_id, role, body, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (account_id, session_id, role, body, utcnow()),
        )
        return int(cur.lastrowid)


def list_operator_notifications(
    db_path: Path, account_id: int, role: str, limit: int = 20
) -> list[dict[str, Any]]:
    with connect(db_path) as conn:
        return rows_to_dicts(
            conn.execute(
                """
                SELECT *
                FROM operator_notifications
                WHERE account_id = ? AND role = ?
                ORDER BY created_at DESC, id DESC
                LIMIT ?
                """,
                (account_id, role, limit),
            ).fetchall()
        )


def list_whatsapp_accounts(db_path: Path) -> list[dict[str, Any]]:
    with connect(db_path) as conn:
        return rows_to_dicts(
            conn.execute(
                """
                SELECT *
                FROM whatsapp_accounts
                WHERE status = 'active'
                ORDER BY id ASC
                """
            ).fetchall()
        )


def default_whatsapp_account_id(db_path: Path) -> int:
    with connect(db_path) as conn:
        row = conn.execute(
            """
            SELECT id
            FROM whatsapp_accounts
            WHERE status = 'active'
            ORDER BY id ASC
            LIMIT 1
            """
        ).fetchone()
        return int(row["id"]) if row else 1


def get_whatsapp_account(db_path: Path, account_id: int) -> dict[str, Any] | None:
    with connect(db_path) as conn:
        return row_to_dict(
            conn.execute(
                "SELECT * FROM whatsapp_accounts WHERE id = ? AND status = 'active'",
                (account_id,),
            ).fetchone()
        )


def create_whatsapp_account(db_path: Path, name: str) -> int:
    now = utcnow()
    display = name.strip() or "Nuevo WhatsApp"
    with connect(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO whatsapp_accounts (name, phone, status, created_at, updated_at)
            VALUES (?, '', 'active', ?, ?)
            """,
            (display, now, now),
        )
        return int(cur.lastrowid)


def archive_whatsapp_account(db_path: Path, account_id: int) -> bool:
    if not account_id:
        return False
    now = utcnow()
    with connect(db_path) as conn:
        active_count = conn.execute(
            "SELECT COUNT(*) FROM whatsapp_accounts WHERE status = 'active'"
        ).fetchone()[0]
        if active_count <= 1:
            return False
        cur = conn.execute(
            """
            UPDATE whatsapp_accounts
            SET status = 'archived', updated_at = ?
            WHERE id = ? AND status = 'active'
            """,
            (now, account_id),
        )
        return cur.rowcount > 0


def ensure_whatsapp_account(db_path: Path, phone: str = "", name: str = "") -> int:
    phone = re.sub(r"\D+", "", phone or "")
    now = utcnow()
    with connect(db_path) as conn:
        if phone:
            row = conn.execute(
                "SELECT id FROM whatsapp_accounts WHERE phone = ? AND status = 'active'",
                (phone,),
            ).fetchone()
            if row:
                if name.strip():
                    conn.execute(
                        "UPDATE whatsapp_accounts SET name = ?, updated_at = ? WHERE id = ?",
                        (name.strip(), now, row["id"]),
                    )
                return int(row["id"])
            row = conn.execute(
                """
                SELECT id
                FROM whatsapp_accounts
                WHERE id = 1 AND status = 'active' AND phone = ''
                """
            ).fetchone()
            if row:
                conn.execute(
                    """
                    UPDATE whatsapp_accounts
                    SET name = ?, phone = ?, updated_at = ?
                    WHERE id = 1
                    """,
                    (name.strip() or f"WhatsApp {phone}", phone, now),
                )
                return int(row["id"])
        row = conn.execute(
            "SELECT id FROM whatsapp_accounts WHERE id = 1 AND status = 'active'"
        ).fetchone()
        if row and not phone:
            return int(row["id"])
        display = name.strip() or (f"WhatsApp {phone}" if phone else "WhatsApp principal")
        cur = conn.execute(
            """
            INSERT INTO whatsapp_accounts (name, phone, status, created_at, updated_at)
            VALUES (?, ?, 'active', ?, ?)
            """,
            (display, phone, now, now),
        )
        return int(cur.lastrowid)


def update_whatsapp_account_profile(
    db_path: Path, account_id: int, phone: str = "", name: str = ""
) -> None:
    phone = re.sub(r"\D+", "", phone or "")
    display = name.strip()
    if not account_id or (not phone and not display):
        return
    now = utcnow()
    updates: list[str] = []
    params: list[Any] = []
    if display:
        updates.append("name = ?")
        params.append(display)
    if phone:
        updates.append("phone = ?")
        params.append(phone)
    updates.append("updated_at = ?")
    params.append(now)
    params.append(account_id)
    with connect(db_path) as conn:
        conn.execute(
            f"UPDATE whatsapp_accounts SET {', '.join(updates)} WHERE id = ?",
            tuple(params),
        )


def update_whatsapp_account_bot(
    db_path: Path, account_id: int, enabled: bool, prompt: str
) -> None:
    now = utcnow()
    with connect(db_path) as conn:
        conn.execute(
            """
            UPDATE whatsapp_accounts
            SET bot_enabled = ?, bot_prompt = ?, updated_at = ?
            WHERE id = ? AND status = 'active'
            """,
            (1 if enabled else 0, prompt.strip(), now, account_id),
        )


def get_counts(db_path: Path) -> dict[str, int]:
    with connect(db_path) as conn:
        return {
            "contacts": conn.execute(
                "SELECT COUNT(*) FROM contacts WHERE status = 'active'"
            ).fetchone()[0],
            "opted_in": conn.execute(
                "SELECT COUNT(*) FROM contacts WHERE status = 'active' AND opt_in = 1"
            ).fetchone()[0],
            "campaigns": conn.execute("SELECT COUNT(*) FROM campaigns").fetchone()[0],
            "messages": conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0],
        }


def link_contact_account(db_path: Path, account_id: int, contact_id: int) -> None:
    if not account_id or not contact_id:
        return
    with connect(db_path) as conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO contact_accounts (account_id, contact_id, created_at)
            VALUES (?, ?, ?)
            """,
            (account_id, contact_id, utcnow()),
        )


def list_contacts(
    db_path: Path, limit: int | None = None, account_id: int = 1
) -> list[dict[str, Any]]:
    sql = """
        SELECT contacts.*
        FROM contacts
        JOIN contact_accounts ON contact_accounts.contact_id = contacts.id
        WHERE contacts.status = 'active'
          AND contact_accounts.account_id = ?
        ORDER BY contacts.updated_at DESC, contacts.id DESC
    """
    params: tuple[Any, ...] = (account_id,)
    if limit is not None:
        sql += " LIMIT ?"
        params = (account_id, limit)
    with connect(db_path) as conn:
        return rows_to_dicts(conn.execute(sql, params).fetchall())


def list_contacts_missing_profile_pics(
    db_path: Path, limit: int = 25
) -> list[dict[str, Any]]:
    with connect(db_path) as conn:
        return rows_to_dicts(
            conn.execute(
                """
                SELECT
                    contacts.id,
                    contacts.phone,
                    contacts.name,
                    (
                        SELECT messages.reply_jid
                        FROM messages
                        WHERE messages.phone = contacts.phone
                          AND messages.reply_jid <> ''
                        ORDER BY messages.id DESC
                        LIMIT 1
                    ) AS reply_jid
                FROM contacts
                WHERE contacts.status = 'active'
                  AND contacts.profile_pic_url = ''
                ORDER BY contacts.updated_at DESC, contacts.id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        )


def update_contact_profile_pic(db_path: Path, contact_id: int, profile_pic_url: str) -> None:
    if not contact_id or not profile_pic_url.strip():
        return
    with connect(db_path) as conn:
        conn.execute(
            """
            UPDATE contacts
            SET profile_pic_url = ?, updated_at = ?
            WHERE id = ?
            """,
            (profile_pic_url.strip(), utcnow(), contact_id),
        )


def eligible_contacts(db_path: Path, limit: int, account_id: int = 1) -> list[dict[str, Any]]:
    with connect(db_path) as conn:
        return rows_to_dicts(
            conn.execute(
                """
                SELECT contacts.*
                FROM contacts
                JOIN contact_accounts ON contact_accounts.contact_id = contacts.id
                WHERE contacts.status = 'active'
                  AND contacts.opt_in = 1
                  AND contact_accounts.account_id = ?
                ORDER BY contacts.updated_at DESC, contacts.id DESC
                LIMIT ?
                """,
                (account_id, limit),
            ).fetchall()
        )


def save_contact(
    db_path: Path, name: str, phone: str, tag: str, opt_in: bool, account_id: int = 1
) -> int:
    now = utcnow()
    with connect(db_path) as conn:
        existing = conn.execute(
            "SELECT id FROM contacts WHERE phone = ?", (phone,)
        ).fetchone()
        if existing:
            conn.execute(
                """
                UPDATE contacts
                SET name = ?, tag = ?, opt_in = ?, status = 'active', updated_at = ?
                WHERE id = ?
                """,
                (name, tag, int(opt_in), now, existing["id"]),
            )
            contact_id = int(existing["id"])
            conn.execute(
                """
                INSERT OR IGNORE INTO contact_accounts (account_id, contact_id, created_at)
                VALUES (?, ?, ?)
                """,
                (account_id, contact_id, now),
            )
            return contact_id

        cur = conn.execute(
            """
            INSERT INTO contacts (name, phone, tag, opt_in, status, created_at, updated_at)
            VALUES (?, ?, ?, ?, 'active', ?, ?)
            """,
            (name, phone, tag, int(opt_in), now, now),
        )
        contact_id = int(cur.lastrowid)
        conn.execute(
            """
            INSERT OR IGNORE INTO contact_accounts (account_id, contact_id, created_at)
            VALUES (?, ?, ?)
            """,
            (account_id, contact_id, now),
        )
        return contact_id


def archive_contact(db_path: Path, contact_id: int, account_id: int = 1) -> None:
    with connect(db_path) as conn:
        conn.execute(
            "DELETE FROM contact_accounts WHERE account_id = ? AND contact_id = ?",
            (account_id, contact_id),
        )
        remaining = conn.execute(
            "SELECT COUNT(*) FROM contact_accounts WHERE contact_id = ?",
            (contact_id,),
        ).fetchone()[0]
        if remaining == 0:
            conn.execute(
                "UPDATE contacts SET status = 'archived', updated_at = ? WHERE id = ?",
                (utcnow(), contact_id),
            )


def list_campaigns(
    db_path: Path, limit: int | None = None, account_id: int | None = None
) -> list[dict[str, Any]]:
    sql = "SELECT * FROM campaigns"
    params: tuple[Any, ...] = ()
    if account_id is not None:
        sql += " WHERE account_id = ?"
        params = (account_id,)
    sql += " ORDER BY created_at DESC, id DESC"
    if limit is not None:
        sql += " LIMIT ?"
        params = (*params, limit)
    with connect(db_path) as conn:
        return rows_to_dicts(conn.execute(sql, params).fetchall())


def get_campaign(db_path: Path, campaign_id: int) -> dict[str, Any] | None:
    with connect(db_path) as conn:
        return row_to_dict(
            conn.execute("SELECT * FROM campaigns WHERE id = ?", (campaign_id,)).fetchone()
        )


def create_campaign(
    db_path: Path,
    account_id: int,
    name: str,
    campaign_type: str,
    message: str,
    template_name: str,
    template_language: str,
) -> int:
    now = utcnow()
    with connect(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO campaigns (
                account_id, name, campaign_type, message, template_name, template_language,
                status, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, 'draft', ?)
            """,
            (account_id, name, campaign_type, message, template_name, template_language, now),
        )
        return int(cur.lastrowid)


def mark_campaign_sent(db_path: Path, campaign_id: int, status: str) -> None:
    with connect(db_path) as conn:
        conn.execute(
            """
            UPDATE campaigns
            SET status = ?, last_sent_at = ?
            WHERE id = ?
            """,
            (status, utcnow(), campaign_id),
        )


def create_message(
    db_path: Path,
    direction: str,
    phone: str,
    body: str,
    status: str,
    account_id: int = 1,
    campaign_id: int | None = None,
    contact_id: int | None = None,
    provider_id: str = "",
    error: str = "",
    reply_jid: str = "",
    session_id: int | None = None,
) -> int:
    with connect(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO messages (
                campaign_id, contact_id, account_id, session_id, direction, phone, body, status,
                provider_id, error, reply_jid, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                campaign_id,
                contact_id,
                account_id,
                session_id,
                direction,
                phone,
                body,
                status,
                provider_id,
                error,
                reply_jid,
                utcnow(),
            ),
        )
        return int(cur.lastrowid)


def upsert_contact_from_message(
    db_path: Path,
    phone: str,
    name: str = "",
    profile_pic_url: str = "",
    account_id: int = 1,
) -> int | None:
    if not phone:
        return None
    now = utcnow()
    display_name = name.strip() or phone
    with connect(db_path) as conn:
        existing = conn.execute(
            "SELECT id, name FROM contacts WHERE phone = ?", (phone,)
        ).fetchone()
        if existing:
            updates: list[str] = []
            params: list[Any] = []
            if name.strip() and (
                existing["name"] == phone or str(existing["name"] or "").isdigit()
            ):
                updates.append("name = ?")
                params.append(display_name)
            if profile_pic_url.strip():
                updates.append("profile_pic_url = ?")
                params.append(profile_pic_url.strip())
            if updates:
                updates.append("updated_at = ?")
                params.append(now)
                params.append(existing["id"])
                conn.execute(
                    f"UPDATE contacts SET {', '.join(updates)} WHERE id = ?",
                    tuple(params),
                )
            contact_id = int(existing["id"])
            conn.execute(
                """
                INSERT OR IGNORE INTO contact_accounts (account_id, contact_id, created_at)
                VALUES (?, ?, ?)
                """,
                (account_id, contact_id, now),
            )
            return contact_id

        cur = conn.execute(
            """
            INSERT INTO contacts (
                name, phone, profile_pic_url, tag, opt_in, status, created_at, updated_at
            )
            VALUES (?, ?, ?, 'whatsapp', 1, 'active', ?, ?)
            """,
            (display_name, phone, profile_pic_url.strip(), now, now),
        )
        contact_id = int(cur.lastrowid)
        conn.execute(
            """
            INSERT OR IGNORE INTO contact_accounts (account_id, contact_id, created_at)
            VALUES (?, ?, ?)
            """,
            (account_id, contact_id, now),
        )
        return contact_id


def find_message_by_provider(db_path: Path, provider_id: str) -> dict[str, Any] | None:
    if not provider_id:
        return None
    with connect(db_path) as conn:
        return row_to_dict(
            conn.execute(
                "SELECT * FROM messages WHERE provider_id = ? LIMIT 1",
                (provider_id,),
            ).fetchone()
        )


def update_message_identity(
    db_path: Path,
    provider_id: str,
    phone: str,
    reply_jid: str = "",
    contact_id: int | None = None,
    body: str = "",
) -> None:
    if not provider_id or not phone:
        return
    with connect(db_path) as conn:
        conn.execute(
            """
            UPDATE messages
            SET phone = ?,
                reply_jid = CASE WHEN ? <> '' THEN ? ELSE reply_jid END,
                contact_id = COALESCE(?, contact_id),
                body = CASE WHEN ? <> '' THEN ? ELSE body END
            WHERE provider_id = ?
            """,
            (phone, reply_jid, reply_jid, contact_id, body, body, provider_id),
        )


def list_messages(db_path: Path, limit: int = 100) -> list[dict[str, Any]]:
    with connect(db_path) as conn:
        return rows_to_dicts(
            conn.execute(
                """
                SELECT
                    messages.*,
                    contacts.name AS contact_name,
                    contacts.profile_pic_url AS contact_profile_pic_url,
                    campaigns.name AS campaign_name
                FROM messages
                LEFT JOIN contacts ON contacts.id = messages.contact_id
                LEFT JOIN campaigns ON campaigns.id = messages.campaign_id
                ORDER BY messages.created_at DESC, messages.id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        )


def list_inbox(db_path: Path, limit: int = 100) -> list[dict[str, Any]]:
    with connect(db_path) as conn:
        return rows_to_dicts(
            conn.execute(
                """
                SELECT
                    messages.*,
                    contacts.name AS contact_name,
                    contacts.profile_pic_url AS contact_profile_pic_url,
                    contacts.tag AS contact_tag
                FROM messages
                LEFT JOIN contacts ON contacts.id = messages.contact_id
                WHERE messages.direction = 'inbound'
                ORDER BY messages.created_at DESC, messages.id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        )


def list_conversations(
    db_path: Path, limit: int = 100, account_id: int = 1
) -> list[dict[str, Any]]:
    with connect(db_path) as conn:
        return rows_to_dicts(
            conn.execute(
                """
                WITH latest AS (
                    SELECT phone, MAX(id) AS last_id
                    FROM messages
                    WHERE account_id = ?
                    GROUP BY phone
                ),
                unread AS (
                    SELECT messages.phone AS phone, COUNT(*) AS inbound_count
                    FROM messages
                    LEFT JOIN conversation_reads
                      ON conversation_reads.account_id = messages.account_id
                     AND conversation_reads.phone = messages.phone
                    WHERE direction = 'inbound'
                      AND messages.account_id = ?
                      AND messages.id > COALESCE(conversation_reads.last_read_message_id, 0)
                    GROUP BY messages.phone
                )
                SELECT
                    messages.phone,
                    messages.body AS last_body,
                    messages.direction AS last_direction,
                    messages.created_at AS last_at,
                    messages.status AS last_status,
                    (
                        SELECT m2.reply_jid
                        FROM messages AS m2
                        WHERE m2.phone = messages.phone AND m2.reply_jid <> ''
                        ORDER BY
                          CASE
                            WHEN m2.direction = 'inbound' AND m2.reply_jid LIKE '%@lid' THEN 0
                            WHEN m2.direction = 'inbound' THEN 1
                            WHEN m2.reply_jid LIKE '%@lid' THEN 2
                            ELSE 3
                          END,
                          m2.id DESC
                        LIMIT 1
                    ) AS reply_jid,
                    contacts.name AS contact_name,
                    contacts.profile_pic_url AS contact_profile_pic_url,
                    contacts.tag AS contact_tag,
                    COALESCE(unread.inbound_count, 0) AS inbound_count
                FROM latest
                JOIN messages ON messages.id = latest.last_id
                LEFT JOIN contacts ON contacts.phone = messages.phone
                LEFT JOIN unread ON unread.phone = messages.phone
                ORDER BY messages.created_at DESC, messages.id DESC
                LIMIT ?
                """,
                (account_id, account_id, limit),
            ).fetchall()
        )


def list_conversation_messages(
    db_path: Path, phone: str, limit: int = 200, account_id: int = 1
) -> list[dict[str, Any]]:
    with connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT
                messages.*,
                contacts.name AS contact_name,
                contacts.profile_pic_url AS contact_profile_pic_url,
                campaigns.name AS campaign_name
            FROM messages
            LEFT JOIN contacts ON contacts.id = messages.contact_id
            LEFT JOIN campaigns ON campaigns.id = messages.campaign_id
            WHERE messages.phone = ?
              AND messages.account_id = ?
            ORDER BY messages.created_at DESC, messages.id DESC
            LIMIT ?
            """,
            (phone, account_id, limit),
        ).fetchall()
    return list(reversed(rows_to_dicts(rows)))


def delete_conversation(db_path: Path, phone: str, account_id: int = 1) -> int:
    phone = re.sub(r"\D+", "", phone or "")
    if not phone:
        return 0
    with connect(db_path) as conn:
        cur = conn.execute(
            "DELETE FROM messages WHERE phone = ? AND account_id = ?",
            (phone, account_id),
        )
        conn.execute(
            "DELETE FROM conversation_reads WHERE phone = ? AND account_id = ?",
            (phone, account_id),
        )
        return int(cur.rowcount)


def mark_conversation_read(db_path: Path, phone: str, account_id: int = 1) -> None:
    phone = re.sub(r"\D+", "", phone or "")
    if not phone:
        return
    with connect(db_path) as conn:
        row = conn.execute(
            "SELECT COALESCE(MAX(id), 0) AS max_id FROM messages WHERE phone = ? AND account_id = ?",
            (phone, account_id),
        ).fetchone()
        last_id = int(row["max_id"] or 0)
        conn.execute(
            """
            INSERT INTO conversation_reads (account_id, phone, last_read_message_id, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(account_id, phone) DO UPDATE SET
                last_read_message_id = excluded.last_read_message_id,
                updated_at = excluded.updated_at
            """,
            (account_id, phone, last_id, utcnow()),
        )


def record_webhook_event(db_path: Path, event_type: str, payload: dict[str, Any]) -> int:
    with connect(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO webhook_events (event_type, payload, created_at)
            VALUES (?, ?, ?)
            """,
            (event_type, json.dumps(payload, ensure_ascii=False), utcnow()),
        )
        return int(cur.lastrowid)


def update_message_status(db_path: Path, provider_id: str, status: str) -> None:
    if not provider_id:
        return
    with connect(db_path) as conn:
        conn.execute(
            "UPDATE messages SET status = ? WHERE provider_id = ?",
            (status, provider_id),
        )
