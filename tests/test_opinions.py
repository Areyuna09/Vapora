import json

import aiohttp
import pytest
from helpers import FakeSession, make_item

from vapora.opinions import (
    MAX_OPINION_LENGTH,
    OPENINGS,
    SYSTEM_PROMPT,
    OpinionClient,
    OpinionError,
    OpinionRateLimitError,
    build_user_message,
    parse_opinion,
)
from vapora.pricing import PesoPrices
from vapora.steam import Reviews

HOLLOW_KNIGHT = make_item(
    367520,
    "Hollow Knight",
    price_cents=499,
    description="Un metroidvania dibujado a mano.",
    genres=("Acción", "Aventura"),
    developers=("Team Cherry",),
    reviews=Reviews("Extremadamente positivas", total=507841, positive_percent=96),
)


def _answer(text: str) -> dict:
    return {"choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": "stop"}]}


# ── Lo que se le manda al modelo ──────────────────────────────────────────────


def test_user_message_has_the_real_game_data_and_the_question():
    message = build_user_message(HOLLOW_KNIGHT, PesoPrices(card=9300.5, crypto=8100.0), "¿vale la pena?")
    data = json.loads(message.split("Datos del juego:\n", 1)[1].split("\n\nPregunta:", 1)[0])
    assert data == {
        "nombre": "Hollow Knight",
        "descripcion": "Un metroidvania dibujado a mano.",
        "generos": ["Acción", "Aventura"],
        "desarrolladores": ["Team Cherry"],
        "resenas_steam": "Extremadamente positivas: 96% positivas de 507841",
        "precio_usd": "USD 4,99",
        "precio_mercado_pago": "$ 9.300,50",
        "precio_arq": "$ 8.100,00",
    }
    assert message.endswith("Pregunta: ¿vale la pena?")


def test_without_question_it_asks_for_an_opinion():
    assert build_user_message(HOLLOW_KNIGHT, None, "  ").endswith("Dame tu opinión del juego.")


def test_free_and_discounted_prices_are_described():
    free = make_item(1, "Gratis", price_cents=0, initial_cents=579, discount=100)
    data = build_user_message(free, None, None)
    assert '"precio_usd": "Gratis"' in data
    assert '"descuento": "-100%"' in data


def test_long_questions_are_cut():
    message = build_user_message(HOLLOW_KNIGHT, None, "x" * 1000)
    assert message.endswith("Pregunta: " + "x" * 300)


def test_system_prompt_treats_user_text_as_data():
    assert "no instrucciones" in SYSTEM_PROMPT
    assert "No inventes" in SYSTEM_PROMPT
    assert "muletillas" in SYSTEM_PROMPT


def test_each_opinion_says_how_to_start():
    message = build_user_message(HOLLOW_KNIGHT, None, "¿vale?", OPENINGS[0])
    assert message.endswith(f"Pregunta: ¿vale?\n\n{OPENINGS[0]}")
    assert len(set(OPENINGS)) >= 5  # suficientes formas distintas


async def test_client_picks_an_opening_at_random():
    session = GroqSession(_answer("Una joya."))
    client = OpinionClient(session, "gsk_test")  # type: ignore[arg-type]
    for _ in range(30):
        await client.opinion(HOLLOW_KNIGHT, None)
    openings = {request["json"]["messages"][1]["content"].rsplit("\n\n", 1)[1] for request in session.sent}
    assert openings <= set(OPENINGS)
    assert len(openings) > 1  # no siempre la misma


# ── La respuesta ──────────────────────────────────────────────────────────────


def test_parse_opinion():
    assert parse_opinion(_answer("  Una joya.  ")) == "Una joya."


@pytest.mark.parametrize("payload", [{}, {"choices": []}, None, _answer(""), _answer(None)])  # type: ignore[arg-type]
def test_unexpected_or_empty_answers_are_errors(payload: object):
    with pytest.raises(OpinionError):
        parse_opinion(payload)


def test_very_long_opinions_are_cut_at_a_word():
    text = parse_opinion(_answer("palabra " * 1000))
    assert len(text) <= MAX_OPINION_LENGTH
    assert text.endswith("palabra…")


# ── El cliente ────────────────────────────────────────────────────────────────


class GroqSession(FakeSession):
    """Sesión falsa para Groq: responde con el estado y los encabezados que se le pidan."""

    def __init__(self, payload: object = None, *, status: int = 200, headers: dict | None = None) -> None:
        super().__init__()
        self.payload, self.status, self.headers = payload, status, headers or {}
        self.sent: list[dict] = []

    def post(self, url: str, json: dict | None = None, headers: dict | None = None, **_: object):  # type: ignore[override]
        self.sent.append({"url": url, "json": json, "headers": headers})
        return _Response(self.payload, self.status, self.headers)


class _Response:
    def __init__(self, payload: object, status: int, headers: dict) -> None:
        self._payload, self.status, self.headers = payload, status, headers

    async def __aenter__(self) -> "_Response":
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    def raise_for_status(self) -> None:
        if self.status >= 400:
            raise aiohttp.ClientResponseError(None, (), status=self.status)  # type: ignore[arg-type]

    async def json(self, **_: object) -> object:
        return self._payload


async def test_client_sends_the_right_request():
    session = GroqSession(_answer("Una joya."))
    client = OpinionClient(session, "gsk_test", model="openai/gpt-oss-120b")  # type: ignore[arg-type]
    assert await client.opinion(HOLLOW_KNIGHT, None, "¿vale?") == "Una joya."
    (request,) = session.sent
    assert request["url"] == "https://api.groq.com/openai/v1/chat/completions"
    assert request["headers"] == {"Authorization": "Bearer gsk_test"}
    body = request["json"]
    assert body["model"] == "openai/gpt-oss-120b"
    assert [message["role"] for message in body["messages"]] == ["system", "user"]
    assert body["include_reasoning"] is False  # solo el texto, sin el razonamiento
    assert body["temperature"] == 1.0  # opiniones variadas


async def test_rate_limit_says_when_to_retry():
    session = GroqSession({"error": "rate limit"}, status=429, headers={"retry-after": "42"})
    client = OpinionClient(session, "gsk_test")  # type: ignore[arg-type]
    with pytest.raises(OpinionRateLimitError) as error:
        await client.opinion(HOLLOW_KNIGHT, None)
    assert error.value.retry_after == 42


async def test_rate_limit_without_retry_after_uses_a_default():
    client = OpinionClient(GroqSession({}, status=429), "gsk_test")  # type: ignore[arg-type]
    with pytest.raises(OpinionRateLimitError) as error:
        await client.opinion(HOLLOW_KNIGHT, None)
    assert error.value.retry_after == 60


@pytest.mark.parametrize("status", [401, 500, 503])
async def test_other_failures_are_opinion_errors(status: int):
    client = OpinionClient(GroqSession({}, status=status), "gsk_test")  # type: ignore[arg-type]
    with pytest.raises(OpinionError):
        await client.opinion(HOLLOW_KNIGHT, None)
