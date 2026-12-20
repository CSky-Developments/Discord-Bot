import hmac
import math
import re
from datetime import datetime, timezone
from typing import Optional
import discord
from aiohttp import web

from bot.config import Config
from bot.embeds.help_embeds import FOOTER_TEXT, FOOTER_ICON
from bot.logger import BotLogger
from bot.ticket import buttons


def _clean_text(value: object, max_len: int) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip()[:max_len]


def _neutralize_mentions(text: str) -> str:
    return re.sub(r"@(everyone|here)", "@\u200b\\1", text, flags=re.IGNORECASE)


def build_commission_embed(data: dict) -> discord.Embed:
    name = _clean_text(data.get("name"), 100) or "Unknown Client"
    contact = _clean_text(data.get("contactHandle"), 150) or "Not provided"
    track = _clean_text(data.get("track"), 150) or "Private Track (100% Exclusive & Full Source)"
    service = _clean_text(data.get("serviceType"), 120) or "Custom Plugin Development"
    budget = _clean_text(data.get("budget"), 60) or "Not specified"
    details = _clean_text(data.get("details"), 1800) or "No specifications provided."

    is_public = "public" in track.lower()
    embed_color = 0x137333 if is_public else 0x1A73E8
    track_badge = (
        "Public Track (40-60% Discounted)"
        if is_public
        else "Private Track (100% Exclusive)"
    )
    safe_details = f"{details[:997]}..." if len(details) > 1000 else details

    embed = discord.Embed(
        title=f"New Commission Request — {service}",
        url="https://csky.dev/contact",
        color=embed_color,
    )
    embed.add_field(name="Client", value=name, inline=True)
    embed.add_field(name="Contact", value=f"`{contact}`", inline=True)
    embed.add_field(name="Estimated Budget", value=f"`{budget}`", inline=True)
    embed.add_field(name="Commission Track", value=track_badge, inline=False)
    embed.add_field(name="Project Specifications & Ideas", value=safe_details, inline=False)
    embed.set_footer(text="CSky Developments • csky.dev/contact", icon_url=FOOTER_ICON)
    embed.timestamp = discord.utils.utcnow()
    return embed


def _format_money(amount: float, currency: str) -> str:
    if currency.upper() == "INR":
        return f"₹{amount:.0f}"
    return f"${amount:.2f}"


def _resolve_cover_url(product: Optional[dict]) -> Optional[str]:
    if not product:
        return None
    raw = _clean_text(product.get("imageUrl"), 500)
    if raw:
        if raw.startswith("http://") or raw.startswith("https://"):
            return raw
        normalized = raw if raw.startswith("/") else f"/{raw}"
        return f"https://store.csky.dev{normalized}"
    slug = _clean_text(product.get("slug"), 200)
    return f"https://store.csky.dev/products/{slug}/opengraph-image" if slug else None


def _parse_amount(value: object, field_name: str) -> float:
    if value is None or value == "":
        return 0.0
    if isinstance(value, bool):
        raise ValueError(f"Invalid numeric value for {field_name}")
    amount = float(value)
    if not math.isfinite(amount):
        raise ValueError(f"Non-finite numeric value for {field_name}")
    return amount


def build_purchase_embed(data: dict) -> tuple[discord.Embed, str]:
    order_number = _clean_text(data.get("orderNumber"), 60) or "ORDER"
    currency = (_clean_text(data.get("currency"), 10) or "USD").upper()
    total_amount = _parse_amount(data.get("totalAmount"), "totalAmount")
    discount_amount = _parse_amount(data.get("discountAmount"), "discountAmount")
    payment_display = _clean_text(data.get("paymentMethod") or data.get("paymentGateway"), 60) or "Stripe"

    user = data.get("user") if isinstance(data.get("user"), dict) else {}
    provider = _clean_text(user.get("provider"), 40)
    provider_id = _clean_text(user.get("providerId"), 40)
    discord_tag = _clean_text(user.get("discordTag"), 100)
    user_name = _clean_text(user.get("name"), 100)
    user_email = _clean_text(user.get("email"), 150)

    if provider == "discord" and re.fullmatch(r"\d{17,20}", provider_id):
        buyer_display = f"<@{provider_id}> ({discord_tag or user_name or user_email})"
    else:
        buyer_display = discord_tag or (f"{user_name} ({user_email})" if user_name and user_email else user_name or user_email or "Customer")

    amount_str = f"`{_format_money(total_amount, currency)} {currency}`"
    if discount_amount > 0:
        amount_str += f" (Discount: -{_format_money(discount_amount, currency)})"

    products = data.get("products") if isinstance(data.get("products"), list) else []
    primary = products[0] if products and isinstance(products[0], dict) else None
    primary_slug = _clean_text(primary.get("slug"), 200) if primary else ""
    primary_title = _clean_text(primary.get("title"), 150) if primary else "Store Order"
    product_url = f"https://store.csky.dev/products/{primary_slug}" if primary_slug else "https://store.csky.dev/orders"

    product_lines = []
    for p in products:
        if not isinstance(p, dict):
            continue
        title = _clean_text(p.get("title"), 150) or "Product"
        slug = _clean_text(p.get("slug"), 200)
        meta = [x for x in [
            _clean_text(p.get("category"), 60),
            f"v{_clean_text(p.get('version'), 30)}" if _clean_text(p.get("version"), 30) else "",
            _clean_text(p.get("testedEngine"), 60),
        ] if x]
        meta_suffix = f" — {' • '.join(meta)}" if meta else ""
        link = f"**[{title}](https://store.csky.dev/products/{slug})**" if slug else f"**{title}**"
        product_lines.append(f"• {link}{meta_suffix}")

    embed = discord.Embed(
        title=f"{primary_title} — {order_number}",
        url=product_url,
        color=0x16A34A,
    )
    embed.set_author(name="CSky Store • New Purchase", url="https://store.csky.dev", icon_url=FOOTER_ICON)
    embed.add_field(name="Buyer", value=buyer_display, inline=True)
    embed.add_field(name="Amount Paid", value=amount_str, inline=True)
    embed.add_field(name="Payment", value=f"`{payment_display}`", inline=True)
    embed.add_field(
        name=f"Products ({len(product_lines)})" if len(product_lines) > 1 else "Product Details",
        value="\n".join(product_lines) if product_lines else "• Store Order",
        inline=False,
    )
    embed.add_field(
        name="Order Reference",
        value=f"Order `{order_number}` • [View Product]({product_url}) • [Store Orders](https://store.csky.dev/orders)",
        inline=False,
    )

    cover_url = _resolve_cover_url(primary)
    if cover_url:
        embed.set_image(url=cover_url)

    embed.set_footer(text="CSky Store • store.csky.dev", icon_url=FOOTER_ICON)
    embed.timestamp = discord.utils.utcnow()
    return embed, product_url


def build_payment_embed(data: dict) -> tuple[discord.Embed, str]:
    reference = _clean_text(data.get("reference"), 60) or "CSKY-PAY"
    currency = (_clean_text(data.get("currency"), 10) or "INR").upper()
    display_amount = _parse_amount(data.get("displayAmount"), "displayAmount")
    if display_amount <= 0:
        display_amount = _parse_amount(data.get("amount"), "amount") / 100.0

    payment_method = _clean_text(data.get("paymentMethod"), 60) or "Razorpay"
    payment_id = _clean_text(data.get("razorpayPaymentId"), 80) or "Verified"
    title_text = _clean_text(data.get("title"), 120)
    note = _clean_text(data.get("note"), 500)
    payer_name = _clean_text(data.get("payerName"), 100)
    payer_email = _clean_text(data.get("payerEmail"), 150)
    discord_tag = _clean_text(data.get("discordTag"), 100)
    discord_user_id = _clean_text(data.get("discordUserId"), 40)

    if re.fullmatch(r"\d{17,20}", discord_user_id):
        payer_display = f"<@{discord_user_id}>" + (f" ({discord_tag})" if discord_tag else "")
    else:
        payer_display = discord_tag or payer_name or payer_email or "Customer"

    gateway_url = f"{Config.PAYMENT_GATEWAY_URL.rstrip('/')}/?ref={reference}"
    amount_str = f"`{_format_money(display_amount, currency)} {currency}`"

    embed = discord.Embed(
        title=f"Payment Received — {reference}",
        url=gateway_url,
        color=0x16A34A,
    )
    embed.set_author(
        name="CSky Payment Gateway • Verified",
        url=Config.PAYMENT_GATEWAY_URL,
        icon_url=FOOTER_ICON,
    )
    embed.add_field(name="Amount Paid", value=amount_str, inline=True)
    embed.add_field(name="Method", value=f"`{payment_method.upper()}`", inline=True)
    embed.add_field(name="Payer", value=payer_display, inline=True)
    if title_text:
        embed.add_field(name="Title", value=title_text, inline=False)
    if note:
        embed.add_field(name="Note / Purpose", value=note, inline=False)
    embed.add_field(
        name="Gateway Reference",
        value=f"Ref `{reference}` • Razorpay `{payment_id}`",
        inline=False,
    )
    embed.set_footer(text="CSky Payment Gateway • payment.csky.dev", icon_url=FOOTER_ICON)
    embed.timestamp = discord.utils.utcnow()
    return embed, gateway_url


def build_review_embed(data: dict) -> tuple[discord.Embed, str]:
    raw_rating = data.get("rating")
    if isinstance(raw_rating, bool) or not isinstance(raw_rating, (int, float)):
        raise ValueError("Invalid rating: expected integer between 1 and 5")
    rating = int(raw_rating)
    if rating < 1 or rating > 5 or float(raw_rating) != rating:
        raise ValueError("Rating must be an integer between 1 and 5")

    comment = _neutralize_mentions(_clean_text(data.get("comment"), 1000))
    if not comment:
        comment = "No comment provided."
    is_verified = bool(data.get("isVerified", True))
    is_update = bool(data.get("isUpdate", False))
    is_test = bool(data.get("isTest", False))

    product = data.get("product") if isinstance(data.get("product"), dict) else {}
    product_title = _clean_text(product.get("title"), 150) or "CSky Resource"
    product_slug = _clean_text(product.get("slug"), 200)
    product_url = (
        f"https://store.csky.dev/products/{product_slug}#reviews"
        if product_slug
        else "https://store.csky.dev"
    )
    meta_parts = [
        x
        for x in [
            _clean_text(product.get("category"), 60),
            f"v{_clean_text(product.get('version'), 30)}"
            if _clean_text(product.get("version"), 30)
            else "",
            _clean_text(product.get("testedEngine"), 60),
        ]
        if x
    ]

    user = data.get("user") if isinstance(data.get("user"), dict) else {}
    provider = _clean_text(user.get("provider"), 40)
    provider_id = _clean_text(user.get("providerId"), 40)
    discord_tag = _clean_text(user.get("discordTag"), 100)
    user_name = _clean_text(user.get("name"), 100)
    avatar_raw = _clean_text(user.get("avatar"), 500)
    if avatar_raw.startswith("http://") or avatar_raw.startswith("https://"):
        avatar_url = avatar_raw
    elif avatar_raw.startswith("/"):
        avatar_url = f"https://store.csky.dev{avatar_raw}"
    else:
        avatar_url = FOOTER_ICON

    # Never expose private email addresses in public review embeds
    if provider == "discord" and re.fullmatch(r"\d{17,20}", provider_id):
        reviewer_display = f"<@{provider_id}>" + (
            f" ({discord_tag})" if discord_tag else ""
        )
    else:
        reviewer_display = discord_tag or user_name or "Customer"

    if is_verified:
        reviewer_display += " • Verified Buyer"

    stars = "★" * rating + "☆" * (5 - rating)
    color_by_rating = {
        5: 0xF59E0B,
        4: 0x16A34A,
        3: 0x1A73E8,
        2: 0xEA580C,
        1: 0xDC2626,
    }

    if is_test:
        author_label = "CSky Store • Test Review"
        title_prefix = "Test Review"
    elif is_update:
        author_label = "CSky Store • Review Updated"
        title_prefix = "Updated Review"
    else:
        author_label = "CSky Store • Verified Customer Review"
        title_prefix = "New Review"

    quoted_lines = "\n".join(f"> {line}" for line in comment.splitlines())

    embed = discord.Embed(
        title=f"{title_prefix} — {product_title}",
        url=product_url,
        description=quoted_lines,
        color=color_by_rating[rating],
    )
    embed.set_author(
        name=author_label,
        url=product_url,
        icon_url=avatar_url,
    )
    embed.add_field(name="Reviewer", value=reviewer_display, inline=True)
    embed.add_field(name="Rating", value=f"⭐ `{stars}` **({rating}/5)**", inline=True)

    product_summary = f"**[{product_title}]({product_url})**"
    if meta_parts:
        product_summary += f"\n{' • '.join(meta_parts)}"

    avg_rating = product.get("averageRating")
    review_count = product.get("reviewCount")
    if isinstance(avg_rating, (int, float)) and not isinstance(avg_rating, bool) and avg_rating > 0:
        count_suffix = (
            f" ({int(review_count)} review{'s' if int(review_count) != 1 else ''})"
            if isinstance(review_count, (int, float))
            and not isinstance(review_count, bool)
            and int(review_count) > 0
            else ""
        )
        product_summary += f"\nStore Average: `{float(avg_rating):.1f}/5.0`{count_suffix}"

    embed.add_field(name="Product", value=product_summary, inline=False)

    cover_url = _resolve_cover_url(product)
    if cover_url:
        embed.set_image(url=cover_url)

    created_raw = _clean_text(data.get("createdAt"), 64)
    parsed_ts = discord.utils.utcnow()
    if created_raw:
        try:
            iso = created_raw[:-1] + "+00:00" if created_raw.endswith("Z") else created_raw
            dt = datetime.fromisoformat(iso)
            parsed_ts = dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            pass

    embed.set_footer(text="CSky Store • store.csky.dev", icon_url=FOOTER_ICON)
    embed.timestamp = parsed_ts
    return embed, product_url


async def start_internal_api(bot: discord.Client) -> Optional[web.AppRunner]:
    async def health(_request: web.Request) -> web.Response:
        return web.json_response({"ok": True})

    async def handle_commission(request: web.Request) -> web.Response:
        expected_secret = Config.INTERNAL_API_SECRET
        if not expected_secret:
            return web.json_response(
                {"error": "INTERNAL_API_SECRET is not configured on bot"},
                status=503,
            )

        provided_secret = request.headers.get("x-csky-internal-secret", "")
        if not provided_secret or not hmac.compare_digest(provided_secret, expected_secret):
            return web.json_response({"error": "Unauthorized"}, status=401)

        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"error": "Invalid JSON body"}, status=400)

        if not isinstance(payload, dict):
            return web.json_response({"error": "JSON object required"}, status=400)

        guild = getattr(bot, "guild_obj", None)
        if not guild:
            return web.json_response({"error": "Bot guild is not ready"}, status=503)

        channel_id = Config.REQUESTS_CHANNEL_ID
        if not channel_id:
            return web.json_response(
                {"error": "REQUESTS_CHANNEL_ID is not configured on bot"},
                status=503,
            )

        channel = guild.get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel):
            return web.json_response(
                {"error": f"Requests channel {channel_id} not found"},
                status=500,
            )

        embed = build_commission_embed(payload)
        msg = await channel.send(
            embed=embed,
            view=buttons.create_commission_request_view(),
            allowed_mentions=discord.AllowedMentions.none(),
        )
        return web.json_response({"ok": True, "messageId": str(msg.id)})

    async def handle_purchase(request: web.Request) -> web.Response:
        expected_secret = Config.INTERNAL_API_SECRET
        if not expected_secret:
            return web.json_response(
                {"error": "INTERNAL_API_SECRET is not configured on bot"},
                status=503,
            )

        provided_secret = request.headers.get("x-csky-internal-secret", "")
        if not provided_secret or not hmac.compare_digest(provided_secret, expected_secret):
            return web.json_response({"error": "Unauthorized"}, status=401)

        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"error": "Invalid JSON body"}, status=400)

        if not isinstance(payload, dict):
            return web.json_response({"error": "JSON object required"}, status=400)

        guild = getattr(bot, "guild_obj", None)
        if not guild:
            return web.json_response({"error": "Bot guild is not ready"}, status=503)

        channel_id = Config.SALES_CHANNEL_ID
        if not channel_id:
            return web.json_response(
                {"error": "SALES_CHANNEL_ID is not configured on bot"},
                status=503,
            )

        channel = guild.get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel):
            return web.json_response(
                {"error": f"Sales channel {channel_id} not found"},
                status=500,
            )

        try:
            embed, product_url = build_purchase_embed(payload)
        except (TypeError, ValueError) as exc:
            return web.json_response({"error": f"Invalid purchase payload: {exc}"}, status=400)

        msg = await channel.send(
            embed=embed,
            view=buttons.create_purchase_view(product_url),
            allowed_mentions=discord.AllowedMentions.none(),
        )
        return web.json_response({"ok": True, "messageId": str(msg.id)})

    async def handle_payment(request: web.Request) -> web.Response:
        expected_secret = Config.INTERNAL_API_SECRET
        if not expected_secret:
            return web.json_response(
                {"error": "INTERNAL_API_SECRET is not configured on bot"},
                status=503,
            )

        provided_secret = request.headers.get("x-csky-internal-secret", "")
        if not provided_secret or not hmac.compare_digest(provided_secret, expected_secret):
            return web.json_response({"error": "Unauthorized"}, status=401)

        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"error": "Invalid JSON body"}, status=400)

        if not isinstance(payload, dict):
            return web.json_response({"error": "JSON object required"}, status=400)

        guild = getattr(bot, "guild_obj", None)
        if not guild:
            return web.json_response({"error": "Bot guild is not ready"}, status=503)

        try:
            embed, gateway_url = build_payment_embed(payload)
        except (TypeError, ValueError) as exc:
            return web.json_response({"error": f"Invalid payment payload: {exc}"}, status=400)

        view = discord.ui.View()
        view.add_item(
            discord.ui.Button(
                label="View Receipt",
                style=discord.ButtonStyle.link,
                url=gateway_url,
            )
        )

        sent_ids: list[str] = []
        primary_channel_id = Config.SALES_CHANNEL_ID or Config.LOG_CHANNEL_ID
        if primary_channel_id:
            ch = guild.get_channel(primary_channel_id)
            if isinstance(ch, discord.TextChannel):
                msg = await ch.send(
                    embed=embed,
                    view=view,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
                sent_ids.append(str(msg.id))

        ticket_channel_raw = _clean_text(payload.get("discordChannelId"), 40)
        if re.fullmatch(r"\d{17,20}", ticket_channel_raw):
            ticket_channel_id = int(ticket_channel_raw)
            if ticket_channel_id != primary_channel_id:
                ticket_ch = guild.get_channel(ticket_channel_id)
                if isinstance(ticket_ch, discord.TextChannel):
                    t_msg = await ticket_ch.send(
                        embed=embed,
                        view=view,
                        allowed_mentions=discord.AllowedMentions.none(),
                    )
                    sent_ids.append(str(t_msg.id))

        if not sent_ids:
            return web.json_response(
                {"error": "No configured sales/log/ticket channel found"},
                status=500,
            )

        return web.json_response({"ok": True, "messageIds": sent_ids})

    async def handle_review(request: web.Request) -> web.Response:
        expected_secret = Config.INTERNAL_API_SECRET
        if not expected_secret:
            return web.json_response(
                {"error": "INTERNAL_API_SECRET is not configured on bot"},
                status=503,
            )

        provided_secret = request.headers.get("x-csky-internal-secret", "")
        if not provided_secret or not hmac.compare_digest(provided_secret, expected_secret):
            return web.json_response({"error": "Unauthorized"}, status=401)

        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"error": "Invalid JSON body"}, status=400)

        if not isinstance(payload, dict):
            return web.json_response({"error": "JSON object required"}, status=400)

        guild = getattr(bot, "guild_obj", None)
        if not guild:
            return web.json_response({"error": "Bot guild is not ready"}, status=503)

        channel_id = Config.REVIEWS_CHANNEL_ID
        if not channel_id:
            return web.json_response(
                {"error": "REVIEWS_CHANNEL_ID is not configured on bot"},
                status=503,
            )

        channel = guild.get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel):
            return web.json_response(
                {"error": f"Reviews channel {channel_id} not found"},
                status=500,
            )

        try:
            embed, product_url = build_review_embed(payload)
        except (TypeError, ValueError) as exc:
            return web.json_response({"error": f"Invalid review payload: {exc}"}, status=400)

        view = discord.ui.View()
        view.add_item(
            discord.ui.Button(
                label="View Product",
                style=discord.ButtonStyle.link,
                url=product_url,
            )
        )

        msg = await channel.send(
            embed=embed,
            view=view,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        return web.json_response({"ok": True, "messageId": str(msg.id)})

    async def handle_invites_balance(request: web.Request) -> web.Response:
        expected_secret = Config.INTERNAL_API_SECRET
        if not expected_secret:
            return web.json_response({"error": "INTERNAL_API_SECRET is not configured on bot"}, status=503)

        provided_secret = request.headers.get("x-csky-internal-secret", "")
        if not provided_secret or not hmac.compare_digest(provided_secret, expected_secret):
            return web.json_response({"error": "Unauthorized"}, status=401)

        discord_id_raw = (request.query.get("discordId") or "").strip()
        if not re.fullmatch(r"\d{17,20}", discord_id_raw):
            return web.json_response({"error": "Invalid discordId"}, status=400)

        invite_manager = getattr(bot, "invite_manager", None)
        if not invite_manager:
            return web.json_response({"error": "Invite manager is not ready"}, status=503)

        guild_id = Config.GUILD_ID or (getattr(getattr(bot, "guild_obj", None), "id", 0))
        summary = invite_manager.get_user_summary(guild_id, int(discord_id_raw))
        return web.json_response(summary)

    async def handle_invites_spend(request: web.Request) -> web.Response:
        expected_secret = Config.INTERNAL_API_SECRET
        if not expected_secret:
            return web.json_response({"error": "INTERNAL_API_SECRET is not configured on bot"}, status=503)

        provided_secret = request.headers.get("x-csky-internal-secret", "")
        if not provided_secret or not hmac.compare_digest(provided_secret, expected_secret):
            return web.json_response({"error": "Unauthorized"}, status=401)

        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"error": "Invalid JSON body"}, status=400)

        discord_id_raw = _clean_text(payload.get("discordId"), 30)
        if not re.fullmatch(r"\d{17,20}", discord_id_raw):
            return web.json_response({"error": "Invalid discordId"}, status=400)

        try:
            points = int(payload.get("points", 0))
        except (TypeError, ValueError):
            points = 0
        if points <= 0:
            return web.json_response({"error": "Positive integer points required"}, status=400)

        invite_manager = getattr(bot, "invite_manager", None)
        if not invite_manager:
            return web.json_response({"error": "Invite manager is not ready"}, status=503)

        guild_id = Config.GUILD_ID or (getattr(getattr(bot, "guild_obj", None), "id", 0))
        from bot.invites.manager import ClaimCooldownError

        try:
            res = invite_manager.spend_points(
                guild_id=guild_id,
                discord_id=int(discord_id_raw),
                points=points,
                product_id=_clean_text(payload.get("productId"), 80) or "unknown",
                product_slug=_clean_text(payload.get("productSlug"), 120) or "unknown",
                product_title=_clean_text(payload.get("productTitle"), 150) or "Store Product",
                source=_clean_text(payload.get("source"), 30) or "website",
            )
            return web.json_response(
                {
                    "ok": True,
                    "claimId": res["claimId"],
                    "pointsSpent": res["pointsSpent"],
                    "remainingPoints": res["remainingPoints"],
                }
            )
        except ClaimCooldownError as exc:
            return web.json_response(
                {
                    "error": str(exc),
                    "code": "CLAIM_COOLDOWN",
                    "cooldownEndsAt": exc.ends_at,
                },
                status=429,
            )
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)

    async def handle_invites_refund(request: web.Request) -> web.Response:
        expected_secret = Config.INTERNAL_API_SECRET
        if not expected_secret:
            return web.json_response({"error": "INTERNAL_API_SECRET is not configured on bot"}, status=503)

        provided_secret = request.headers.get("x-csky-internal-secret", "")
        if not provided_secret or not hmac.compare_digest(provided_secret, expected_secret):
            return web.json_response({"error": "Unauthorized"}, status=401)

        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"error": "Invalid JSON body"}, status=400)

        claim_id = _clean_text(payload.get("claimId"), 80)
        reason = _clean_text(payload.get("reason"), 120) or "rollback"
        if not claim_id:
            return web.json_response({"error": "claimId is required"}, status=400)

        invite_manager = getattr(bot, "invite_manager", None)
        if not invite_manager:
            return web.json_response({"error": "Invite manager is not ready"}, status=503)

        guild_id = Config.GUILD_ID or (getattr(getattr(bot, "guild_obj", None), "id", 0))
        res = invite_manager.refund_claim(guild_id=guild_id, claim_id=claim_id, reason=reason)
        return web.json_response({"ok": bool(res.get("refunded")), **res})

    async def handle_invites_reset(request: web.Request) -> web.Response:
        expected_secret = Config.INTERNAL_API_SECRET
        if not expected_secret:
            return web.json_response({"error": "INTERNAL_API_SECRET is not configured on bot"}, status=503)

        provided_secret = request.headers.get("x-csky-internal-secret", "")
        if not provided_secret or not hmac.compare_digest(provided_secret, expected_secret):
            return web.json_response({"error": "Unauthorized"}, status=401)

        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"error": "Invalid JSON body"}, status=400)

        discord_id_raw = _clean_text(payload.get("discordId"), 30)
        if not re.fullmatch(r"\d{17,20}", discord_id_raw):
            return web.json_response({"error": "Invalid discordId"}, status=400)

        invite_manager = getattr(bot, "invite_manager", None)
        if not invite_manager:
            return web.json_response({"error": "Invite manager is not ready"}, status=503)

        guild_id = Config.GUILD_ID or (getattr(getattr(bot, "guild_obj", None), "id", 0))
        reason = _clean_text(payload.get("reason"), 160) or "API reset"
        summary = invite_manager.reset_user(
            guild_id=guild_id,
            target_id=int(discord_id_raw),
            actor_id=0,
            reason=reason,
        )
        return web.json_response({"ok": True, **summary})

    async def handle_invites_announce_claim(request: web.Request) -> web.Response:
        expected_secret = Config.INTERNAL_API_SECRET
        if not expected_secret:
            return web.json_response({"error": "INTERNAL_API_SECRET is not configured on bot"}, status=503)

        provided_secret = request.headers.get("x-csky-internal-secret", "")
        if not provided_secret or not hmac.compare_digest(provided_secret, expected_secret):
            return web.json_response({"error": "Unauthorized"}, status=401)

        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"error": "Invalid JSON body"}, status=400)

        discord_id_raw = _clean_text(payload.get("discordId"), 30)
        if not re.fullmatch(r"\d{17,20}", discord_id_raw):
            return web.json_response({"error": "Invalid discordId"}, status=400)
        discord_id = int(discord_id_raw)

        invite_manager = getattr(bot, "invite_manager", None)
        claim_id = _clean_text(payload.get("claimId"), 80)
        order_number = _clean_text(payload.get("orderNumber"), 60) or "CSKY-REWARD"
        license_key = _clean_text(payload.get("licenseKey"), 80)
        if invite_manager and claim_id:
            invite_manager.finalize_claim(
                claim_id=claim_id,
                order_number=order_number,
                license_key=license_key,
            )

        guild = getattr(bot, "guild_obj", None)
        from bot.commands.invites import (
            CSKY_REWARDS_URL,
            build_claim_announcement_embed,
            grant_buyer_role_for_user,
            post_invite_reward_log,
        )

        display_name = discord_id_raw
        if guild:
            member = guild.get_member(discord_id)
            if member:
                display_name = member.display_name
            await grant_buyer_role_for_user(guild, discord_id)

        embed, product_url = build_claim_announcement_embed(
            discord_id=discord_id,
            display_name=display_name,
            product_title=_clean_text(payload.get("productTitle"), 150) or "Store Product",
            product_slug=_clean_text(payload.get("productSlug"), 150),
            order_number=order_number,
            points_spent=int(payload.get("pointsSpent") or 0),
            remaining_points=int(payload.get("remainingPoints") or 0),
            product_image_url=_clean_text(payload.get("productImageUrl"), 500) or None,
            source=_clean_text(payload.get("source"), 30) or "website",
        )
        view = discord.ui.View()
        view.add_item(discord.ui.Button(style=discord.ButtonStyle.link, label="View Product", url=product_url))
        view.add_item(discord.ui.Button(style=discord.ButtonStyle.link, label="Store Rewards", url=CSKY_REWARDS_URL))
        msg = await post_invite_reward_log(guild, embed, view=view)
        return web.json_response({"ok": True, "messageId": str(msg.id) if msg else None})

    app = web.Application()
    app.router.add_get("/health", health)
    app.router.add_get("/internal/invites", handle_invites_balance)
    app.router.add_post("/internal/invites/spend", handle_invites_spend)
    app.router.add_post("/internal/invites/refund", handle_invites_refund)
    app.router.add_post("/internal/invites/reset", handle_invites_reset)
    app.router.add_post("/internal/invites/announce-claim", handle_invites_announce_claim)
    app.router.add_post("/internal/commission", handle_commission)
    app.router.add_post("/internal/purchase", handle_purchase)
    app.router.add_post("/internal/payment", handle_payment)
    app.router.add_post("/internal/review", handle_review)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", Config.INTERNAL_HTTP_PORT)
    await site.start()
    BotLogger.info(f"Internal bot API listening on 0.0.0.0:{Config.INTERNAL_HTTP_PORT}", False)
    return runner
