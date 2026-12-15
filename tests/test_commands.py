import discord
from discord import app_commands
import pytest

from bot.commands.ping import setup_ping_command
from bot.commands.embed import setup_embed_command
from bot.commands.ticket import setup_ticket_command
from bot.commands.order import setup_order_command
from bot.commands.staffapp import setup_staffapp_command
from bot.commands.links import setup_links_command
from bot.commands.store import setup_store_command
from bot.commands.invites import setup_invites_commands
from bot.invites.manager import InviteManager
from unittest.mock import AsyncMock, MagicMock, patch

from bot.main import CSkyBot
from bot.logger import BotLogger


def test_all_commands_registration(tmp_path):
    client = discord.Client(intents=discord.Intents.none())
    tree = app_commands.CommandTree(client)
    guild_target = discord.Object(id=1111724818614722690)

    ticket_mgr = MagicMock()
    invite_mgr = InviteManager(db_path=str(tmp_path / "invites.db"))

    setup_ping_command(tree, guild_target)
    setup_embed_command(tree, guild_target)
    setup_ticket_command(tree, guild_target, ticket_mgr)
    setup_order_command(tree, guild_target, ticket_mgr)
    setup_staffapp_command(tree, guild_target)
    setup_links_command(tree, guild_target)
    setup_store_command(tree, guild_target)
    setup_invites_commands(tree, guild_target, invite_mgr)

    commands = tree.get_commands(guild=guild_target)
    command_names = [cmd.name for cmd in commands]

    assert "ping" in command_names
    assert "embed" in command_names
    assert "invite" not in command_names
    assert "invites" in command_names
    assert "redeem" in command_names
    assert "invites-admin" in command_names
    assert "ticket" in command_names
    assert "order" in command_names
    assert "plugin" not in command_names
    assert "reward" not in command_names
    assert "staffapp" in command_names
    assert "links" in command_names
    assert "status" in command_names
    assert "store" in command_names
    assert "claim-buyer" not in command_names
    assert "license" not in command_names


@pytest.mark.asyncio
async def test_ping_command_response():
    client = discord.Client(intents=discord.Intents.none())
    tree = app_commands.CommandTree(client)
    guild_target = discord.Object(id=1111724818614722690)
    setup_ping_command(tree, guild_target)

    ping_cmd = tree.get_command("ping", guild=guild_target)
    assert ping_cmd is not None

    interaction = MagicMock()
    interaction.client = MagicMock(latency=0.042)
    interaction.response.send_message = AsyncMock()

    await ping_cmd.callback(interaction)
    interaction.response.send_message.assert_awaited_once_with("🏓 **Pong!** (`42ms`)")

    # Fallback when gateway latency is unavailable/NaN
    interaction.client = MagicMock(latency=float("nan"))
    interaction.response.send_message = AsyncMock()
    await ping_cmd.callback(interaction)
    interaction.response.send_message.assert_awaited_once_with("🏓 **Pong!**")


@pytest.mark.asyncio
async def test_sync_commands_clears_stale_global_commands():
    guild_target = discord.Object(id=1111724818614722690)

    bot = CSkyBot(intents=discord.Intents.none())
    bot.ticket_manager = MagicMock()
    dummy_global_cmd = MagicMock()
    dummy_global_cmd.name = "ping"
    dummy_synced_cmd = MagicMock()
    dummy_synced_cmd.name = "ping"

    bot.tree.sync = AsyncMock(side_effect=[[dummy_synced_cmd], []])
    bot.tree.fetch_commands = AsyncMock(return_value=[dummy_global_cmd])
    bot.tree.clear_commands = MagicMock()

    synced = await bot._sync_commands(guild_target)

    assert synced == [dummy_synced_cmd]
    bot.tree.clear_commands.assert_called_once_with(guild=None)
    assert bot.tree.sync.await_count == 2
    assert bot.tree.sync.await_args_list[0].kwargs == {"guild": guild_target}
    assert bot.tree.sync.await_args_list[1].kwargs == {}

    # When no stale global commands exist, global sync should not be called.
    bot2 = CSkyBot(intents=discord.Intents.none())
    bot2.ticket_manager = MagicMock()
    bot2.tree.sync = AsyncMock(return_value=[dummy_synced_cmd])
    bot2.tree.fetch_commands = AsyncMock(return_value=[])
    bot2.tree.clear_commands = MagicMock()

    synced2 = await bot2._sync_commands(guild_target)

    assert synced2 == [dummy_synced_cmd]
    bot2.tree.clear_commands.assert_not_called()
    assert bot2.tree.sync.await_count == 1
    assert bot2.tree.sync.await_args_list[0].kwargs == {"guild": guild_target}


@pytest.mark.asyncio
async def test_on_tree_error_handles_command_not_found():
    bot = CSkyBot(intents=discord.Intents.none())
    await bot.setup_hook()

    interaction = MagicMock()
    interaction.command = None
    interaction.data = {"name": "ping"}
    interaction.response.is_done = MagicMock(return_value=False)
    interaction.response.send_message = AsyncMock()

    err = app_commands.CommandNotFound("ping", [])

    with patch.object(BotLogger, "warn") as mock_warn, patch.object(BotLogger, "error") as mock_error:
        await bot.tree.on_error(interaction, err)

    mock_warn.assert_called_once()
    assert "/ping" in mock_warn.call_args.args[0]
    mock_error.assert_not_called()
    interaction.response.send_message.assert_awaited_once()
    assert interaction.response.send_message.await_args.kwargs.get("ephemeral") is True
