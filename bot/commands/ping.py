import math
import discord
from discord import app_commands

def setup_ping_command(tree: app_commands.CommandTree, guild: discord.Object):
    @tree.command(name="ping", description="Check bot latency.", guild=guild)
    async def ping_cmd(interaction: discord.Interaction):
        latency = getattr(interaction.client, "latency", None)
        if isinstance(latency, (int, float)) and math.isfinite(latency):
            await interaction.response.send_message(f"🏓 **Pong!** (`{round(latency * 1000)}ms`)")
        else:
            await interaction.response.send_message("🏓 **Pong!**")
