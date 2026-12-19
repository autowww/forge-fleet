"""FinBERT side skill. Probabilities only. No chat completion and no facts."""

from __future__ import annotations


class FinbertRefused(RuntimeError):
    """The FinBERT skill was asked to call a chat model."""


def assert_finbert(bundle) -> None:
    if getattr(bundle, "llm", True):
        raise FinbertRefused("news-reading-finbert refuses a chat completion")
    if getattr(bundle, "classifier", "") != "ProsusAI/finbert":
        raise FinbertRefused("news-reading-finbert requires ProsusAI/finbert")
    if (getattr(bundle, "reduce", {}) or {}).get("route") != "classifier":
        raise FinbertRefused("news-reading-finbert uses the classifier route")


def run_finbert(bundle, sentences: list[str], predict) -> dict:
    """Attach positive, negative, and neutral probabilities. predict maps one sentence to those three."""
    assert_finbert(bundle)
    rows = []
    for index, sentence in enumerate(sentences):
        probs = predict(sentence)
        rows.append(
            {
                "sentence_index": index,
                "positive": float(probs.get("positive") or 0.0),
                "negative": float(probs.get("negative") or 0.0),
                "neutral": float(probs.get("neutral") or 0.0),
            }
        )
    return {"sentiment": rows, "facts": [], "executive": "", "llm": False}
