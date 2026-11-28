"""Autocompletado de juegos de la tienda, compartido por los comandos que piden un juego."""

from __future__ import annotations

from discord import app_commands

from vapora.steam import SteamClient, SteamError
from vapora.wishlist import choice_value

MIN_SEARCH_LENGTH = 2
MAX_CHOICE_NAME_LENGTH = 100  # límite de Discord


async def suggest_store_games(steam: SteamClient, current: str) -> list[app_commands.Choice[str]]:
    """Juegos de la tienda que coinciden con lo que se va escribiendo."""
    if len(current.strip()) < MIN_SEARCH_LENGTH or "steampowered.com" in current:
        return []
    try:
        results = await steam.search(current)
    except SteamError:
        return []
    return [game_choice(result.name, result.app_id) for result in results]


def game_choice(name: str, app_id: int) -> app_commands.Choice[str]:
    return app_commands.Choice(name=name[:MAX_CHOICE_NAME_LENGTH], value=choice_value(app_id))
