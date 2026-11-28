from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from fakes import FakeBot, FakeSteam, make_interaction, make_message, sent_kwargs, sent_text
from helpers import make_item

from vapora.cogs.links import LinksCog
from vapora.cogs.opinions import (
    EXCUSES,
    NOT_CONFIGURED,
    NOT_FOUND,
    OpinionsCog,
    game_name_candidates,
    is_explicit_mention,
)
from vapora.opinions import OpinionError, OpinionRateLimitError
from vapora.storage import Database

HOLLOW_KNIGHT = make_item(367520, "Hollow Knight", price_cents=499, image_url="https://img/hk.jpg")
LINK = "https://store.steampowered.com/app/367520/Hollow_Knight/"
VAPORA = "<@999>"


@pytest.fixture
def bot(db: Database) -> FakeBot:
    return FakeBot(db, FakeSteam(HOLLOW_KNIGHT))


@pytest.fixture
def cog(bot: FakeBot) -> OpinionsCog:
    return OpinionsCog(bot)  # type: ignore[arg-type]


def opinion_card(message: MagicMock) -> discord.Embed:
    return sent_kwargs(message.reply)["embed"]


# ── @Vapora ───────────────────────────────────────────────────────────────────


async def test_mention_with_a_link_gives_an_opinion_card(cog: OpinionsCog, bot: FakeBot):
    message = make_message(f"{VAPORA} ¿vale la pena? {LINK}")
    await cog.on_message(message)
    card = opinion_card(message)
    assert card.title == "💬 Hollow Knight"
    assert card.url == HOLLOW_KNIGHT.ref.url
    assert card.description == "Una joya: vale cada peso."
    assert card.thumbnail.url == "https://img/hk.jpg"
    assert card.footer.text is None  # sin pie de página
    assert bot.opinions.asked == [("Hollow Knight", f"¿vale la pena? {LINK}")]  # type: ignore[union-attr]


async def test_replying_to_a_message_with_the_game_link(cog: OpinionsCog):
    replied = make_message(f"miren este {LINK}")
    message = make_message(f"{VAPORA} ¿vale la pena?")
    message.reference = MagicMock(resolved=replied)
    message.reference.resolved.__class__ = discord.Message
    await cog.on_message(message)
    assert opinion_card(message).title == "💬 Hollow Knight"


async def test_replying_to_a_vapora_card(cog: OpinionsCog):
    card = discord.Embed(title="🇦🇷 Hollow Knight", url=HOLLOW_KNIGHT.ref.url)
    replied = make_message("")
    replied.embeds = [card]
    message = make_message(f"{VAPORA} ¿qué tal?")
    message.reference = MagicMock(resolved=None, message_id=123)
    message.channel.fetch_message = AsyncMock(return_value=replied)  # no estaba en caché
    await cog.on_message(message)
    message.channel.fetch_message.assert_awaited_once_with(123)
    assert opinion_card(message).title == "💬 Hollow Knight"


async def test_naming_the_game(cog: OpinionsCog, bot: FakeBot):
    message = make_message(f"{VAPORA} ¿qué onda Hollow Knight?")
    await cog.on_message(message)
    assert opinion_card(message).title == "💬 Hollow Knight"


async def test_unknown_game_explains_how_to_ask(cog: OpinionsCog, bot: FakeBot):
    message = make_message(f"{VAPORA} ¿qué opinás?")
    await cog.on_message(message)
    assert sent_text(message.reply) == NOT_FOUND
    assert bot.opinions.asked == []  # type: ignore[union-attr]


async def test_only_explicit_mentions_count(cog: OpinionsCog, bot: FakeBot):
    """Responderle a una tarjeta de Vapora la notifica, pero no es preguntarle."""
    message = make_message(f"jaja buenísimo {LINK}")
    message.mentions = [bot.user]
    await cog.on_message(message)
    message.reply.assert_not_awaited()


async def test_rate_limit_and_errors_answer_with_an_excuse(cog: OpinionsCog, bot: FakeBot):
    for error in (OpinionRateLimitError(120), OpinionError("caído")):
        bot.opinions.error = error  # type: ignore[union-attr]
        message = make_message(f"{VAPORA} {LINK}")
        message.author.id = id(error)  # cada uno con su propio límite de uso
        await cog.on_message(message)
        text = sent_text(message.reply)
        assert text in EXCUSES
        assert "token" not in text.lower() and "límite" not in text.lower()


async def test_too_many_questions_get_a_single_warning(cog: OpinionsCog, bot: FakeBot):
    messages = [make_message(f"{VAPORA} {LINK}") for _ in range(5)]
    for message in messages:
        message.author.id = 5
        await cog.on_message(message)
    assert [bool(message.reply.await_count) for message in messages] == [True, True, True, True, False]
    assert len(bot.opinions.asked) == 3  # type: ignore[union-attr]
    assert "Más despacio" in sent_text(messages[3].reply)


async def test_without_api_key_it_says_opinions_are_off(cog: OpinionsCog, bot: FakeBot):
    bot.opinions = None
    message = make_message(f"{VAPORA} {LINK}")
    await cog.on_message(message)
    assert sent_text(message.reply) == NOT_CONFIGURED


async def test_link_cards_step_aside_when_vapora_is_asked(bot: FakeBot):
    message = make_message(f"{VAPORA} ¿qué tal? {LINK}")
    await LinksCog(bot).on_message(message)  # type: ignore[arg-type]
    message.reply.assert_not_awaited()  # responde el cog de opiniones, no dos tarjetas


# ── /opinion ──────────────────────────────────────────────────────────────────


async def test_opinion_command(cog: OpinionsCog, bot: FakeBot):
    interaction = make_interaction()
    await cog.opinion.callback(cog, interaction, "app:367520", "¿vale la pena?")
    interaction.response.defer.assert_awaited_once_with(thinking=True)
    assert sent_kwargs(interaction.followup.send)["embed"].title == "💬 Hollow Knight"
    assert bot.opinions.asked == [("Hollow Knight", "¿vale la pena?")]  # type: ignore[union-attr]


async def test_opinion_command_with_an_excuse(cog: OpinionsCog, bot: FakeBot):
    bot.opinions.error = OpinionRateLimitError(30)  # type: ignore[union-attr]
    interaction = make_interaction()
    await cog.opinion.callback(cog, interaction, "app:367520", None)
    assert sent_text(interaction.followup.send) in EXCUSES


async def test_opinion_command_unknown_game_and_without_key(cog: OpinionsCog, bot: FakeBot):
    interaction = make_interaction()
    await cog.opinion.callback(cog, interaction, "juego que no existe", None)
    assert sent_text(interaction.followup.send) == "🤔 No encontré ese juego en Steam."

    bot.opinions = None
    interaction = make_interaction()
    await cog.opinion.callback(cog, interaction, "app:367520", None)
    interaction.response.send_message.assert_awaited_once_with(NOT_CONFIGURED, ephemeral=True)


# ── Ayudantes ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("question", "first"),
    [
        ("¿qué onda Hollow Knight?", "Hollow Knight"),
        ("¿qué onda Stardew Valley? ¿sirve para jugar con amigos?", "Stardew Valley"),
        ("che vale la pena el Hades 2", "Hades 2"),
        ("qué opinás de stardew valley para jugar", "stardew valley para jugar"),
    ],
)
def test_game_name_candidates_start_with_the_likely_name(question: str, first: str):
    assert game_name_candidates(question)[0] == first


def test_game_name_candidates_get_shorter_until_one_word():
    assert game_name_candidates("stardew valley para jugar") == [
        "stardew valley para jugar",
        "stardew valley para",
        "stardew valley",
        "stardew",
    ]


def test_game_name_candidates_are_limited_and_can_be_empty():
    assert len(game_name_candidates("uno dos tres cuatro cinco seis siete ocho nueve")) == 6
    assert game_name_candidates("¿qué tal?") == []


async def test_naming_the_game_inside_a_longer_question(cog: OpinionsCog, bot: FakeBot):
    message = make_message(f"{VAPORA} che, ¿Hollow Knight sirve para jugar de a dos?")
    await cog.on_message(message)
    assert opinion_card(message).title == "💬 Hollow Knight"


def test_explicit_mention_in_both_formats():
    user = MagicMock(id=999)
    assert is_explicit_mention(make_message("<@999> hola"), user)
    assert is_explicit_mention(make_message("<@!999> hola"), user)
    assert not is_explicit_mention(make_message("hola"), user)
    assert not is_explicit_mention(make_message("<@999> hola"), None)
