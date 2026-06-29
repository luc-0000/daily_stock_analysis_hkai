# HK.AI throwaway — remove after 2026-08-01
"""Load strategy YAMLs from strategies/ dir and format a brief for the LLM prompt.

Original project: 15 strategies in strategies/*.yaml, each with `instructions:`
natural-language text. We load the instructions + display_name and present them
to the LLM as optional analytical frameworks. LLM picks whichever fits the
market context.

YAML schema (full template in strategies/README.md):
  name, display_name, description, category, instructions
"""
import os
from pathlib import Path


_STRATEGIES_DIR = Path(__file__).parent / "strategies"
_MAX_BRIEF_CHARS = 4000  # Cap so we don't blow the system prompt


def load_strategy_brief() -> str:
    """Concatenate display_name + instructions from each strategy YAML."""
    if not _STRATEGIES_DIR.exists():
        return "(no strategies/ dir found)"

    try:
        import yaml  # PyYAML
    except ImportError:
        # Fallback: extract raw instructions block as plain text
        return _fallback_text_brief()

    lines = []
    total = 0
    for yml_file in sorted(_STRATEGIES_DIR.glob("*.yaml")):
        try:
            with open(yml_file, encoding="utf-8") as f:
                data = yaml.safe_load(f)
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        name = data.get("display_name") or data.get("name") or yml_file.stem
        desc = data.get("description", "")
        instr = data.get("instructions", "").strip()
        if not instr:
            continue
        entry = f"### {name}\n{desc}\n\n{instr}\n"
        if total + len(entry) > _MAX_BRIEF_CHARS:
            entry = entry[: _MAX_BRIEF_CHARS - total] + "\n... (truncated)"
            lines.append(entry)
            break
        lines.append(entry)
        total += len(entry)

    return "\n".join(lines) if lines else "(no strategy instructions found)"


def _fallback_text_brief() -> str:
    """Read raw YAML files as text if PyYAML not installed."""
    lines = []
    total = 0
    for yml_file in sorted(_STRATEGIES_DIR.glob("*.yaml")):
        try:
            text = yml_file.read_text(encoding="utf-8")
        except Exception:
            continue
        if total + len(text) > _MAX_BRIEF_CHARS:
            text = text[: _MAX_BRIEF_CHARS - total] + "\n... (truncated)"
            lines.append(text)
            break
        lines.append(text)
        total += len(text)
    return "\n".join(lines) if lines else "(no strategies found)"
