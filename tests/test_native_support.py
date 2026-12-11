"""Test the native PDF capability decision and the LiteLLM inline adapter."""

import base64
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pypdf import PdfWriter

from anki_flashcards.ai import SYSTEM_PROMPT, AISettings
from anki_flashcards.errors import FlashcardError
from anki_flashcards.models import CardBatch
from anki_flashcards.native_pdf import (
    LITELLM_NATIVE_LIMITS,
    NativeLimits,
    _litellm_reads_pdf,
    generate_native_cards,
    native_support,
)

CARD = {"front": "Was ist der Ohmsche Widerstand?", "back": "\\(R = U / I\\)"}


def _pdf(tmp_path: Path, pages: int = 2) -> Path:
    """Write a real PDF with blank pages.

    Args:
        tmp_path: Pytest-provided isolated directory.
        pages: Number of blank pages.

    Returns:
        Path to the written PDF.
    """
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    path = tmp_path / "vorlesung.pdf"
    with path.open("wb") as target:
        writer.write(target)
    return path


def _litellm(monkeypatch: pytest.MonkeyPatch, answer: bool) -> list[str]:
    """Replace the LiteLLM capability lookup and record asked models.

    Args:
        monkeypatch: Pytest fixture.
        answer: What the simulated capability table says.

    Returns:
        The list receiving every model looked up.
    """
    asked: list[str] = []

    def fake(model: str) -> bool:
        """Record the model and return the configured answer.

        Args:
            model: Model identifier looked up.

        Returns:
            The configured answer.
        """
        asked.append(model)
        return answer

    monkeypatch.setattr("anki_flashcards.native_pdf._litellm_reads_pdf", fake)
    return asked


def _completion_recorder(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Replace the LiteLLM completion call and record its arguments.

    Args:
        monkeypatch: Pytest fixture.

    Returns:
        The list receiving the keyword arguments of every call.
    """
    calls: list[dict[str, Any]] = []

    def fake(**kwargs: Any) -> SimpleNamespace:
        """Record the request and answer with one card.

        Args:
            **kwargs: LiteLLM completion arguments.

        Returns:
            A LiteLLM-shaped response with one card.
        """
        calls.append(kwargs)
        message = SimpleNamespace(content=json.dumps({"cards": [CARD]}))
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])

    monkeypatch.setattr("anki_flashcards.ai._completion", fake)
    return calls


@pytest.mark.parametrize(
    ("model", "profile", "table", "basis"),
    [
        ("openai/gpt-6-luna", None, False, "documented"),
        ("gpt-4o", None, False, "documented"),
        ("openai/gpt-7-new", None, True, "litellm"),
        ("anthropic/claude-sonnet-5", None, True, "litellm"),
        ("gemini/gemini-4-carbon", None, True, "litellm"),
        ("gemini/gemini-4-carbon", True, False, "profile"),
    ],
)
def test_native_support_allows_with_its_basis(
    monkeypatch: pytest.MonkeyPatch, model: str, profile: bool | None, table: bool, basis: str
) -> None:
    """A model is allowed from the OpenAI list, LiteLLM metadata, or the profile (R-180).

    Args:
        monkeypatch: Pytest fixture.
        model: Model identifier.
        profile: ``native_pdf`` of the profile.
        table: Simulated LiteLLM answer.
        basis: Expected basis of the decision.
    """
    _litellm(monkeypatch, table)

    support = native_support(model, profile)

    assert (support.allowed, support.basis, support.reason) == (True, basis, "")


@pytest.mark.parametrize(
    ("model", "profile", "reason"),
    [
        ("ollama/llama3.2", True, "No native PDF adapter for provider 'ollama'"),
        ("mistral/mistral-medium-latest", None, "No native PDF adapter for provider 'mistral'"),
        ("openai/gpt-6-luna", False, "switched off"),
        ("anthropic/claude-unknown", None, "set native_pdf: true"),
    ],
)
def test_native_support_refuses_with_reason(
    monkeypatch: pytest.MonkeyPatch, model: str, profile: bool | None, reason: str
) -> None:
    """Providers without adapter, a profile veto, and unconfirmed models are refused.

    Args:
        monkeypatch: Pytest fixture.
        model: Model identifier.
        profile: ``native_pdf`` of the profile.
        reason: Expected part of the explanation.
    """
    _litellm(monkeypatch, False)

    support = native_support(model, profile)

    assert not support.allowed and support.basis == ""
    assert reason in support.reason


def test_documented_openai_models_do_not_consult_litellm(monkeypatch: pytest.MonkeyPatch) -> None:
    """The official OpenAI list decides first, without importing LiteLLM.

    Args:
        monkeypatch: Pytest fixture.
    """
    asked = _litellm(monkeypatch, False)

    assert native_support("openai/gpt-6.2-astra").allowed
    assert asked == []


def test_bundled_litellm_table_answers_known_and_unknown_models() -> None:
    """The real lookup reads LiteLLM's bundled table (tests pin it offline)."""
    assert _litellm_reads_pdf("anthropic/claude-sonnet-4-5")
    assert _litellm_reads_pdf("openai/gpt-4o")
    assert not _litellm_reads_pdf("groq/llama-3.3-70b-versatile")
    assert not _litellm_reads_pdf("gemini/gibt-es-nicht")


def test_litellm_adapter_sends_pdf_inline_with_prompt_and_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Anthropic and Gemini get the PDF as base64 file part and the card schema.

    Args:
        tmp_path: Pytest-provided isolated directory.
        monkeypatch: Pytest fixture.
    """
    _litellm(monkeypatch, True)
    calls = _completion_recorder(monkeypatch)
    path = _pdf(tmp_path)
    settings = AISettings(model="anthropic/claude-sonnet-5", api_key="test", options={"top_p": 1})

    cards = generate_native_cards(path, settings, limit=5, instructions="Kurz.")

    request = calls[0]
    file_part, text_part = request["messages"][1]["content"]
    prefix = "data:application/pdf;base64,"
    assert file_part["file"]["file_data"].startswith(prefix)
    assert base64.b64decode(file_part["file"]["file_data"].removeprefix(prefix)) == (
        path.read_bytes()
    )
    assert file_part["file"]["filename"] == "vorlesung.pdf"
    assert text_part == {"type": "text", "text": "Create at most 5 cards in Deutsch. Kurz."}
    assert request["messages"][0]["content"] == SYSTEM_PROMPT
    assert request["response_format"] is CardBatch
    assert request["model"] == "anthropic/claude-sonnet-5" and request["top_p"] == 1
    assert [card.back for card in cards] == ["\\(R = U / I\\)"]


def test_litellm_adapter_uses_own_system_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An own system prompt replaces the default on the inline path too (R-179).

    Args:
        tmp_path: Pytest-provided isolated directory.
        monkeypatch: Pytest fixture.
    """
    calls = _completion_recorder(monkeypatch)
    settings = AISettings(model="gemini/gemini-4-carbon", native_pdf=True)

    generate_native_cards(_pdf(tmp_path), settings, system_prompt="Eigener Stil.")

    assert calls[0]["messages"][0]["content"] == "Eigener Stil.\n"


def test_too_many_pages_are_refused_before_any_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A PDF above the provider's page limit never reaches the provider.

    Args:
        tmp_path: Pytest-provided isolated directory.
        monkeypatch: Pytest fixture.
    """
    calls = _completion_recorder(monkeypatch)
    settings = AISettings(model="anthropic/claude-sonnet-5", native_pdf=True)

    with pytest.raises(FlashcardError, match="101 pages; this provider accepts at most 100"):
        generate_native_cards(_pdf(tmp_path, pages=101), settings)

    assert calls == []


def test_too_large_pdf_is_refused_before_any_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A PDF above the provider's size limit never reaches the provider.

    Args:
        tmp_path: Pytest-provided isolated directory.
        monkeypatch: Pytest fixture.
    """
    calls = _completion_recorder(monkeypatch)
    monkeypatch.setitem(LITELLM_NATIVE_LIMITS, "gemini", NativeLimits(100, 1_000, "doc"))
    settings = AISettings(model="gemini/gemini-4-carbon", native_pdf=True)

    with pytest.raises(FlashcardError, match="at most 0 MB"):
        generate_native_cards(_pdf(tmp_path), settings)

    assert calls == []


def test_unreadable_pdf_is_a_user_facing_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A broken PDF fails with a clear message instead of a parser traceback.

    Args:
        tmp_path: Pytest-provided isolated directory.
        monkeypatch: Pytest fixture.
    """
    calls = _completion_recorder(monkeypatch)
    path = tmp_path / "kaputt.pdf"
    path.write_bytes(b"kein pdf")
    settings = AISettings(model="anthropic/claude-sonnet-5", native_pdf=True)

    with pytest.raises(FlashcardError, match="Could not read native PDF"):
        generate_native_cards(path, settings)

    assert calls == []


def test_unconfirmed_openai_model_uses_responses_adapter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """OpenAI models allowed by metadata go through the Files/Responses adapter.

    Args:
        tmp_path: Pytest-provided isolated directory.
        monkeypatch: Pytest fixture.
    """
    from tests.test_native_pdf import FakeOpenAIClient

    _litellm(monkeypatch, True)
    batch = CardBatch.model_validate({"cards": [CARD]})
    client = FakeOpenAIClient(response=SimpleNamespace(output_parsed=batch))
    monkeypatch.setattr("anki_flashcards.native_pdf._openai_client", lambda settings: client)

    generate_native_cards(_pdf(tmp_path), AISettings(model="openai/gpt-7-new", api_key="t"))

    assert client.requests[0]["model"] == "gpt-7-new"
    assert client.deleted == ["file-test-123"]
