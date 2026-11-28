"""Tarjeta con la opinión de Vapora sobre un juego."""

from __future__ import annotations

import discord

from vapora.sales import SteamSale
from vapora.steam import StoreItem
from vapora.ui.style import sale_color

FOOTER = "Opinión escrita con IA a partir de los datos de Steam · puede equivocarse"


def build_opinion_card(game: StoreItem, opinion: str, sale: SteamSale | None = None) -> discord.Embed:
    """La opinión, con el nombre del juego (que lleva a la tienda) y su imagen chica."""
    embed = discord.Embed(
        title=f"💬 {game.name}",
        url=game.ref.url,
        description=opinion,
        color=sale_color(sale),
    )
    if game.image_url:
        embed.set_thumbnail(url=game.image_url)
    embed.set_footer(text=FOOTER)
    return embed
