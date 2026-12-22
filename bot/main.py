import sys
import signal
import asyncio
import discord
from discord import app_commands

from bot.config import Config
from bot.logger import BotLogger
from bot.game.counting import CountingGame
from bot.message.manager import MessageManager
from bot.ticket.manager import TicketManager
from bot.commands import (
    setup_ping_command,
    setup_ticket_command,
    setup_order_command,
    setup_staffapp_command,
    setup_embed_command,
    setup_links_command,
    setup_store_command,
    setup_pay_command,
    setup_invites_commands,
)
from bot.commands.buyer import sync_buyer_role
from bot.commands.invites import handle_invite_button_interaction, post_invite_reward_log
from bot.invites import InviteManager
from bot.internal_api import start_internal_api

class CSkyBot(discord.Client):
    def __init__(self, intents: discord.Intents):
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)
        self.guild_obj: discord.Guild | None = None
        self.ticket_manager: TicketManager | None = None
        self.message_manager: MessageManager | None = None
        self.counting_game: CountingGame | None = None
        self.invite_manager: InviteManager | None = None
        self._internal_api_runner = None
        self._initialized: bool = False

    async def setup_hook(self):
        # Configure global tree error handler
        @self.tree.error
        async def on_tree_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
            cmd_name = interaction.command.name if interaction.command else "unknown"
            if isinstance(error, app_commands.CommandNotFound):
                attempted = (interaction.data or {}).get("name") or cmd_name
                BotLogger.warn(f"Stale/unknown slash command invoked: /{attempted} ({error})", True)
                msg = "⚠️ This command is outdated or not available here. Please refresh Discord and use the server slash command."
                try:
                    if not interaction.response.is_done():
                        await interaction.response.send_message(msg, ephemeral=True)
                    else:
                        await interaction.followup.send(msg, ephemeral=True)
                except Exception:
                    pass
                return

            BotLogger.error(f"Command execution error for /{cmd_name}: {error}", True)
            try:
                if not interaction.response.is_done():
                    await interaction.response.send_message("❌ An internal error occurred while executing this command.", ephemeral=True)
                else:
                    await interaction.followup.send("❌ An internal error occurred while executing this command.", ephemeral=True)
            except Exception:
                pass

    async def _sync_commands(self, guild_target: discord.Object) -> list[app_commands.AppCommand]:
        setup_ping_command(self.tree, guild_target)
        setup_embed_command(self.tree, guild_target)
        setup_ticket_command(self.tree, guild_target, self.ticket_manager)
        setup_order_command(self.tree, guild_target, self.ticket_manager)
        setup_staffapp_command(self.tree, guild_target)
        setup_links_command(self.tree, guild_target)
        setup_store_command(self.tree, guild_target)
        setup_pay_command(self.tree, guild_target)
        if self.invite_manager is not None:
            setup_invites_commands(self.tree, guild_target, self.invite_manager)

        synced = await self.tree.sync(guild=guild_target)

        # Remove any legacy global slash commands so Discord clients never see duplicates like global /ping.
        try:
            stale_global = await self.tree.fetch_commands()
            if stale_global:
                self.tree.clear_commands(guild=None)
                await self.tree.sync()
                BotLogger.info(
                    f"Cleared {len(stale_global)} stale global command(s): {', '.join(cmd.name for cmd in stale_global)}",
                    False,
                )
        except Exception as ex:
            BotLogger.warn(f"Failed to clear stale global commands: {ex}", False)

        return synced

    async def on_ready(self):
        BotLogger.info("Connecting to bot and getting ready...", False)
        BotLogger.info("Setting up bot's presence...", False)

        activity = discord.Activity(type=discord.ActivityType.watching, name="csky.dev | store.csky.dev")
        await self.change_presence(status=discord.Status.dnd, activity=activity)
        BotLogger.info("Bot's presence has set!", False)
        BotLogger.info("Bot is now ready!", False)
        BotLogger.info("Successfully build!", False)

        BotLogger.info("Accessing CSky Developments Server...", False)
        self.guild_obj = self.get_guild(Config.GUILD_ID)
        if not self.guild_obj:
            BotLogger.error("Failed to access CSky Developments Servers. :(", False)
            BotLogger.warn("Disconnecting...", False)
            BotLogger.warn("Bot has crashed! Please check the GUILD_ID in your configuration.", False)
            await self.close()
            sys.exit(1)

        BotLogger.info("Successfully accessed CSky Developments Servers!", False)

        if self._initialized:
            BotLogger.info("Bot reconnected to Discord gateway.", False)
            return

        # Initialize Ticket Manager
        try:
            self.ticket_manager = TicketManager(self.guild_obj)
        except Exception as ex:
            BotLogger.error(f"Failed to initialize ticket manager. :( Error: {ex}", False)
            BotLogger.warn("Bot has crashed! Please check the code of ticket manager.", False)
            await self.close()
            sys.exit(1)

        # Initialize Message Manager
        BotLogger.info("Initializing message manager...", False)
        try:
            self.message_manager = MessageManager()
        except Exception as ex:
            BotLogger.error(f"Failed to initialize message manager. :( Error: {ex}", False)
            BotLogger.warn("Bot has crashed! Please check the code of message manager.", False)
            await self.close()
            sys.exit(1)
        BotLogger.info("Successfully initialized message manager!", False)

        # Load Counting Minigame
        try:
            self.counting_game = CountingGame()
        except Exception as ex:
            BotLogger.error(f"Failed to load counting minigames. :( Error: {ex}", False)
            BotLogger.warn("Bot has crashed! Please check the code of counting minigames game.", False)
            await self.close()
            sys.exit(1)

        # Initialize Invite Rewards Manager
        try:
            self.invite_manager = InviteManager()
            cached_invites = await self.invite_manager.refresh_cache(self.guild_obj)
            BotLogger.info(f"Initialized InviteManager (cached {cached_invites} guild invites).", False)
        except Exception as ex:
            BotLogger.error(f"Failed to initialize invite manager: {ex}", False)
            self.invite_manager = None

        # Register Commands
        BotLogger.info("Registering commands...", False)
        guild_target = discord.Object(id=Config.GUILD_ID)
        try:
            synced = await self._sync_commands(guild_target)
            BotLogger.info(f"Successfully registered {len(synced)} commands for guild {self.guild_obj.name}", False)
        except Exception as ex:
            BotLogger.error(f"Failed register command. :( Error: {ex}", False)
            BotLogger.warn("Bot has crashed! Please check the code for commands.", False)
            await self.close()
            sys.exit(1)
        BotLogger.info("Successfully registered all commands!", False)

        # Set up log channel
        log_channel = self.guild_obj.get_channel(Config.LOG_CHANNEL_ID)
        if isinstance(log_channel, discord.TextChannel):
            BotLogger.set_log_channel(log_channel, asyncio.get_running_loop())

        if self._internal_api_runner is None:
            try:
                self._internal_api_runner = await start_internal_api(self)
            except Exception as ex:
                BotLogger.error(f"Failed to start internal bot API: {ex}", False)

        self._initialized = True
        BotLogger.info("CSky Development's bot is now online!", True)

    async def on_message(self, message: discord.Message):
        if self.message_manager:
            self.message_manager.handle_message(message)
        if self.counting_game:
            await self.counting_game.handle_message(message)

    async def on_message_delete(self, message: discord.Message):
        if self.message_manager:
            self.message_manager.handle_message_delete(message, self.guild_obj)

    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent):
        # Fallback for un-cached raw message deletes
        if self.message_manager:
            self.message_manager.handle_message_delete(payload, self.guild_obj)

    async def on_message_edit(self, before: discord.Message, after: discord.Message):
        if self.message_manager:
            self.message_manager.handle_message_edit(before, after)

    async def _update_member_count(self):
        if not self.guild_obj or not Config.MEMBER_COUNT_CHANNEL_ID:
            return
        channel = self.guild_obj.get_channel(Config.MEMBER_COUNT_CHANNEL_ID)
        if not channel:
            return
        member_count = sum(1 for m in self.guild_obj.members if not m.bot)
        desired_name = f"😎・Members: {member_count}"
        if channel.name != desired_name:
            try:
                await channel.edit(name=desired_name)
            except Exception as ex:
                BotLogger.warn(f"Failed to update member count channel: {ex}", False)

    async def on_invite_create(self, invite: discord.Invite):
        if self.invite_manager and self.guild_obj and getattr(invite.guild, "id", None) == self.guild_obj.id:
            self.invite_manager.on_invite_create(invite)

    async def on_invite_delete(self, invite: discord.Invite):
        if self.invite_manager and self.guild_obj and getattr(invite.guild, "id", None) == self.guild_obj.id:
            self.invite_manager.on_invite_delete(invite)

    async def on_member_join(self, member: discord.Member):
        if not self.guild_obj or member.guild.id != self.guild_obj.id or member.bot:
            return
        if Config.MEMBER_ROLE_ID:
            role = self.guild_obj.get_role(Config.MEMBER_ROLE_ID)
            if role and role not in member.roles:
                try:
                    await member.add_roles(role, reason="Auto member role on join")
                except Exception as ex:
                    BotLogger.warn(f"Failed to add member role to {member.id}: {ex}", False)
        await self._update_member_count()
        await sync_buyer_role(member)

        if self.invite_manager:
            try:
                res = await self.invite_manager.handle_member_join(member)
                outcome = res.get("outcome")
                inviter_id = res.get("inviter_id")
                safe_display = discord.utils.escape_markdown(member.display_name)
                member_label = (
                    f"**{safe_display}** (`@{member.name}`)"
                    if member.display_name != member.name
                    else f"**{safe_display}**"
                )
                if outcome == "valid" and inviter_id:
                    bal = res["balance"]
                    pts = int(bal["availablePoints"])
                    pending = int(bal.get("pendingPoints", 0))
                    stay_hours = int(bal.get("minStayHours", Config.INVITE_MIN_STAY_HOURS))
                    pts_word = "Invite Point" if pts == 1 else "Invite Points"
                    if stay_hours > 0:
                        emb_title = f"Invite Recorded — {stay_hours}h Verification Hold"
                        emb_desc = (
                            f"{member_label} joined using <@{inviter_id}>'s invite.\n"
                            f"<@{inviter_id}> has **`{pts}` {pts_word}** ready and **`{pending}` pending** "
                            f"(unlocks after {stay_hours}h stay)."
                        )
                    else:
                        emb_title = "Invite Verified — +1 Point"
                        emb_desc = (
                            f"{member_label} joined using <@{inviter_id}>'s invite.\n"
                            f"<@{inviter_id}> now has **`{pts}` {pts_word}**."
                        )
                    emb = discord.Embed(
                        title=emb_title,
                        description=emb_desc,
                        color=0x16A34A,
                    )
                    await post_invite_reward_log(self.guild_obj, emb)
                elif outcome in ("fake", "rejoin") and inviter_id:
                    reason_text = (
                        f"account younger than {Config.INVITE_MIN_ACCOUNT_AGE_DAYS} days"
                        if outcome == "fake"
                        else "member already joined previously (re-join)"
                    )
                    emb = discord.Embed(
                        title="Invite Filtered — +0 Points",
                        description=(
                            f"{member_label} joined via <@{inviter_id}>, but no point was awarded "
                            f"({reason_text})."
                        ),
                        color=0xF59E0B,
                    )
                    await post_invite_reward_log(self.guild_obj, emb)
            except Exception as ex:
                BotLogger.warn(f"Invite tracking error on join {member.id}: {ex}", False)

    async def on_member_remove(self, member: discord.Member):
        if not self.guild_obj or member.guild.id != self.guild_obj.id or member.bot:
            return
        await self._update_member_count()

        if self.invite_manager:
            try:
                res = self.invite_manager.record_leave_event(
                    guild_id=self.guild_obj.id,
                    member_id=member.id,
                )
                if res:
                    inviter_id = res["inviter_id"]
                    pts = int(res["balance"]["availablePoints"])
                    pts_word = "Invite Point" if pts == 1 else "Invite Points"
                    safe_display = discord.utils.escape_markdown(member.display_name)
                    member_label = (
                        f"**{safe_display}** (`@{member.name}`)"
                        if member.display_name != member.name
                        else f"**{safe_display}**"
                    )
                    if res.get("was_available"):
                        emb = discord.Embed(
                            title="Invited Member Left — -1 Point",
                            description=(
                                f"{member_label} left the server, deducting `1` unspent point from <@{inviter_id}>.\n"
                                f"<@{inviter_id}> now has **`{pts}` {pts_word}**."
                            ),
                            color=0xEF4444,
                        )
                        await post_invite_reward_log(self.guild_obj, emb)
                    elif res.get("early_leave_after_spend"):
                        BotLogger.warn(
                            f"Early leave alert: member {member.id} left {res.get('hours_stayed', 0):.1f}h after join (already redeemed by inviter {inviter_id}).",
                            True,
                        )
            except Exception as ex:
                BotLogger.warn(f"Invite tracking error on leave {member.id}: {ex}", False)

    async def on_interaction(self, interaction: discord.Interaction):
        # Component interactions (buttons)
        if interaction.type == discord.InteractionType.component:
            if self.invite_manager:
                try:
                    if await handle_invite_button_interaction(interaction, self.invite_manager):
                        return
                except Exception as ex:
                    cid = interaction.data.get("custom_id") if interaction.data else "unknown"
                    BotLogger.error(f"Error handling invite button interaction '{cid}': {ex}", True)
                    try:
                        if not interaction.response.is_done():
                            await interaction.response.send_message("❌ An error occurred processing this action.", ephemeral=True)
                        else:
                            await interaction.followup.send("❌ An error occurred processing this action.", ephemeral=True)
                    except Exception:
                        pass
                    return
            if self.ticket_manager:
                try:
                    await self.ticket_manager.handle_button_interaction(interaction)
                except Exception as ex:
                    cid = interaction.data.get("custom_id") if interaction.data else "unknown"
                    BotLogger.error(f"Error handling button interaction '{cid}': {ex}", True)
                    try:
                        if not interaction.response.is_done():
                            await interaction.response.send_message("❌ An error occurred processing this action.", ephemeral=True)
                        else:
                            await interaction.followup.send("❌ An error occurred processing this action.", ephemeral=True)
                    except Exception:
                        pass

def main():
    BotLogger.rotate_active_logs()
    BotLogger.info("Starting...", False)
    BotLogger.info("Loading configuration...", False)
    Config.load()
    BotLogger.info("Successfully load the bot's configurations.", False)

    intents = discord.Intents.default()
    intents.members = True
    intents.presences = True
    intents.invites = True
    intents.message_content = True
    intents.guild_messages = True

    bot = CSkyBot(intents=intents)

    # Signal handling
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    def handle_exit(*_):
        BotLogger.info("Shutting down bot...", False)
        asyncio.create_task(bot.close())

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, handle_exit)
        except Exception:
            pass

    try:
        loop.run_until_complete(bot.start(Config.TOKEN))
    except KeyboardInterrupt:
        pass
    except Exception as ex:
        BotLogger.error(f"Failed to build the bot. :( Error: {ex}", False)
        BotLogger.warn("Disconnecting...", False)
        BotLogger.warn("Bot has crashed! Please check bot TOKEN in your configuration.", False)
        sys.exit(1)
    finally:
        loop.close()

if __name__ == "__main__":
    main()
