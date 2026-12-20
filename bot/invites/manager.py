"""Anti-exploit Discord invite tracker and Invite Points ledger."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import discord

from bot.config import Config
from bot.logger import BotLogger


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso_now() -> str:
    return _utc_now().isoformat()


def _parse_utc(ts: str) -> datetime:
    dt = datetime.fromisoformat(ts)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _format_wait(seconds: int) -> str:
    total_mins = max(1, (max(0, seconds) + 59) // 60)
    hours, mins = divmod(total_mins, 60)
    if hours > 0 and mins > 0:
        return f"{hours}h {mins}m"
    if hours > 0:
        return f"{hours}h"
    return f"{mins}m"


class ClaimCooldownError(ValueError):
    """Raised when a user tries to redeem while their claim cooldown is active."""

    def __init__(self, message: str, ends_at: str, remaining_seconds: int):
        super().__init__(message)
        self.ends_at = ends_at
        self.remaining_seconds = remaining_seconds


class InviteManager:
    """Tracks Discord guild invites in SQLite with alt/rejoin/leave protections."""

    def __init__(
        self,
        db_path: Optional[str] = None,
        min_account_age_days: Optional[int] = None,
        min_stay_hours: Optional[int] = None,
        claim_cooldown_hours: Optional[int] = None,
    ):
        self.db_path = db_path or Config.INVITES_DB_PATH or os.path.join("data", "invites.db")
        self.min_account_age_days = (
            min_account_age_days
            if min_account_age_days is not None
            else (Config.INVITE_MIN_ACCOUNT_AGE_DAYS or 14)
        )
        self.min_stay_hours = (
            max(0, int(min_stay_hours))
            if min_stay_hours is not None
            else max(0, int(getattr(Config, "INVITE_MIN_STAY_HOURS", 24)))
        )
        self.claim_cooldown_hours = (
            max(0, int(claim_cooldown_hours))
            if claim_cooldown_hours is not None
            else max(0, int(getattr(Config, "INVITE_CLAIM_COOLDOWN_HOURS", 24)))
        )
        parent = os.path.dirname(self.db_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._lock = threading.RLock()
        self._invite_cache: dict[str, tuple[int, Optional[int]]] = {}
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=15.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("PRAGMA journal_mode=WAL;")
                conn.execute("PRAGMA foreign_keys=ON;")
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS inviter_stats (
                        guild_id TEXT NOT NULL,
                        user_id TEXT NOT NULL,
                        bonus_points INTEGER NOT NULL DEFAULT 0,
                        fake_blocked INTEGER NOT NULL DEFAULT 0,
                        rejoin_blocked INTEGER NOT NULL DEFAULT 0,
                        reset_count INTEGER NOT NULL DEFAULT 0,
                        cooldown_reset_at TEXT,
                        updated_at TEXT NOT NULL,
                        PRIMARY KEY (guild_id, user_id)
                    );
                    """
                )
                stat_cols = {
                    r["name"] for r in conn.execute("PRAGMA table_info(inviter_stats);").fetchall()
                }
                if "cooldown_reset_at" not in stat_cols:
                    conn.execute("ALTER TABLE inviter_stats ADD COLUMN cooldown_reset_at TEXT;")
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS invited_members (
                        guild_id TEXT NOT NULL,
                        member_id TEXT NOT NULL,
                        inviter_id TEXT NOT NULL,
                        invite_code TEXT,
                        status TEXT NOT NULL,
                        credit_state TEXT NOT NULL,
                        joined_at TEXT NOT NULL,
                        left_at TEXT,
                        account_created_at TEXT,
                        PRIMARY KEY (guild_id, member_id)
                    );
                    """
                )
                conn.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_invited_members_inviter
                    ON invited_members (guild_id, inviter_id, credit_state, joined_at);
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS reward_claims (
                        id TEXT PRIMARY KEY,
                        guild_id TEXT NOT NULL,
                        discord_id TEXT NOT NULL,
                        product_id TEXT NOT NULL,
                        product_slug TEXT NOT NULL,
                        product_title TEXT NOT NULL,
                        points_spent INTEGER NOT NULL,
                        order_number TEXT,
                        license_key TEXT,
                        source TEXT NOT NULL,
                        status TEXT NOT NULL,
                        spent_member_ids TEXT NOT NULL DEFAULT '[]',
                        spent_bonus INTEGER NOT NULL DEFAULT 0,
                        created_at TEXT NOT NULL
                    );
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS invite_audit_logs (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        guild_id TEXT NOT NULL,
                        actor_id TEXT NOT NULL,
                        target_id TEXT NOT NULL,
                        action TEXT NOT NULL,
                        delta INTEGER NOT NULL DEFAULT 0,
                        reason TEXT,
                        created_at TEXT NOT NULL
                    );
                    """
                )
            finally:
                conn.close()

    async def refresh_cache(self, guild: discord.Guild) -> int:
        try:
            invites = await guild.invites()
        except Exception as exc:
            BotLogger.warn(f"Failed to cache guild invites: {exc}", False)
            return 0
        new_cache: dict[str, tuple[int, Optional[int]]] = {}
        for inv in invites:
            inviter_id = inv.inviter.id if inv.inviter else None
            new_cache[inv.code] = (int(inv.uses or 0), inviter_id)
        with self._lock:
            self._invite_cache = new_cache
        return len(new_cache)

    def on_invite_create(self, invite: discord.Invite) -> None:
        inviter_id = invite.inviter.id if invite.inviter else None
        with self._lock:
            self._invite_cache[invite.code] = (int(invite.uses or 0), inviter_id)

    def on_invite_delete(self, invite: discord.Invite) -> None:
        with self._lock:
            self._invite_cache.pop(invite.code, None)

    def _ensure_inviter_row(self, conn: sqlite3.Connection, guild_id: str, user_id: str) -> None:
        conn.execute(
            """
            INSERT INTO inviter_stats (guild_id, user_id, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(guild_id, user_id) DO NOTHING;
            """,
            (guild_id, user_id, _iso_now()),
        )

    def _log_audit(
        self,
        conn: sqlite3.Connection,
        guild_id: str,
        actor_id: str,
        target_id: str,
        action: str,
        delta: int = 0,
        reason: Optional[str] = None,
    ) -> None:
        conn.execute(
            """
            INSERT INTO invite_audit_logs (guild_id, actor_id, target_id, action, delta, reason, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?);
            """,
            (guild_id, actor_id, target_id, action, delta, reason, _iso_now()),
        )

    def record_join_event(
        self,
        *,
        guild_id: int,
        member_id: int,
        member_created_at: datetime,
        inviter_id: Optional[int],
        invite_code: Optional[str],
        joined_at: Optional[datetime] = None,
    ) -> dict[str, Any]:
        g_id = str(guild_id)
        m_id = str(member_id)
        now = joined_at or _utc_now()
        created = (
            member_created_at
            if member_created_at.tzinfo is not None
            else member_created_at.replace(tzinfo=timezone.utc)
        )
        age_days = max(0.0, (now - created).total_seconds() / 86400.0)

        if inviter_id is None:
            return {"outcome": "unknown", "age_days": age_days}

        inv_id = str(inviter_id)
        if inv_id == m_id:
            with self._lock:
                conn = self._connect()
                try:
                    conn.execute("BEGIN IMMEDIATE;")
                    self._ensure_inviter_row(conn, g_id, inv_id)
                    self._log_audit(conn, g_id, m_id, inv_id, "blocked_self", 0, invite_code)
                    conn.execute("COMMIT;")
                except Exception:
                    conn.execute("ROLLBACK;")
                    raise
                finally:
                    conn.close()
            return {"outcome": "self", "inviter_id": inv_id, "invite_code": invite_code, "age_days": age_days}

        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE;")
                self._ensure_inviter_row(conn, g_id, inv_id)
                existing = conn.execute(
                    "SELECT status, credit_state, inviter_id FROM invited_members WHERE guild_id = ? AND member_id = ?;",
                    (g_id, m_id),
                ).fetchone()

                if existing is not None:
                    conn.execute(
                        "UPDATE inviter_stats SET rejoin_blocked = rejoin_blocked + 1, updated_at = ? WHERE guild_id = ? AND user_id = ?;",
                        (_iso_now(), g_id, inv_id),
                    )
                    self._log_audit(conn, g_id, m_id, inv_id, "blocked_rejoin", 0, invite_code)
                    conn.execute("COMMIT;")
                    balance = self.get_user_summary(guild_id, int(inv_id))
                    return {
                        "outcome": "rejoin",
                        "inviter_id": inv_id,
                        "invite_code": invite_code,
                        "age_days": age_days,
                        "balance": balance,
                    }

                if age_days < self.min_account_age_days:
                    conn.execute(
                        """
                        INSERT INTO invited_members (
                            guild_id, member_id, inviter_id, invite_code, status, credit_state, joined_at, account_created_at
                        ) VALUES (?, ?, ?, ?, 'fake', 'fake', ?, ?);
                        """,
                        (g_id, m_id, inv_id, invite_code, now.isoformat(), created.isoformat()),
                    )
                    conn.execute(
                        "UPDATE inviter_stats SET fake_blocked = fake_blocked + 1, updated_at = ? WHERE guild_id = ? AND user_id = ?;",
                        (_iso_now(), g_id, inv_id),
                    )
                    self._log_audit(
                        conn,
                        g_id,
                        m_id,
                        inv_id,
                        "blocked_fake",
                        0,
                        f"Account age {age_days:.1f}d < {self.min_account_age_days}d",
                    )
                    conn.execute("COMMIT;")
                    balance = self.get_user_summary(guild_id, int(inv_id))
                    return {
                        "outcome": "fake",
                        "inviter_id": inv_id,
                        "invite_code": invite_code,
                        "age_days": age_days,
                        "balance": balance,
                    }

                conn.execute(
                    """
                    INSERT INTO invited_members (
                        guild_id, member_id, inviter_id, invite_code, status, credit_state, joined_at, account_created_at
                    ) VALUES (?, ?, ?, ?, 'valid', 'available', ?, ?);
                    """,
                    (g_id, m_id, inv_id, invite_code, now.isoformat(), created.isoformat()),
                )
                self._log_audit(conn, g_id, m_id, inv_id, "invite_valid", 1, invite_code)
                conn.execute("COMMIT;")
            except Exception:
                conn.execute("ROLLBACK;")
                raise
            finally:
                conn.close()

        balance = self.get_user_summary(guild_id, int(inv_id))
        return {
            "outcome": "valid",
            "inviter_id": inv_id,
            "invite_code": invite_code,
            "age_days": age_days,
            "balance": balance,
        }

    async def handle_member_join(self, member: discord.Member) -> dict[str, Any]:
        if member.bot:
            return {"outcome": "bot"}

        guild = member.guild
        matched_code: Optional[str] = None
        matched_inviter_id: Optional[int] = None

        try:
            invites = await guild.invites()
            with self._lock:
                old_cache = dict(self._invite_cache)
                new_cache: dict[str, tuple[int, Optional[int]]] = {}
                for inv in invites:
                    inviter_id = inv.inviter.id if inv.inviter else None
                    uses = int(inv.uses or 0)
                    new_cache[inv.code] = (uses, inviter_id)
                    old_entry = old_cache.get(inv.code)
                    old_uses = old_entry[0] if old_entry else 0
                    if uses > old_uses and matched_code is None:
                        matched_code = inv.code
                        matched_inviter_id = inviter_id
                self._invite_cache = new_cache
        except Exception as exc:
            BotLogger.warn(f"Invite diff check failed on member join {member.id}: {exc}", False)

        return self.record_join_event(
            guild_id=guild.id,
            member_id=member.id,
            member_created_at=member.created_at,
            inviter_id=matched_inviter_id,
            invite_code=matched_code,
        )

    def record_leave_event(
        self,
        *,
        guild_id: int,
        member_id: int,
        left_at: Optional[datetime] = None,
    ) -> Optional[dict[str, Any]]:
        g_id = str(guild_id)
        m_id = str(member_id)
        now = left_at or _utc_now()

        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE;")
                row = conn.execute(
                    "SELECT inviter_id, status, credit_state, joined_at FROM invited_members WHERE guild_id = ? AND member_id = ?;",
                    (g_id, m_id),
                ).fetchone()
                if not row:
                    conn.execute("COMMIT;")
                    return None

                inv_id = row["inviter_id"]
                credit_state = row["credit_state"]
                was_available = credit_state == "available"
                early_leave_after_spend = False

                try:
                    joined_dt = datetime.fromisoformat(row["joined_at"])
                    if joined_dt.tzinfo is None:
                        joined_dt = joined_dt.replace(tzinfo=timezone.utc)
                    hours_stayed = max(0.0, (now - joined_dt).total_seconds() / 3600.0)
                except Exception:
                    hours_stayed = 999.0

                if was_available:
                    conn.execute(
                        "UPDATE invited_members SET credit_state = 'left', left_at = ? WHERE guild_id = ? AND member_id = ?;",
                        (now.isoformat(), g_id, m_id),
                    )
                    self._log_audit(conn, g_id, m_id, inv_id, "invite_left_unspent", -1, None)
                else:
                    conn.execute(
                        "UPDATE invited_members SET left_at = COALESCE(left_at, ?) WHERE guild_id = ? AND member_id = ?;",
                        (now.isoformat(), g_id, m_id),
                    )
                    if credit_state == "spent" and hours_stayed < 24.0:
                        early_leave_after_spend = True
                        self._log_audit(
                            conn,
                            g_id,
                            m_id,
                            inv_id,
                            "early_leave_after_spend",
                            0,
                            f"Left {hours_stayed:.1f}h after join",
                        )

                conn.execute("COMMIT;")
            except Exception:
                conn.execute("ROLLBACK;")
                raise
            finally:
                conn.close()

        return {
            "inviter_id": inv_id,
            "was_available": was_available,
            "early_leave_after_spend": early_leave_after_spend,
            "hours_stayed": hours_stayed,
            "balance": self.get_user_summary(guild_id, int(inv_id)),
        }

    def _split_matured_rows(
        self, avail_rows: list[sqlite3.Row], now: datetime
    ) -> tuple[list[sqlite3.Row], list[datetime]]:
        if self.min_stay_hours <= 0:
            return list(avail_rows), []
        cutoff = now - timedelta(hours=self.min_stay_hours)
        matured: list[sqlite3.Row] = []
        pending_unlocks: list[datetime] = []
        for row in avail_rows:
            try:
                joined_dt = _parse_utc(row["joined_at"])
            except Exception:
                matured.append(row)
                continue
            if joined_dt <= cutoff:
                matured.append(row)
            else:
                pending_unlocks.append(joined_dt + timedelta(hours=self.min_stay_hours))
        return matured, pending_unlocks

    def _get_active_claim_cooldown_end(
        self,
        conn: sqlite3.Connection,
        g_id: str,
        u_id: str,
        cooldown_reset_at: Optional[str],
        now: datetime,
    ) -> Optional[datetime]:
        if self.claim_cooldown_hours <= 0:
            return None
        row = conn.execute(
            """
            SELECT created_at FROM reward_claims
            WHERE guild_id = ? AND discord_id = ? AND status IN ('completed', 'pending')
            ORDER BY created_at DESC LIMIT 1;
            """,
            (g_id, u_id),
        ).fetchone()
        if not row or not row["created_at"]:
            return None
        try:
            last_claim_dt = _parse_utc(row["created_at"])
            if cooldown_reset_at and _parse_utc(cooldown_reset_at) >= last_claim_dt:
                return None
        except Exception:
            return None
        unlock_dt = last_claim_dt + timedelta(hours=self.claim_cooldown_hours)
        return unlock_dt if unlock_dt > now else None

    def get_user_summary(self, guild_id: int, user_id: int) -> dict[str, Any]:
        g_id = str(guild_id)
        u_id = str(user_id)
        now = _utc_now()
        with self._lock:
            conn = self._connect()
            try:
                stats_row = conn.execute(
                    "SELECT bonus_points, fake_blocked, rejoin_blocked, reset_count, cooldown_reset_at FROM inviter_stats WHERE guild_id = ? AND user_id = ?;",
                    (g_id, u_id),
                ).fetchone()
                avail_rows = conn.execute(
                    """
                    SELECT member_id, joined_at
                    FROM invited_members
                    WHERE guild_id = ? AND inviter_id = ? AND credit_state = 'available'
                    ORDER BY joined_at ASC;
                    """,
                    (g_id, u_id),
                ).fetchall()
                counts_row = conn.execute(
                    """
                    SELECT
                        COALESCE(SUM(CASE WHEN status = 'valid' THEN 1 ELSE 0 END), 0) AS total_valid,
                        COALESCE(SUM(CASE WHEN status = 'valid' AND credit_state = 'left' THEN 1 ELSE 0 END), 0) AS left_count,
                        COALESCE(SUM(CASE WHEN status = 'fake' THEN 1 ELSE 0 END), 0) AS fake_rows
                    FROM invited_members
                    WHERE guild_id = ? AND inviter_id = ?;
                    """,
                    (g_id, u_id),
                ).fetchone()
                claims_row = conn.execute(
                    """
                    SELECT COALESCE(SUM(points_spent), 0) AS total_spent
                    FROM reward_claims
                    WHERE guild_id = ? AND discord_id = ? AND status IN ('completed', 'pending');
                    """,
                    (g_id, u_id),
                ).fetchone()
                recent_claims = conn.execute(
                    """
                    SELECT product_slug, product_title, points_spent, order_number, license_key, source, status, created_at
                    FROM reward_claims
                    WHERE guild_id = ? AND discord_id = ? AND status = 'completed'
                    ORDER BY created_at DESC LIMIT 5;
                    """,
                    (g_id, u_id),
                ).fetchall()
                cooldown_end = self._get_active_claim_cooldown_end(
                    conn,
                    g_id,
                    u_id,
                    stats_row["cooldown_reset_at"] if stats_row else None,
                    now,
                )
            finally:
                conn.close()

        bonus_points = int(stats_row["bonus_points"]) if stats_row else 0
        fake_blocked = int(stats_row["fake_blocked"]) if stats_row else int(counts_row["fake_rows"] or 0)
        rejoin_blocked = int(stats_row["rejoin_blocked"]) if stats_row else 0
        reset_count = int(stats_row["reset_count"]) if stats_row else 0

        matured_rows, pending_unlocks = self._split_matured_rows(avail_rows, now)
        verified_invites = int(counts_row["total_valid"] or 0)
        active_available = len(matured_rows)
        pending_points = len(pending_unlocks)
        next_unlock_at = min(pending_unlocks).isoformat() if pending_unlocks else None
        left_invites = int(counts_row["left_count"] or 0)
        spent_points = int(claims_row["total_spent"] or 0)
        available_points = max(0, active_available + bonus_points)

        return {
            "discordId": u_id,
            "linkedToGuild": True,
            "availablePoints": available_points,
            "pendingPoints": pending_points,
            "nextUnlockAt": next_unlock_at,
            "claimCooldownEndsAt": cooldown_end.isoformat() if cooldown_end else None,
            "minStayHours": self.min_stay_hours,
            "claimCooldownHours": self.claim_cooldown_hours,
            "verifiedInvites": verified_invites,
            "activeUnspentJoins": active_available,
            "leftInvites": left_invites,
            "fakeBlocked": fake_blocked,
            "rejoinBlocked": rejoin_blocked,
            "spentPoints": spent_points,
            "bonusPoints": bonus_points,
            "resetCount": reset_count,
            "recentClaims": [
                {
                    "productSlug": r["product_slug"],
                    "productTitle": r["product_title"],
                    "pointsSpent": int(r["points_spent"]),
                    "orderNumber": r["order_number"] or "",
                    "licenseKey": r["license_key"] or "",
                    "source": r["source"],
                    "createdAt": r["created_at"],
                }
                for r in recent_claims
            ],
        }

    def spend_points(
        self,
        *,
        guild_id: int,
        discord_id: int,
        points: int,
        product_id: str,
        product_slug: str,
        product_title: str,
        source: str = "discord",
    ) -> dict[str, Any]:
        if points <= 0:
            raise ValueError("Points cost must be positive.")

        g_id = str(guild_id)
        u_id = str(discord_id)
        claim_id = str(uuid.uuid4())
        now = _utc_now()

        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE;")
                self._ensure_inviter_row(conn, g_id, u_id)

                stats_row = conn.execute(
                    "SELECT bonus_points, cooldown_reset_at FROM inviter_stats WHERE guild_id = ? AND user_id = ?;",
                    (g_id, u_id),
                ).fetchone()
                bonus_points = int(stats_row["bonus_points"]) if stats_row else 0
                cooldown_end = self._get_active_claim_cooldown_end(
                    conn,
                    g_id,
                    u_id,
                    stats_row["cooldown_reset_at"] if stats_row else None,
                    now,
                )
                if cooldown_end is not None:
                    rem_sec = max(1, int((cooldown_end - now).total_seconds()))
                    conn.execute("ROLLBACK;")
                    raise ClaimCooldownError(
                        f"Redemption cooldown active. Please wait {_format_wait(rem_sec)} before claiming another reward.",
                        ends_at=cooldown_end.isoformat(),
                        remaining_seconds=rem_sec,
                    )

                avail_rows = conn.execute(
                    """
                    SELECT member_id, joined_at FROM invited_members
                    WHERE guild_id = ? AND inviter_id = ? AND credit_state = 'available'
                    ORDER BY joined_at ASC;
                    """,
                    (g_id, u_id),
                ).fetchall()

                matured_rows, pending_unlocks = self._split_matured_rows(avail_rows, now)
                available_total = max(0, len(matured_rows) + bonus_points)
                if available_total < points:
                    conn.execute("ROLLBACK;")
                    if pending_unlocks and (available_total + len(pending_unlocks)) >= points:
                        raise ValueError(
                            f"Insufficient spendable Invite Points: {available_total} ready, "
                            f"{len(pending_unlocks)} pending ({self.min_stay_hours}h verification hold); need {points}."
                        )
                    raise ValueError(
                        f"Insufficient Invite Points: have {available_total}, need {points}."
                    )

                take_from_rows = min(points, len(matured_rows))
                spent_member_ids = [r["member_id"] for r in matured_rows[:take_from_rows]]
                spent_bonus = points - take_from_rows

                if spent_member_ids:
                    placeholders = ",".join("?" for _ in spent_member_ids)
                    conn.execute(
                        f"""
                        UPDATE invited_members
                        SET credit_state = 'spent'
                        WHERE guild_id = ? AND inviter_id = ? AND member_id IN ({placeholders});
                        """,
                        (g_id, u_id, *spent_member_ids),
                    )

                if spent_bonus > 0:
                    conn.execute(
                        "UPDATE inviter_stats SET bonus_points = bonus_points - ?, updated_at = ? WHERE guild_id = ? AND user_id = ?;",
                        (spent_bonus, _iso_now(), g_id, u_id),
                    )

                conn.execute(
                    """
                    INSERT INTO reward_claims (
                        id, guild_id, discord_id, product_id, product_slug, product_title,
                        points_spent, source, status, spent_member_ids, spent_bonus, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?);
                    """,
                    (
                        claim_id,
                        g_id,
                        u_id,
                        product_id,
                        product_slug,
                        product_title,
                        points,
                        source,
                        json.dumps(spent_member_ids),
                        spent_bonus,
                        _iso_now(),
                    ),
                )
                self._log_audit(conn, g_id, u_id, u_id, "claim_spend", -points, f"{product_slug} ({claim_id})")
                conn.execute("COMMIT;")
            except Exception:
                try:
                    conn.execute("ROLLBACK;")
                except Exception:
                    pass
                raise
            finally:
                conn.close()

        summary = self.get_user_summary(guild_id, discord_id)
        return {
            "claimId": claim_id,
            "pointsSpent": points,
            "remainingPoints": summary["availablePoints"],
            "balance": summary,
        }

    def finalize_claim(
        self,
        *,
        claim_id: str,
        order_number: Optional[str],
        license_key: Optional[str],
    ) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE;")
                conn.execute(
                    """
                    UPDATE reward_claims
                    SET status = 'completed', order_number = ?, license_key = ?
                    WHERE id = ? AND status = 'pending';
                    """,
                    (order_number, license_key, claim_id),
                )
                conn.execute("COMMIT;")
            except Exception:
                conn.execute("ROLLBACK;")
                raise
            finally:
                conn.close()

    def refund_claim(self, *, guild_id: int, claim_id: str, reason: str = "rollback") -> dict[str, Any]:
        g_id = str(guild_id)
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE;")
                row = conn.execute(
                    "SELECT discord_id, points_spent, status, spent_member_ids, spent_bonus FROM reward_claims WHERE id = ? AND guild_id = ?;",
                    (claim_id, g_id),
                ).fetchone()
                if not row:
                    conn.execute("ROLLBACK;")
                    return {"refunded": False, "reason": "claim_not_found"}

                discord_id = row["discord_id"]
                if row["status"] == "refunded":
                    conn.execute("COMMIT;")
                    return {"refunded": True, "alreadyRefunded": True, "balance": self.get_user_summary(guild_id, int(discord_id))}

                spent_member_ids = json.loads(row["spent_member_ids"] or "[]")
                spent_bonus = int(row["spent_bonus"] or 0)

                for m_id in spent_member_ids:
                    conn.execute(
                        """
                        UPDATE invited_members
                        SET credit_state = CASE WHEN left_at IS NULL THEN 'available' ELSE 'left' END
                        WHERE guild_id = ? AND inviter_id = ? AND member_id = ? AND credit_state = 'spent';
                        """,
                        (g_id, discord_id, str(m_id)),
                    )

                if spent_bonus > 0:
                    conn.execute(
                        "UPDATE inviter_stats SET bonus_points = bonus_points + ?, updated_at = ? WHERE guild_id = ? AND user_id = ?;",
                        (spent_bonus, _iso_now(), g_id, discord_id),
                    )

                conn.execute(
                    "UPDATE reward_claims SET status = 'refunded' WHERE id = ?;",
                    (claim_id,),
                )
                self._log_audit(conn, g_id, discord_id, discord_id, "claim_refund", int(row["points_spent"]), reason)
                conn.execute("COMMIT;")
            except Exception:
                conn.execute("ROLLBACK;")
                raise
            finally:
                conn.close()

        return {"refunded": True, "balance": self.get_user_summary(guild_id, int(discord_id))}

    def reset_user(self, *, guild_id: int, target_id: int, actor_id: int, reason: str = "Admin reset") -> dict[str, Any]:
        g_id = str(guild_id)
        t_id = str(target_id)
        a_id = str(actor_id)
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE;")
                self._ensure_inviter_row(conn, g_id, t_id)
                cur = conn.execute(
                    """
                    UPDATE invited_members
                    SET credit_state = 'cleared'
                    WHERE guild_id = ? AND inviter_id = ? AND credit_state = 'available';
                    """,
                    (g_id, t_id),
                )
                conn.execute(
                    """
                    UPDATE inviter_stats
                    SET bonus_points = 0, reset_count = reset_count + 1, cooldown_reset_at = ?, updated_at = ?
                    WHERE guild_id = ? AND user_id = ?;
                    """,
                    (_iso_now(), _iso_now(), g_id, t_id),
                )
                self._log_audit(conn, g_id, a_id, t_id, "admin_reset", -int(cur.rowcount or 0), reason)
                conn.execute("COMMIT;")
            except Exception:
                conn.execute("ROLLBACK;")
                raise
            finally:
                conn.close()

        return self.get_user_summary(guild_id, target_id)

    def adjust_bonus(
        self,
        *,
        guild_id: int,
        target_id: int,
        actor_id: int,
        delta: int,
        reason: str = "Manual adjustment",
    ) -> dict[str, Any]:
        g_id = str(guild_id)
        t_id = str(target_id)
        a_id = str(actor_id)
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE;")
                self._ensure_inviter_row(conn, g_id, t_id)
                conn.execute(
                    "UPDATE inviter_stats SET bonus_points = bonus_points + ?, updated_at = ? WHERE guild_id = ? AND user_id = ?;",
                    (delta, _iso_now(), g_id, t_id),
                )
                self._log_audit(conn, g_id, a_id, t_id, "admin_adjust", delta, reason)
                conn.execute("COMMIT;")
            except Exception:
                conn.execute("ROLLBACK;")
                raise
            finally:
                conn.close()

        return self.get_user_summary(guild_id, target_id)

    def inspect_user(self, guild_id: int, target_id: int) -> dict[str, Any]:
        summary = self.get_user_summary(guild_id, target_id)
        g_id = str(guild_id)
        t_id = str(target_id)
        with self._lock:
            conn = self._connect()
            try:
                recent_members = conn.execute(
                    """
                    SELECT member_id, invite_code, status, credit_state, joined_at, left_at
                    FROM invited_members
                    WHERE guild_id = ? AND inviter_id = ?
                    ORDER BY joined_at DESC LIMIT 10;
                    """,
                    (g_id, t_id),
                ).fetchall()
                recent_audits = conn.execute(
                    """
                    SELECT actor_id, action, delta, reason, created_at
                    FROM invite_audit_logs
                    WHERE guild_id = ? AND target_id = ?
                    ORDER BY id DESC LIMIT 8;
                    """,
                    (g_id, t_id),
                ).fetchall()
            finally:
                conn.close()

        summary["recentMembers"] = [dict(r) for r in recent_members]
        summary["recentAudits"] = [dict(r) for r in recent_audits]
        return summary

    def get_leaderboard(self, guild_id: int, limit: int = 10) -> list[dict[str, Any]]:
        g_id = str(guild_id)
        now = _utc_now()
        cutoff = now - timedelta(hours=self.min_stay_hours) if self.min_stay_hours > 0 else None
        with self._lock:
            conn = self._connect()
            try:
                user_rows = conn.execute(
                    "SELECT user_id, bonus_points FROM inviter_stats WHERE guild_id = ?;",
                    (g_id,),
                ).fetchall()
                member_rows = conn.execute(
                    "SELECT inviter_id, status, credit_state, joined_at FROM invited_members WHERE guild_id = ?;",
                    (g_id,),
                ).fetchall()
            finally:
                conn.close()

        matured_counts: dict[str, int] = {}
        valid_counts: dict[str, int] = {}
        for mr in member_rows:
            inv_id = mr["inviter_id"]
            if mr["status"] == "valid":
                valid_counts[inv_id] = valid_counts.get(inv_id, 0) + 1
            if mr["credit_state"] == "available":
                is_matured = True
                if cutoff is not None:
                    try:
                        is_matured = _parse_utc(mr["joined_at"]) <= cutoff
                    except Exception:
                        is_matured = True
                if is_matured:
                    matured_counts[inv_id] = matured_counts.get(inv_id, 0) + 1

        board = []
        for r in user_rows:
            uid = r["user_id"]
            pts = max(0, matured_counts.get(uid, 0) + int(r["bonus_points"] or 0))
            total_valid = valid_counts.get(uid, 0)
            if pts > 0 or total_valid > 0:
                board.append(
                    {
                        "discordId": uid,
                        "availablePoints": pts,
                        "verifiedInvites": total_valid,
                    }
                )
        board.sort(key=lambda x: (x["availablePoints"], x["verifiedInvites"]), reverse=True)
        return board[:limit]
