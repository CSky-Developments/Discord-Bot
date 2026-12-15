from datetime import datetime, timedelta, timezone
import json
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp import web
import discord
import pytest

from bot.commands.invites import (
    build_claim_announcement_embed,
    make_invite_panel_embed,
    make_invite_panel_view,
    make_invites_embed,
)
from bot.config import Config
from bot.internal_api import start_internal_api
from bot.invites.manager import InviteManager


def _dt_days_ago(days: float) -> datetime:
    return datetime.now(timezone.utc) - timedelta(days=days)


def test_invite_tracking_anti_exploit_and_points_math(tmp_path):
    db_file = str(tmp_path / "invites.db")
    mgr = InviteManager(db_path=db_file, min_account_age_days=14)
    guild_id = 1111724818614722690
    alice = 100000000000000001

    # Self-invite blocked
    res_self = mgr.record_join_event(
        guild_id=guild_id,
        member_id=alice,
        member_created_at=_dt_days_ago(100),
        inviter_id=alice,
        invite_code="self",
    )
    assert res_self["outcome"] == "self"

    # New alt (<14 days) blocked
    res_fake = mgr.record_join_event(
        guild_id=guild_id,
        member_id=200000000000000001,
        member_created_at=_dt_days_ago(3),
        inviter_id=alice,
        invite_code="abc",
    )
    assert res_fake["outcome"] == "fake"
    assert mgr.get_user_summary(guild_id, alice)["availablePoints"] == 0

    # 15 valid invites -> 15 points
    for i in range(1, 16):
        r = mgr.record_join_event(
            guild_id=guild_id,
            member_id=300000000000000000 + i,
            member_created_at=_dt_days_ago(60),
            inviter_id=alice,
            invite_code="abc",
        )
        assert r["outcome"] == "valid"

    summary = mgr.get_user_summary(guild_id, alice)
    assert summary["availablePoints"] == 15
    assert summary["verifiedInvites"] == 15
    assert summary["fakeBlocked"] == 1

    # Spend 12 points (e.g. ScoresSMP S2) -> leaves 3 points remaining
    spend = mgr.spend_points(
        guild_id=guild_id,
        discord_id=alice,
        points=12,
        product_id="prod-scores-2",
        product_slug="scoressmp-season-2-the-next-chapter",
        product_title="ScoresSMP - Season 2: The Next Chapter",
        source="discord",
    )
    assert spend["pointsSpent"] == 12
    assert spend["remainingPoints"] == 3
    mgr.finalize_claim(
        claim_id=spend["claimId"],
        order_number="CSKY-GIFT-ABC123",
        license_key="CSKY-SCOR-1111-2222",
    )

    # Already-spent member leaving later does not wipe the remaining 3 unspent points
    leave_spent = mgr.record_leave_event(guild_id=guild_id, member_id=300000000000000001)
    assert leave_spent is not None
    assert leave_spent["was_available"] is False
    assert mgr.get_user_summary(guild_id, alice)["availablePoints"] == 3

    # Re-joining of that member is blocked cleanly
    rejoin = mgr.record_join_event(
        guild_id=guild_id,
        member_id=300000000000000001,
        member_created_at=_dt_days_ago(60),
        inviter_id=alice,
        invite_code="abc",
    )
    assert rejoin["outcome"] == "rejoin"
    assert mgr.get_user_summary(guild_id, alice)["availablePoints"] == 3

    # Unspent invite leaving deducts 1 point (3 -> 2)
    leave_unspent = mgr.record_leave_event(guild_id=guild_id, member_id=300000000000000015)
    assert leave_unspent is not None
    assert leave_unspent["was_available"] is True
    assert mgr.get_user_summary(guild_id, alice)["availablePoints"] == 2

    # Admin reset zeroes balance cleanly and prevents old pre-reset invites from subtracting later
    after_reset = mgr.reset_user(guild_id=guild_id, target_id=alice, actor_id=999, reason="test reset")
    assert after_reset["availablePoints"] == 0
    assert after_reset["resetCount"] == 1
    mgr.record_leave_event(guild_id=guild_id, member_id=300000000000000014)
    assert mgr.get_user_summary(guild_id, alice)["availablePoints"] == 0


def test_spend_and_refund_rollback(tmp_path):
    mgr = InviteManager(db_path=str(tmp_path / "invites.db"), min_account_age_days=14)
    guild_id = 1111724818614722690
    bob = 500000000000000001

    for i in range(1, 5):
        mgr.record_join_event(
            guild_id=guild_id,
            member_id=600000000000000000 + i,
            member_created_at=_dt_days_ago(90),
            inviter_id=bob,
            invite_code="bob",
        )
    mgr.adjust_bonus(guild_id=guild_id, target_id=bob, actor_id=1, delta=2, reason="event")
    assert mgr.get_user_summary(guild_id, bob)["availablePoints"] == 6

    spend = mgr.spend_points(
        guild_id=guild_id,
        discord_id=bob,
        points=6,
        product_id="p1",
        product_slug="scores-smp-ultimate-progression",
        product_title="Scores SMP",
        source="website",
    )
    assert spend["remainingPoints"] == 0

    refunded = mgr.refund_claim(guild_id=guild_id, claim_id=spend["claimId"], reason="test_fail")
    assert refunded["refunded"] is True
    assert refunded["balance"]["availablePoints"] == 6


def test_invite_embeds_omit_usd_conversion_formula():
    target = MagicMock(spec=discord.Member)
    target.display_name = "Alice"
    target.display_avatar = MagicMock(url="https://cdn.discordapp.com/embed/avatars/0.png")

    summary = {
        "availablePoints": 15,
        "verifiedInvites": 15,
        "leftInvites": 0,
        "fakeBlocked": 1,
        "rejoinBlocked": 0,
        "spentPoints": 0,
        "bonusPoints": 0,
    }
    catalog = {
        "linked": True,
        "products": [
            {"title": "ScoresSMP - Season 2: The Next Chapter", "pointCost": 12, "alreadyOwned": False}
        ],
    }

    emb = make_invites_embed(target, summary, catalog)
    panel = make_invite_panel_embed()
    claim_emb, _ = build_claim_announcement_embed(
        discord_id=123456789012345678,
        display_name="Alice",
        product_title="ScoresSMP - Season 2: The Next Chapter",
        product_slug="scoressmp-season-2-the-next-chapter",
        order_number="CSKY-GIFT-XYZ",
        points_spent=12,
        remaining_points=3,
    )

    for e in (emb, panel, claim_emb):
        serialized = json.dumps(e.to_dict()).lower()
        assert "$" not in serialized
        assert "usd" not in serialized


@pytest.mark.asyncio
async def test_upgraded_invite_panel_embed_and_view():
    products = [
        {"title": "ScoresSMP - Season 2: The Next Chapter", "pointCost": 12},
        {"title": "King's Crown SMP", "pointCost": 1},
    ]
    panel = make_invite_panel_embed(products)
    assert panel.title == "✦ CSky Invite Rewards"
    assert panel.color and panel.color.value == 0x1A73E8
    assert panel.image and panel.image.url == "https://csky.dev/og-cover.png"
    assert panel.thumbnail and panel.thumbnail.url
    assert len(panel.fields) == 4
    assert "ScoresSMP - Season 2: The Next Chapter" in panel.fields[1].value
    assert "`12 pts`" in panel.fields[1].value
    assert "`1 pt`" in panel.fields[1].value

    view = make_invite_panel_view()
    custom_ids = [getattr(c, "custom_id", None) for c in view.children]
    urls = [getattr(c, "url", None) for c in view.children]
    assert "csky_invite_check" in custom_ids
    assert "csky_invite_claim" in custom_ids
    assert "csky_invite_leaderboard" in custom_ids
    assert "https://store.csky.dev/rewards" in urls


@pytest.mark.asyncio
async def test_internal_invite_endpoints_auth_spend_refund_reset(tmp_path):
    mgr = InviteManager(db_path=str(tmp_path / "invites.db"), min_account_age_days=14)
    guild_id = 1111724818614722690
    user_id = 777777777777777777
    for i in range(1, 5):
        mgr.record_join_event(
            guild_id=guild_id,
            member_id=800000000000000000 + i,
            member_created_at=_dt_days_ago(30),
            inviter_id=user_id,
            invite_code="u",
        )

    bot = MagicMock()
    bot.guild_obj = MagicMock(id=guild_id)
    bot.invite_manager = mgr

    orig_secret = Config.INTERNAL_API_SECRET
    orig_guild = Config.GUILD_ID
    Config.INTERNAL_API_SECRET = "test-secret-invites"
    Config.GUILD_ID = guild_id
    try:
        with patch("bot.internal_api.web.TCPSite") as mock_site:
            mock_site.return_value.start = AsyncMock()
            runner = await start_internal_api(bot)

        app = runner.app
        from aiohttp.test_utils import TestClient, TestServer

        async with TestClient(TestServer(app)) as client:
            unauth = await client.get(f"/internal/invites?discordId={user_id}")
            assert unauth.status == 401

            headers = {"x-csky-internal-secret": "test-secret-invites"}
            bal = await client.get(f"/internal/invites?discordId={user_id}", headers=headers)
            assert bal.status == 200
            assert (await bal.json())["availablePoints"] == 4

            spend = await client.post(
                "/internal/invites/spend",
                headers=headers,
                json={"discordId": str(user_id), "points": 4, "productId": "p1", "productSlug": "lore", "productTitle": "LoreSMP"},
            )
            assert spend.status == 200
            spend_body = await spend.json()
            assert spend_body["remainingPoints"] == 0

            refund = await client.post(
                "/internal/invites/refund",
                headers=headers,
                json={"claimId": spend_body["claimId"], "reason": "test"},
            )
            assert refund.status == 200
            assert (await refund.json())["balance"]["availablePoints"] == 4

            reset = await client.post(
                "/internal/invites/reset",
                headers=headers,
                json={"discordId": str(user_id), "reason": "api reset"},
            )
            assert reset.status == 200
            assert (await reset.json())["availablePoints"] == 0
    finally:
        Config.INTERNAL_API_SECRET = orig_secret
        Config.GUILD_ID = orig_guild
