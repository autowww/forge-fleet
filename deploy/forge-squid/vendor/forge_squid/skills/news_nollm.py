"""Zero-model news skill. Selecting /nollm must not call a chat model."""

from __future__ import annotations


class NollmRefused(RuntimeError):
    """The nollm skill was asked to call a model."""


def assert_nollm(bundle) -> None:
    if getattr(bundle, "llm", True):
        raise NollmRefused("news-reading-nollm refuses an LLM call")
    if getattr(bundle, "depends_on", "") != "forge-2b.news-reading":
        raise NollmRefused("news-reading-nollm depends on forge-2b.news-reading")


def run_nollm(bundle, items: list[dict], sentences: list[str]) -> dict:
    """Keep quoted facts. An evidence span that is not in the sentence is a gap."""
    assert_nollm(bundle)
    facts = []
    gaps = []
    for item in items:
        layer = str(item.get("layer") or "")
        index = int(item.get("sentence_index") or 0)
        sentence = sentences[index] if 0 <= index < len(sentences) else ""
        evidence = str(item.get("evidence") or "").strip()
        if layer in {"fact", "claim"} and (not evidence or evidence not in sentence):
            gaps.append({"reason": "evidence_not_in_sentence", "sentence_index": index, "layer": layer})
            continue
        if layer == "fact":
            facts.append(item)
    return {"facts": facts, "gaps": gaps, "llm": False}
