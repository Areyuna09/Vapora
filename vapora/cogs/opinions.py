"""Opiniones de Vapora: /opinion y "@Vapora ¿qué tal este juego?"."""

from __future__ import annotations

import logging
import random
import re
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from vapora.cogs._autocomplete import suggest_store_games
from vapora.opinions import OpinionError, OpinionRateLimitError
from vapora.permissions import missing_send_permissions
from vapora.ratelimit import slow_down_text
from vapora.steam import ItemKind, ItemRef, SteamError, StoreItem, extract_item_refs
from vapora.ui.opinion_card import build_opinion_card
from vapora.wishlist import resolve_app_id

if TYPE_CHECKING:
    from vapora.bot import VaporaBot

log = logging.getLogger(__name__)

NOT_CONFIGURED = "💤 Las opiniones no están activadas en este momento."
NOT_FOUND = (
    "🤔 No sé de qué juego hablás. Respondé al mensaje del juego mencionándome, "
    "pasame el link o usá `/opinion`."
)
# Si se llegó al límite del plan de la IA, o falló: una excusa, nunca "no tengo tokens".
EXCUSES = (
    "🎮 Uh, me agarraste en el medio de una partida. Preguntame de nuevo en un rato.",
    "☕ Estoy en un break de mate, ya vuelvo. Preguntame en un ratito.",
    "💤 Me quedé dormido después de un maratón de juegos. Preguntame más tarde.",
    "🧉 Se me enfrió el mate y fui a calentar agua. Probá en un rato.",
    "🕹️ Estoy terminando un jefe final, no me desconcentres. Preguntame después.",
    "📦 Ando ordenando mi biblioteca de Steam. Dame un rato y te digo.",
)

# Palabras de la pregunta que se sacan para buscar el nombre del juego en la tienda.
_QUESTION_WORDS = {
    "que", "qué", "onda", "tal", "opinas", "opinás", "opinion", "opinión", "pensas", "pensás",
    "decis", "decís", "vale", "pena", "conviene", "es", "esta", "está", "el", "la", "los", "las",
    "un", "una", "de", "del", "sobre", "como", "cómo", "bueno", "buena", "malo", "juego",
    "comprar", "compro", "me", "lo", "y", "o", "a", "che", "vapora", "recomendas", "recomendás",
}  # fmt: skip
_WORD_RE = re.compile(r"[\w'’:+-]+", re.UNICODE)
MAX_NAME_SEARCHES = 6  # búsquedas en la tienda por pregunta, como mucho


class OpinionsCog(commands.Cog):
    def __init__(self, bot: VaporaBot) -> None:
        self.bot = bot

    # ── /opinion ──────────────────────────────────────────────────────────────

    @app_commands.command(name="opinion", description="Mi opinión de un juego de Steam (escrita con IA)")
    @app_commands.describe(
        juego="Nombre del juego (elegilo de la lista) o link de Steam", pregunta="Algo puntual"
    )
    @app_commands.checks.cooldown(3, 60, key=lambda interaction: interaction.user.id)
    async def opinion(
        self, interaction: discord.Interaction, juego: str, pregunta: str | None = None
    ) -> None:
        if self.bot.opinions is None:
            await interaction.response.send_message(NOT_CONFIGURED, ephemeral=True)
            return
        await interaction.response.defer(thinking=True)
        app_id = await resolve_app_id(juego, self.bot.steam)
        game = await self.bot.steam.get_item(ItemRef.app(app_id)) if app_id else None
        if game is None:
            await interaction.followup.send("🤔 No encontré ese juego en Steam.")
            return
        reply = await self._opinion_reply(game, pregunta)
        if isinstance(reply, str):
            await interaction.followup.send(reply)
        else:
            await interaction.followup.send(embed=reply)

    @opinion.autocomplete("juego")
    async def _suggest_games(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        return await suggest_store_games(self.bot.steam, current)

    # ── @Vapora ───────────────────────────────────────────────────────────────

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot or not is_explicit_mention(message, self.bot.user):
            return
        if missing_send_permissions(message.channel, reply=True):
            return
        if self.bot.opinions is None:
            await self._reply(message, NOT_CONFIGURED)
            return
        limit = self.bot.limits.opinions
        retry_after = limit.retry_after(message.author.id)
        if retry_after:
            if limit.should_warn(message.author.id, retry_after):
                await self._reply(message, slow_down_text(retry_after))
            return
        question = strip_mentions(message.content)
        try:
            game = await self._game_for(message, question)
        except SteamError:
            await self._reply(message, "😕 Steam no está respondiendo. Probá de nuevo en un rato.")
            return
        if game is None:
            await self._reply(message, NOT_FOUND)
            return
        async with message.channel.typing():
            reply = await self._opinion_reply(game, question)
        if isinstance(reply, str):
            await self._reply(message, reply)
            return
        try:
            await message.reply(embed=reply, mention_author=False)
        except discord.HTTPException:
            log.warning("No pude responder la opinión en #%s", message.channel, exc_info=True)

    async def _game_for(self, message: discord.Message, question: str) -> StoreItem | None:
        """El juego del que se habla: link en el mensaje, mensaje respondido o nombre escrito.

        Raises:
            SteamError: si Steam no responde.
        """
        app_id = first_app_id(message)
        if app_id is None and message.reference is not None:
            replied = await self._replied_message(message)
            app_id = first_app_id(replied) if replied is not None else None
        if app_id is None:
            app_id = await self._find_by_name(question)
        return await self.bot.steam.get_item(ItemRef.app(app_id)) if app_id else None

    async def _find_by_name(self, question: str) -> int | None:
        """Busca el juego en la tienda con las variantes de la pregunta, hasta que una exista.

        Raises:
            SteamError: si Steam no responde.
        """
        for name in game_name_candidates(question):
            results = await self.bot.steam.search(name, limit=1)
            if results:
                return results[0].app_id
        return None

    async def _replied_message(self, message: discord.Message) -> discord.Message | None:
        reference = message.reference
        if reference is None:
            return None
        if isinstance(reference.resolved, discord.Message):
            return reference.resolved
        if reference.message_id is None:
            return None
        try:
            return await message.channel.fetch_message(reference.message_id)
        except discord.HTTPException:
            return None

    async def _opinion_reply(self, game: StoreItem, question: str | None) -> discord.Embed | str:
        """La tarjeta con la opinión, o una excusa (texto) si no se pudo."""
        assert self.bot.opinions is not None
        converter = await self.bot.peso_converter()
        try:
            text = await self.bot.opinions.opinion(game, converter.convert(game.price), question)
        except OpinionRateLimitError as error:
            log.info("Límite de opiniones: se puede reintentar en %.0f s", error.retry_after)
            return random.choice(EXCUSES)
        except OpinionError:
            log.warning("No se pudo obtener la opinión de %s", game.name, exc_info=True)
            return random.choice(EXCUSES)
        return build_opinion_card(game, text, await self.bot.current_sale())

    async def _reply(self, message: discord.Message, text: str) -> None:
        try:
            await message.reply(text, mention_author=False)
        except discord.HTTPException:
            log.warning("No pude responder en #%s", message.channel, exc_info=True)


def is_explicit_mention(message: discord.Message, user: discord.abc.User | None) -> bool:
    """Si el mensaje menciona a Vapora escribiendo @Vapora.

    Responderle a un mensaje de Vapora también la "menciona" (por la notificación de la
    respuesta), pero eso no cuenta: solo se opina si la mencionan a propósito.
    """
    if user is None:
        return False
    return f"<@{user.id}>" in message.content or f"<@!{user.id}>" in message.content


def strip_mentions(text: str) -> str:
    return re.sub(r"<@[!&]?\d+>", " ", text).strip()


def first_app_id(message: discord.Message) -> int | None:
    """El primer juego enlazado en un mensaje: en su texto o en sus tarjetas (las de Vapora)."""
    sources = [message.content, *(embed.url or "" for embed in message.embeds)]
    for source in sources:
        apps = [ref.id for ref in extract_item_refs(source) if ref.kind is ItemKind.APP]
        if apps:
            return apps[0]
    return None


def game_name_candidates(question: str) -> list[str]:
    """Posibles nombres del juego en la pregunta, en el orden en que conviene buscarlos.

    Primero, las palabras seguidas que empiezan con mayúscula o número ("Stardew Valley",
    "Hades 2"): suelen ser el nombre. Después, lo que queda sin las palabras típicas de una
    pregunta, sacándole palabras del final de a una ("stardew valley sirve para jugar" ->
    "stardew valley sirve para" -> ...). Como mucho `MAX_NAME_SEARCHES` variantes.
    """
    words = [word for word in _WORD_RE.findall(question) if word.casefold() not in _QUESTION_WORDS]
    candidates: list[str] = []
    run: list[str] = []
    for word in [*words, ""]:  # el "" del final cierra la última racha
        if word[:1].isupper() or word[:1].isdigit():
            run.append(word)
        elif run:
            candidates.append(" ".join(run))
            run = []
    candidates += [" ".join(words[:end]) for end in range(len(words), 0, -1)]
    return list(dict.fromkeys(candidates))[:MAX_NAME_SEARCHES]
