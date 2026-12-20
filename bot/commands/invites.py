"""Discord invite tracking, Invite Points balance, reward redemption, and admin tools."""

from __future__ import annotations

import math
from typing import Any, Optional
import aiohttp
import discord
from discord import app_commands

from bot.config import Config
from bot.embeds.help_embeds import CSKY_STORE_URL, FOOTER_ICON
from bot.invites.manager import InviteManager
from bot.logger import BotLogger
from bot.ticket.manager import is_staff

CSKY_REWARDS_URL = f"{CSKY_STORE_URL}/rewards"
CSKY_PROFILE_URL = f"{CSKY_STORE_URL}/profile"
CSKY_DISCORD_LINK_URL = f"https://auth.csky.dev/api/auth/discord?redirect={CSKY_REWARDS_URL}"


async def fetch_store_rewards_catalog(discord_id: int) -> dict[str, Any] | None:
    if not Config.INTERNAL_API_SECRET:
        return None
    base_url = (Config.STORE_API_URL or CSKY_STORE_URL).rstrip("/")
    headers = {"x-csky-internal-secret": Config.INTERNAL_API_SECRET}
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(
                f"{base_url}/api/internal/rewards/catalog",
                params={"discordId": str(discord_id)},
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=8),
            ) as resp:
                if resp.status != 200:
                    return None
                return await resp.json()
    except Exception as exc:
        BotLogger.warn(f"Failed to fetch store rewards catalog for {discord_id}: {exc}", False)
        return None


async def request_store_reward_grant(
    discord_id: int,
    product_id: str,
    expected_cost: int,
) -> tuple[bool, int, dict[str, Any]]:
    if not Config.INTERNAL_API_SECRET:
        return False, 503, {"error": "INTERNAL_API_SECRET is not configured."}
    base_url = (Config.STORE_API_URL or CSKY_STORE_URL).rstrip("/")
    headers = {
        "Content-Type": "application/json",
        "x-csky-internal-secret": Config.INTERNAL_API_SECRET,
    }
    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(
                f"{base_url}/api/internal/rewards/claim",
                json={
                    "discordId": str(discord_id),
                    "productId": product_id,
                    "expectedCost": expected_cost,
                },
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=10),
            ) as resp:
                data = await resp.json(content_type=None)
                if not isinstance(data, dict):
                    data = {"error": f"Unexpected response ({resp.status})"}
                return resp.status == 200, resp.status, data
    except Exception as exc:
        BotLogger.warn(f"Store reward grant failed for {discord_id}: {exc}", False)
        return False, 503, {"error": "Could not reach store.csky.dev right now. Please try again shortly."}


async def grant_buyer_role_for_user(guild: Optional[discord.Guild], discord_id: int) -> None:
    if not guild or not Config.BUYER_ROLE_ID:
        return
    role = guild.get_role(Config.BUYER_ROLE_ID)
    if not role:
        return
    member = guild.get_member(discord_id)
    if not member:
        try:
            member = await guild.fetch_member(discord_id)
        except Exception:
            return
    if member and role not in member.roles:
        try:
            await member.add_roles(role, reason="Invite Points reward redemption")
        except Exception as exc:
            BotLogger.warn(f"Failed to assign Buyer role after invite claim to {discord_id}: {exc}", False)


def build_claim_announcement_embed(
    *,
    discord_id: int,
    display_name: str,
    product_title: str,
    product_slug: str,
    order_number: str,
    points_spent: int,
    remaining_points: int,
    product_image_url: Optional[str] = None,
    source: str = "discord",
) -> tuple[discord.Embed, str]:
    product_url = f"{CSKY_STORE_URL}/products/{product_slug}" if product_slug else CSKY_REWARDS_URL
    source_label = "Store Rewards" if source == "website" else "Discord /redeem"
    embed = discord.Embed(
        title=f"Invite Reward Claimed — {product_title}",
        url=product_url,
        description=(
            f"<@{discord_id}> (**{display_name}**) unlocked a free license for "
            f"**[{product_title}]({product_url})** using Invite Points!"
        ),
        color=0x16A34A,
    )
    embed.set_author(name="CSky Invite Rewards", url=CSKY_REWARDS_URL, icon_url=FOOTER_ICON)
    embed.add_field(name="Points Redeemed", value=f"`{points_spent} pts`", inline=True)
    embed.add_field(name="Remaining Balance", value=f"`{remaining_points} pts`", inline=True)
    embed.add_field(name="Claimed Via", value=f"`{source_label}`", inline=True)
    embed.add_field(name="Order Reference", value=f"`{order_number}`", inline=False)

    if product_image_url:
        cover = (
            product_image_url
            if product_image_url.startswith(("http://", "https://"))
            else f"{CSKY_STORE_URL}{'' if product_image_url.startswith('/') else '/'}{product_image_url}"
        )
        embed.set_image(url=cover)

    embed.set_footer(text="CSky Rewards • Earn 1 Point per verified invite", icon_url=FOOTER_ICON)
    embed.timestamp = discord.utils.utcnow()
    return embed, product_url


async def post_invite_reward_log(guild: Optional[discord.Guild], embed: discord.Embed, view: Optional[discord.ui.View] = None) -> Optional[discord.Message]:
    if not guild or not Config.INVITE_REWARDS_CHANNEL_ID:
        return None
    channel = guild.get_channel(Config.INVITE_REWARDS_CHANNEL_ID)
    if not isinstance(channel, discord.TextChannel):
        return None
    try:
        return await channel.send(
            embed=embed,
            view=view,
            allowed_mentions=discord.AllowedMentions.none(),
        )
    except Exception as exc:
        BotLogger.warn(f"Failed to send invite reward message: {exc}", False)
        return None


def _discord_ts_relative(iso_ts: Optional[str]) -> Optional[str]:
    if not iso_ts:
        return None
    try:
        from datetime import datetime, timezone

        dt = datetime.fromisoformat(iso_ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return f"<t:{int(dt.timestamp())}:R>"
    except Exception:
        return None


def make_invites_embed(
    target: discord.abc.User,
    summary: dict[str, Any],
    catalog: Optional[dict[str, Any]] = None,
) -> discord.Embed:
    pts = int(summary.get("availablePoints", 0))
    pending = int(summary.get("pendingPoints", 0))
    next_unlock_at = summary.get("nextUnlockAt")
    cooldown_ends_at = summary.get("claimCooldownEndsAt")
    stay_hours = int(summary.get("minStayHours", Config.INVITE_MIN_STAY_HOURS))
    cooldown_hours = int(summary.get("claimCooldownHours", Config.INVITE_CLAIM_COOLDOWN_HOURS))
    verified = int(summary.get("verifiedInvites", 0))
    left = int(summary.get("leftInvites", 0))
    blocked = int(summary.get("fakeBlocked", 0)) + int(summary.get("rejoinBlocked", 0))
    spent = int(summary.get("spentPoints", 0))
    bonus = int(summary.get("bonusPoints", 0))

    linked = bool(catalog and catalog.get("linked"))
    products = (catalog or {}).get("products") or []

    embed = discord.Embed(
        title=f"Invite Points — {target.display_name}",
        url=CSKY_REWARDS_URL,
        description=(
            "Invite real friends to the **CSky Developments** server to earn **1 Point** per verified invite. "
            "Redeem your points for official plugin licenses with `/redeem` or on [store.csky.dev/rewards]"
            f"({CSKY_REWARDS_URL})."
        ),
        color=0x16A34A if pts > 0 else 0x2563EB,
    )
    embed.set_thumbnail(url=target.display_avatar.url)
    avail_text = f"**`{pts}` Points**"
    if pending > 0:
        avail_text += f"\n⏳ `{pending}` pending ({stay_hours}h hold)"
    embed.add_field(name="Available Points", value=avail_text, inline=True)
    embed.add_field(
        name="Store Account",
        value="✅ **Linked**" if linked else f"❌ [Link Discord]({CSKY_DISCORD_LINK_URL})",
        inline=True,
    )
    embed.add_field(name="Points Spent", value=f"`{spent}` pts", inline=True)

    breakdown = (
        f"• Verified Joins: `{verified}`\n"
        f"• Left Server: `{left}`\n"
        f"• Filtered (New/Re-join): `{blocked}`"
    )
    if bonus != 0:
        breakdown += f"\n• Bonus Adjustment: `{bonus:+d}`"
    embed.add_field(name="Invite Breakdown", value=breakdown, inline=False)

    status_lines: list[str] = []
    if pending > 0:
        rel_unlock = _discord_ts_relative(next_unlock_at)
        status_lines.append(
            f"• **Pending Hold (`{stay_hours}h` stay):** `{pending}` invite(s)"
            + (f" — next unlocks {rel_unlock}" if rel_unlock else "")
        )
    if cooldown_ends_at:
        rel_cd = _discord_ts_relative(cooldown_ends_at)
        status_lines.append(
            f"• **Claim Cooldown (`{cooldown_hours}h`):** Next reward available {rel_cd or 'shortly'}"
        )
    if status_lines:
        embed.add_field(name="Verification Hold & Cooldown", value="\n".join(status_lines), inline=False)

    if products:
        lines = []
        for p in products[:6]:
            cost = int(p.get("pointCost", 0))
            if cost <= 0:
                continue
            owned = bool(p.get("alreadyOwned"))
            if owned:
                status = "✅ Owned"
            elif pts >= cost:
                status = "🎁 Ready to Claim"
            else:
                status = f"⏳ {min(pts, cost)}/{cost} pts"
            lines.append(f"• **{p.get('title')}** — `{cost} pts` ({status})")
        if lines:
            embed.add_field(name="Reward Catalog", value="\n".join(lines), inline=False)

    embed.set_footer(
        text=f"Min age: {Config.INVITE_MIN_ACCOUNT_AGE_DAYS}d • Hold: {stay_hours}h • Claim cooldown: {cooldown_hours}h",
        icon_url=FOOTER_ICON,
    )
    embed.timestamp = discord.utils.utcnow()
    return embed


def make_invite_panel_embed(products: Optional[list[dict[str, Any]]] = None) -> discord.Embed:
    embed = discord.Embed(
        title="✦ CSky Invite Rewards",
        url=CSKY_REWARDS_URL,
        description=(
            "Earn **1 Invite Point** per verified invite and unlock free plugin licenses "
            "directly on **[store.csky.dev/rewards](https://store.csky.dev/rewards)**."
        ),
        color=0x1A73E8,
    )
    embed.set_author(
        name="CSky Developments",
        url=CSKY_REWARDS_URL,
        icon_url=FOOTER_ICON,
    )
    embed.set_thumbnail(url=FOOTER_ICON)
    embed.add_field(
        name="▸ How It Works",
        value=(
            "1. Share your server invite link\n"
            "2. Earn **1 Point** per verified member who stays\n"
            "3. Link Discord on **[store.csky.dev/rewards](https://store.csky.dev/rewards)** & claim with `/redeem`"
        ),
        inline=False,
    )
    embed.add_field(
        name="▸ Rules & Commands",
        value=(
            f"• **{Config.INVITE_MIN_ACCOUNT_AGE_DAYS}+ day** accounts  •  **{Config.INVITE_MIN_STAY_HOURS}h** stay hold  •  **{Config.INVITE_CLAIM_COOLDOWN_HOURS}h** claim cooldown\n"
            "• Alts & re-joins blocked  •  Leaving deducts unspent pts\n"
            "• `/invites` — Check your balance  •  `/redeem` — Claim a plugin"
        ),
        inline=False,
    )
    embed.set_image(url=f"{CSKY_STORE_URL}/invite-rewards-banner.png?v=2")
    embed.set_footer(text="CSky Developments • store.csky.dev/rewards", icon_url=FOOTER_ICON)
    return embed


def make_invite_panel_view() -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(
        discord.ui.Button(
            style=discord.ButtonStyle.primary,
            label="✦ Check My Points",
            custom_id="csky_invite_check",
        )
    )
    view.add_item(
        discord.ui.Button(
            style=discord.ButtonStyle.success,
            label="▸ Claim Free License",
            custom_id="csky_invite_claim",
        )
    )
    view.add_item(
        discord.ui.Button(
            style=discord.ButtonStyle.secondary,
            label="★ Leaderboard",
            custom_id="csky_invite_leaderboard",
        )
    )
    view.add_item(
        discord.ui.Button(
            style=discord.ButtonStyle.link,
            label="Store Rewards",
            url=CSKY_REWARDS_URL,
        )
    )
    return view


async def execute_discord_redemption(
    interaction: discord.Interaction,
    invite_manager: InviteManager,
    product_id_or_slug: str,
) -> None:
    if not interaction.guild:
        return

    guild = interaction.guild
    user = interaction.user

    catalog = await fetch_store_rewards_catalog(user.id)
    if catalog is None:
        await interaction.followup.send(
            "❌ Could not reach `store.csky.dev` right now. Please try again shortly.",
            ephemeral=True,
        )
        return

    if not catalog.get("linked"):
        view = discord.ui.View()
        view.add_item(
            discord.ui.Button(
                style=discord.ButtonStyle.link,
                label="Sign In / Link Discord on Store",
                url=CSKY_DISCORD_LINK_URL,
            )
        )
        await interaction.followup.send(
            "⚠️ Your Discord account is not linked to a **CSky Store** account yet.\n"
            "Sign in with Discord once on `store.csky.dev`, then run `/redeem` again so your license can be issued automatically!",
            view=view,
            ephemeral=True,
        )
        return

    products: list[dict[str, Any]] = catalog.get("products") or []
    target_product = next(
        (
            p
            for p in products
            if p.get("id") == product_id_or_slug or p.get("slug") == product_id_or_slug
        ),
        None,
    )
    if not target_product:
        await interaction.followup.send(
            "❌ That product is not available for Invite Points redemption.",
            ephemeral=True,
        )
        return

    if target_product.get("alreadyOwned"):
        await interaction.followup.send(
            f"ℹ️ You already own an active license for **{target_product.get('title')}**! Download it from [your store profile]({CSKY_PROFILE_URL}).",
            ephemeral=True,
        )
        return

    point_cost = int(target_product.get("pointCost", 0))
    if point_cost <= 0:
        await interaction.followup.send(
            "ℹ️ This product is already free to download on `store.csky.dev`.",
            ephemeral=True,
        )
        return

    try:
        spend_res = invite_manager.spend_points(
            guild_id=guild.id,
            discord_id=user.id,
            points=point_cost,
            product_id=str(target_product["id"]),
            product_slug=str(target_product["slug"]),
            product_title=str(target_product["title"]),
            source="discord",
        )
    except ValueError as exc:
        await interaction.followup.send(f"❌ {exc}", ephemeral=True)
        return

    claim_id = spend_res["claimId"]
    remaining_points = int(spend_res["remainingPoints"])

    ok, _status, grant_data = await request_store_reward_grant(
        discord_id=user.id,
        product_id=str(target_product["id"]),
        expected_cost=point_cost,
    )

    if not ok:
        invite_manager.refund_claim(
            guild_id=guild.id,
            claim_id=claim_id,
            reason=str(grant_data.get("code") or grant_data.get("error") or "grant_failed"),
        )
        await interaction.followup.send(
            f"❌ Could not claim reward: {grant_data.get('error', 'Store error')}\nYour points were not deducted.",
            ephemeral=True,
        )
        return

    order_number = str(grant_data.get("orderNumber") or "CSKY-REWARD")
    license_key = str(grant_data.get("licenseKey") or "")
    product_info = grant_data.get("product") or target_product
    product_title = str(product_info.get("title") or target_product["title"])
    product_slug = str(product_info.get("slug") or target_product["slug"])

    invite_manager.finalize_claim(
        claim_id=claim_id,
        order_number=order_number,
        license_key=license_key,
    )

    await grant_buyer_role_for_user(guild, user.id)

    announce_embed, product_url = build_claim_announcement_embed(
        discord_id=user.id,
        display_name=user.display_name,
        product_title=product_title,
        product_slug=product_slug,
        order_number=order_number,
        points_spent=point_cost,
        remaining_points=remaining_points,
        product_image_url=product_info.get("imageUrl"),
        source="discord",
    )
    view = discord.ui.View()
    view.add_item(discord.ui.Button(style=discord.ButtonStyle.link, label="View Product", url=product_url))
    view.add_item(discord.ui.Button(style=discord.ButtonStyle.link, label="Store Rewards", url=CSKY_REWARDS_URL))
    await post_invite_reward_log(guild, announce_embed, view=view)

    reply_embed = discord.Embed(
        title=f"🎉 Unlocked {product_title}!",
        url=product_url,
        description=(
            f"Your license has been added automatically to your linked **CSky Store** account.\n\n"
            f"• **Order:** `{order_number}`\n"
            f"• **License Key:** `{license_key}`\n"
            f"• **Points Spent:** `{point_cost} pts`\n"
            f"• **Remaining Balance:** `{remaining_points} pts`"
        ),
        color=0x16A34A,
    )
    reply_embed.set_footer(text="Download your plugin anytime from store.csky.dev/profile", icon_url=FOOTER_ICON)
    reply_view = discord.ui.View()
    reply_view.add_item(discord.ui.Button(style=discord.ButtonStyle.link, label="Download on Store", url=CSKY_PROFILE_URL))
    await interaction.followup.send(embed=reply_embed, view=reply_view, ephemeral=True)


class RewardSelectView(discord.ui.View):
    def __init__(self, invite_manager: InviteManager, owner_id: int, options: list[discord.SelectOption]):
        super().__init__(timeout=120)
        self.invite_manager = invite_manager
        self.owner_id = owner_id
        select = discord.ui.Select(
            placeholder="Select a plugin reward to claim with Invite Points...",
            options=options[:25],
        )
        select.callback = self._on_select
        self.add_item(select)

    async def _on_select(self, interaction: discord.Interaction):
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("❌ This menu belongs to another user.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        selected_slug = interaction.data["values"][0]
        await execute_discord_redemption(interaction, self.invite_manager, selected_slug)


async def show_claim_picker(interaction: discord.Interaction, invite_manager: InviteManager) -> None:
    if not interaction.guild:
        return
    summary = invite_manager.get_user_summary(interaction.guild.id, interaction.user.id)
    pts = int(summary["availablePoints"])
    pending_pts = int(summary.get("pendingPoints", 0))
    cooldown_ends = summary.get("claimCooldownEndsAt")
    if cooldown_ends:
        rel_cd = _discord_ts_relative(cooldown_ends)
        await interaction.followup.send(
            f"⏳ **Redemption Cooldown Active:** You can claim your next reward {rel_cd or 'shortly'}.",
            ephemeral=True,
        )
        return

    catalog = await fetch_store_rewards_catalog(interaction.user.id)
    if catalog is None:
        await interaction.followup.send(
            "❌ Could not reach `store.csky.dev` right now. Please try again shortly.",
            ephemeral=True,
        )
        return

    if not catalog.get("linked"):
        view = discord.ui.View()
        view.add_item(discord.ui.Button(style=discord.ButtonStyle.link, label="Link Discord on Store", url=CSKY_DISCORD_LINK_URL))
        await interaction.followup.send(
            f"⚠️ You have **`{pts}` Invite Points**, but your Discord account is not linked on `store.csky.dev` yet.\n"
            "Click below to sign in with Discord once so licenses go directly to your account!",
            view=view,
            ephemeral=True,
        )
        return

    products = catalog.get("products") or []
    options: list[discord.SelectOption] = []
    for p in products:
        cost = int(p.get("pointCost", 0))
        if cost <= 0 or p.get("alreadyOwned"):
            continue
        if pts >= cost:
            options.append(
                discord.SelectOption(
                    label=f"{str(p['title'])[:75]} ({cost} pts)",
                    value=str(p["slug"]),
                    description=f"Redeem for {cost} Invite Points • {p.get('category', 'Plugin')}",
                    emoji="🎁",
                )
            )

    if not options:
        pending_note = (
            f" (`{pending_pts}` pending verification hold)" if pending_pts > 0 else ""
        )
        await interaction.followup.send(
            f"You currently have **`{pts}` Invite Points**{pending_note}.\n"
            f"Check `/invites` or visit [store.csky.dev/rewards]({CSKY_REWARDS_URL}) to see remaining points needed.",
            ephemeral=True,
        )
        return

    view = RewardSelectView(invite_manager, interaction.user.id, options)
    await interaction.followup.send(
        f"You have **`{pts}` Invite Points**. Choose a reward below to unlock it on your linked store account:",
        view=view,
        ephemeral=True,
    )


async def handle_invite_button_interaction(
    interaction: discord.Interaction,
    invite_manager: InviteManager,
) -> bool:
    cid = (interaction.data or {}).get("custom_id") if interaction.data else None
    if cid not in ("csky_invite_check", "csky_invite_claim", "csky_invite_leaderboard"):
        return False

    if not interaction.guild:
        await interaction.response.send_message("❌ Server only.", ephemeral=True)
        return True

    await interaction.response.defer(ephemeral=True, thinking=True)

    if cid == "csky_invite_check":
        summary = invite_manager.get_user_summary(interaction.guild.id, interaction.user.id)
        catalog = await fetch_store_rewards_catalog(interaction.user.id)
        embed = make_invites_embed(interaction.user, summary, catalog)
        view = _build_user_invites_view(summary, catalog)
        await interaction.followup.send(embed=embed, view=view, ephemeral=True)
        return True

    if cid == "csky_invite_claim":
        await show_claim_picker(interaction, invite_manager)
        return True

    if cid == "csky_invite_leaderboard":
        board = invite_manager.get_leaderboard(interaction.guild.id, limit=10)
        if not board:
            await interaction.followup.send("No verified invite points recorded yet.", ephemeral=True)
            return True
        lines = [
            f"`#{idx}` <@{row['discordId']}> — **{row['availablePoints']} pts** ({row['verifiedInvites']} verified joins)"
            for idx, row in enumerate(board, start=1)
        ]
        embed = discord.Embed(
            title="CSky Invite Points Leaderboard",
            description="\n".join(lines),
            color=0x2563EB,
        )
        embed.set_footer(text="CSky Developments", icon_url=FOOTER_ICON)
        await interaction.followup.send(embed=embed, ephemeral=True)
        return True

    return False


def _build_user_invites_view(summary: dict[str, Any], catalog: Optional[dict[str, Any]]) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(
        discord.ui.Button(
            style=discord.ButtonStyle.success,
            label="Claim Store Reward",
            emoji="🎁",
            custom_id="csky_invite_claim",
        )
    )
    view.add_item(
        discord.ui.Button(
            style=discord.ButtonStyle.secondary,
            label="Leaderboard",
            emoji="🏆",
            custom_id="csky_invite_leaderboard",
        )
    )
    if catalog and not catalog.get("linked"):
        view.add_item(
            discord.ui.Button(
                style=discord.ButtonStyle.link,
                label="Link Store Account",
                url=CSKY_DISCORD_LINK_URL,
            )
        )
    else:
        view.add_item(
            discord.ui.Button(
                style=discord.ButtonStyle.link,
                label="Open Store Rewards",
                url=CSKY_REWARDS_URL,
            )
        )
    return view


def setup_invites_commands(
    tree: app_commands.CommandTree,
    guild: discord.Object,
    invite_manager: InviteManager,
) -> None:
    @tree.command(
        name="invites",
        description="Check your Discord Invite Points balance and reward progress.",
        guild=guild,
    )
    @app_commands.describe(user="Optional server member to check")
    async def invites_cmd(interaction: discord.Interaction, user: Optional[discord.Member] = None):
        if not interaction.guild:
            await interaction.response.send_message("❌ Server only.", ephemeral=True)
            return
        target = user or interaction.user
        is_self = target.id == interaction.user.id
        await interaction.response.defer(ephemeral=True, thinking=True)

        summary = invite_manager.get_user_summary(interaction.guild.id, target.id)
        catalog = await fetch_store_rewards_catalog(target.id)
        embed = make_invites_embed(target, summary, catalog)
        if is_self:
            view = _build_user_invites_view(summary, catalog)
            await interaction.followup.send(embed=embed, view=view, ephemeral=True)
        else:
            await interaction.followup.send(embed=embed, ephemeral=True)

    @tree.command(
        name="redeem",
        description="Redeem your Invite Points for a free CSky Store plugin license.",
        guild=guild,
    )
    @app_commands.describe(product="Optional store plugin to unlock immediately")
    async def redeem_cmd(interaction: discord.Interaction, product: Optional[str] = None):
        if not interaction.guild:
            await interaction.response.send_message("❌ Server only.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        if product and product.strip():
            await execute_discord_redemption(interaction, invite_manager, product.strip())
        else:
            await show_claim_picker(interaction, invite_manager)

    @redeem_cmd.autocomplete("product")
    async def redeem_autocomplete(interaction: discord.Interaction, current: str):
        catalog = await fetch_store_rewards_catalog(interaction.user.id)
        if not catalog:
            return []
        q = current.strip().lower()
        choices: list[app_commands.Choice[str]] = []
        for p in catalog.get("products") or []:
            cost = int(p.get("pointCost", 0))
            if cost <= 0:
                continue
            title = str(p.get("title") or p.get("slug"))
            slug = str(p.get("slug") or p.get("id"))
            if q and q not in title.lower() and q not in slug.lower():
                continue
            suffix = "Owned" if p.get("alreadyOwned") else f"{cost} pts"
            choices.append(app_commands.Choice(name=f"{title[:75]} ({suffix})", value=slug))
            if len(choices) >= 25:
                break
        return choices

    admin_group = app_commands.Group(
        name="invites-admin",
        description="Manage member Invite Points and post the rewards panel.",
        guild_ids=[guild.id],
        default_permissions=discord.Permissions(manage_guild=True),
    )

    @admin_group.command(name="reset", description="Reset a member's Invite Points to 0.")
    @app_commands.describe(user="Member whose Invite Points should be reset", reason="Optional reason")
    async def admin_reset(
        interaction: discord.Interaction,
        user: discord.Member,
        reason: Optional[str] = "Manual staff reset",
    ):
        if not interaction.guild or not is_staff(interaction.user):
            await interaction.response.send_message("❌ Staff permission required.", ephemeral=True)
            return
        summary = invite_manager.reset_user(
            guild_id=interaction.guild.id,
            target_id=user.id,
            actor_id=interaction.user.id,
            reason=reason or "Manual staff reset",
        )
        BotLogger.info(f"Staff {interaction.user.name} reset invites for {user.name} ({user.id}): {reason}", True)
        await interaction.response.send_message(
            f"✅ Reset Invite Points for {user.mention} to **`{summary['availablePoints']}` pts**.\nReason: `{reason}`",
            ephemeral=True,
        )

    @admin_group.command(name="add", description="Add bonus Invite Points to a member.")
    @app_commands.describe(user="Member to credit", amount="Points to add", reason="Reason")
    async def admin_add(
        interaction: discord.Interaction,
        user: discord.Member,
        amount: app_commands.Range[int, 1, 1000],
        reason: Optional[str] = "Manual staff bonus",
    ):
        if not interaction.guild or not is_staff(interaction.user):
            await interaction.response.send_message("❌ Staff permission required.", ephemeral=True)
            return
        summary = invite_manager.adjust_bonus(
            guild_id=interaction.guild.id,
            target_id=user.id,
            actor_id=interaction.user.id,
            delta=int(amount),
            reason=reason or "Manual staff bonus",
        )
        BotLogger.info(f"Staff {interaction.user.name} added +{amount} invite pts to {user.name} ({user.id}): {reason}", True)
        await interaction.response.send_message(
            f"✅ Added **`+{amount}`** Invite Points to {user.mention}. New balance: **`{summary['availablePoints']}` pts**.",
            ephemeral=True,
        )

    @admin_group.command(name="remove", description="Remove Invite Points from a member.")
    @app_commands.describe(user="Member to deduct from", amount="Points to remove", reason="Reason")
    async def admin_remove(
        interaction: discord.Interaction,
        user: discord.Member,
        amount: app_commands.Range[int, 1, 1000],
        reason: Optional[str] = "Manual staff deduction",
    ):
        if not interaction.guild or not is_staff(interaction.user):
            await interaction.response.send_message("❌ Staff permission required.", ephemeral=True)
            return
        summary = invite_manager.adjust_bonus(
            guild_id=interaction.guild.id,
            target_id=user.id,
            actor_id=interaction.user.id,
            delta=-int(amount),
            reason=reason or "Manual staff deduction",
        )
        BotLogger.info(f"Staff {interaction.user.name} removed -{amount} invite pts from {user.name} ({user.id}): {reason}", True)
        await interaction.response.send_message(
            f"✅ Removed **`{amount}`** Invite Points from {user.mention}. New balance: **`{summary['availablePoints']}` pts**.",
            ephemeral=True,
        )

    @admin_group.command(name="inspect", description="Inspect a member's invite verification history and claims.")
    @app_commands.describe(user="Member to inspect")
    async def admin_inspect(interaction: discord.Interaction, user: discord.Member):
        if not interaction.guild or not is_staff(interaction.user):
            await interaction.response.send_message("❌ Staff permission required.", ephemeral=True)
            return
        info = invite_manager.inspect_user(interaction.guild.id, user.id)
        cd_rel = _discord_ts_relative(info.get("claimCooldownEndsAt"))
        cd_part = f" • **Cooldown Ends:** {cd_rel}" if cd_rel else ""
        embed = discord.Embed(
            title=f"Invite Audit — {user.display_name}",
            description=(
                f"**Available:** `{info['availablePoints']} pts` • **Pending Hold:** `{info.get('pendingPoints', 0)} pts` • "
                f"**Verified Joins:** `{info['verifiedInvites']}` • "
                f"**Left:** `{info['leftInvites']}` • **Fake/Rejoin Blocked:** `{info['fakeBlocked']}/{info['rejoinBlocked']}` • "
                f"**Spent:** `{info['spentPoints']}` • **Resets:** `{info['resetCount']}`{cd_part}"
            ),
            color=0x1A73E8,
        )
        recent_members = info.get("recentMembers") or []
        if recent_members:
            lines = [
                f"• <@{m['member_id']}> — `{m['status']}/{m['credit_state']}` (`{m.get('invite_code') or 'unknown'}`)"
                for m in recent_members[:8]
            ]
            embed.add_field(name="Recent Invited Members", value="\n".join(lines), inline=False)
        recent_claims = info.get("recentClaims") or []
        if recent_claims:
            clines = [
                f"• **{c['productTitle']}** (`-{c['pointsSpent']} pts`) • `{c['orderNumber']}` via `{c['source']}`"
                for c in recent_claims
            ]
            embed.add_field(name="Recent Claims", value="\n".join(clines), inline=False)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @admin_group.command(name="panel", description="Post the interactive Invite Rewards panel to a channel.")
    @app_commands.describe(channel="Target channel (defaults to #invite-rewards)")
    async def admin_panel(interaction: discord.Interaction, channel: Optional[discord.TextChannel] = None):
        if not interaction.guild or not is_staff(interaction.user):
            await interaction.response.send_message("❌ Staff permission required.", ephemeral=True)
            return
        target_ch = channel or interaction.guild.get_channel(Config.INVITE_REWARDS_CHANNEL_ID)
        if not isinstance(target_ch, discord.TextChannel):
            await interaction.response.send_message("❌ Invite rewards channel not found.", ephemeral=True)
            return
        msg = await target_ch.send(embed=make_invite_panel_embed(), view=make_invite_panel_view())
        await interaction.response.send_message(
            f"✅ Invite Rewards panel posted in {target_ch.mention} (`{msg.id}`).",
            ephemeral=True,
        )

    tree.add_command(admin_group)
