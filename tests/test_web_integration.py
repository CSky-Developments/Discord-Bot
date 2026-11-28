from unittest.mock import AsyncMock, MagicMock, patch
import aiohttp
import discord
import pytest

from bot.commands.buyer import sync_buyer_role
from bot.commands.links import make_links_embed, make_status_embed
from bot.commands.store import (
    create_store_view,
    format_price,
    make_store_product_embed,
    make_store_search_embed,
)
from bot.embeds import help_embeds, ticket_embeds
from bot.internal_api import build_review_embed, start_internal_api
from bot.ticket import buttons


def test_links_embed_and_view():
    emb = make_links_embed()
    assert isinstance(emb, discord.Embed)
    assert "csky.dev" in emb.description
    assert "store.csky.dev" in emb.description
    assert "crafter.csky.dev" in emb.description
    assert "auth.csky.dev" in emb.description


@pytest.mark.asyncio
async def test_web_link_views_inside_event_loop():
    links_view = buttons.create_links_view()
    urls = [item.url for item in links_view.children if isinstance(item, discord.ui.Button)]
    assert "https://csky.dev" in urls
    assert "https://store.csky.dev" in urls
    assert "https://crafter.csky.dev" in urls
    assert "https://auth.csky.dev" in urls
    assert "https://csky.dev/terms" in urls

    order_view = buttons.create_order_create_view()
    order_urls = [item.url for item in order_view.children if getattr(item, "url", None)]
    assert "https://csky.dev/services" in order_urls
    assert "https://csky.dev/terms" in order_urls

    store_view = create_store_view("https://store.csky.dev/products/scores-smp", label="View on Store")
    store_urls = [item.url for item in store_view.children if getattr(item, "url", None)]
    assert "https://store.csky.dev/products/scores-smp" in store_urls
    assert "https://store.csky.dev" in store_urls


def test_status_embed():
    emb_ok = make_status_embed([("Website", True, 42, "HTTP 200")])
    assert emb_ok.color.value == 0x16A34A
    assert "Operational" in emb_ok.fields[0].value

    emb_deg = make_status_embed([("Website", True, 42, "HTTP 200"), ("API", False, 5000, "TimeoutError")])
    assert emb_deg.color.value == 0xF59E0B
    assert "Degraded" in emb_deg.fields[1].value


def test_store_formatting_and_embeds():
    assert format_price(0, 0) == "Free"
    assert format_price(9.99, 850) == "$9.99 (₹850)"
    assert format_price(12.0, None) == "$12"

    sample = {
        "title": "Scores SMP",
        "slug": "scores-smp",
        "category": "Plugins",
        "tagline": "Competitive SMP core with elemental scores.",
        "price": 14.99,
        "priceInr": 1299,
        "version": "2.0.0",
        "minecraftVersions": ["1.21.4", "26.3"],
        "testedEngine": "Paper 26.3",
        "features": ["Elemental scores", "Altar trials"],
        "rating": 4.9,
        "reviewsCount": 12,
    }
    search_emb = make_store_search_embed([sample], query="scores")
    assert len(search_emb.fields) == 1
    assert "Scores SMP" in search_emb.fields[0].name
    assert "$14.99 (₹1299)" in search_emb.fields[0].name

    empty_emb = make_store_search_embed([], query="missing")
    assert "No matching products found" in empty_emb.fields[0].name

    detail_emb = make_store_product_embed(sample)
    assert detail_emb.title == "Scores SMP"
    assert detail_emb.url == "https://store.csky.dev/products/scores-smp"


def test_updated_ticket_and_help_embeds():
    help_emb = help_embeds.make_help_embed()
    assert "c!" not in help_emb.description
    assert "/store search" in help_emb.fields[0].value

    order_create = ticket_embeds.make_order_create_embed()
    assert "Killer_Nova" in order_create.description
    assert "csky.dev/terms" in order_create.description


@pytest.mark.asyncio
async def test_buyer_sync_embed_and_role_grant(monkeypatch):
    from bot.config import Config

    monkeypatch.setattr(Config, "BUYER_ROLE_ID", 999)
    monkeypatch.setattr(Config, "INTERNAL_API_SECRET", "test-secret")

    role = MagicMock(spec=discord.Role)
    member = MagicMock(spec=discord.Member)
    member.id = 12345
    member.name = "arsh"
    member.roles = []
    member.guild = MagicMock()
    member.guild.get_role.return_value = role
    member.add_roles = AsyncMock()

    with patch("bot.commands.buyer.fetch_buyer_status", AsyncMock(return_value={
        "linked": True,
        "isBuyer": True,
        "completedOrders": 2,
        "activeLicenses": 1,
        "products": ["Scores SMP"],
    })):
        granted = await sync_buyer_role(member)
        assert granted is True
        member.add_roles.assert_awaited_once()


def test_build_review_embed_and_privacy():
    payload = {
        "rating": 5,
        "comment": "Awesome @everyone SMP plugin!",
        "isVerified": True,
        "createdAt": "2026-11-18T14:23:42.948Z",
        "user": {
            "name": "mihaduciha",
            "email": "private@example.com",
            "discordTag": None,
            "provider": "sso",
            "providerId": None,
        },
        "product": {
            "title": "ScoresSMP - Season 2: The Next Chapter",
            "slug": "scoressmp-season-2-the-next-chapter",
            "category": "Plugins",
            "version": "1.1.0",
            "testedEngine": "Paper 26.x",
            "imageUrl": "/uploads/cover.webp",
            "averageRating": 5.0,
            "reviewCount": 1,
        },
    }
    emb, url = build_review_embed(payload)
    assert url == "https://store.csky.dev/products/scoressmp-season-2-the-next-chapter#reviews"
    assert emb.title == "New Review — ScoresSMP - Season 2: The Next Chapter"
    assert "@\u200beveryone" in emb.description
    assert "private@example.com" not in str(emb.to_dict())
    assert emb.fields[0].value == "mihaduciha • Verified Buyer"
    assert "(5/5)" in emb.fields[1].value
    assert emb.image.url == "https://store.csky.dev/uploads/cover.webp"

    discord_payload = {
        "rating": 4,
        "comment": "Works great!",
        "isVerified": True,
        "isUpdate": True,
        "user": {
            "name": "Nova Slayer",
            "discordTag": "novaslayeryt",
            "provider": "discord",
            "providerId": "1109014350380945478",
        },
        "product": {"title": "Trial SMP", "slug": "trial-smp"},
    }
    emb_up, _ = build_review_embed(discord_payload)
    assert emb_up.title == "Updated Review — Trial SMP"
    assert "<@1109014350380945478>" in emb_up.fields[0].value

    with pytest.raises(ValueError):
        build_review_embed({"rating": 6, "comment": "bad"})
    with pytest.raises(ValueError):
        build_review_embed({"rating": True, "comment": "bad"})


@pytest.mark.asyncio
async def test_internal_review_http_endpoint(monkeypatch):
    from bot.config import Config

    monkeypatch.setattr(Config, "INTERNAL_API_SECRET", "review-secret")
    monkeypatch.setattr(Config, "REVIEWS_CHANNEL_ID", 1112770875859673138)
    monkeypatch.setattr(Config, "INTERNAL_HTTP_PORT", 0)

    sent_msg = MagicMock()
    sent_msg.id = 987654321
    reviews_ch = MagicMock(spec=discord.TextChannel)
    reviews_ch.send = AsyncMock(return_value=sent_msg)

    guild = MagicMock(spec=discord.Guild)
    guild.get_channel.return_value = reviews_ch

    bot = MagicMock(spec=discord.Client)
    bot.guild_obj = guild

    runner = await start_internal_api(bot)
    assert runner is not None
    try:
        port = runner.addresses[0][1]
        base = f"http://127.0.0.1:{port}"
        async with aiohttp.ClientSession() as session:
            async with session.post(f"{base}/internal/review", json={}) as resp:
                assert resp.status == 401

            async with session.post(
                f"{base}/internal/review",
                headers={"x-csky-internal-secret": "review-secret"},
                json={"rating": 0, "comment": "bad rating"},
            ) as resp:
                assert resp.status == 400

            async with session.post(
                f"{base}/internal/review",
                headers={"x-csky-internal-secret": "review-secret"},
                json={
                    "rating": 5,
                    "comment": "Fantastic plugin!",
                    "isVerified": True,
                    "user": {"name": "tester", "provider": "sso"},
                    "product": {"title": "ScoresSMP", "slug": "scores-smp"},
                },
            ) as resp:
                assert resp.status == 200
                data = await resp.json()
                assert data == {"ok": True, "messageId": "987654321"}
                guild.get_channel.assert_called_with(1112770875859673138)
                reviews_ch.send.assert_awaited_once()
    finally:
        await runner.cleanup()
