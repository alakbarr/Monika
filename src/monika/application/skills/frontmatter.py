"""Pure leaf parser for Markdown YAML frontmatter used by skills and memory loaders."""

from __future__ import annotations

import logging
import yaml

logger = logging.getLogger("TradingAgent.Skills.Frontmatter")
_YAML_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def parse_skill_frontmatter(content: str) -> tuple[dict, str]:
    """Parse YAML frontmatter delimited by --- if present (Phase 4.5)."""
    if not content or not content.startswith("---"):
        return {}, content

    parts = content.split("---", 2)
    if len(parts) >= 3:
        raw_yaml = parts[1]
        body = parts[2].lstrip("\r\n")
        try:
            meta = yaml.load(raw_yaml, Loader=_YAML_LOADER) or {}
            if isinstance(meta, dict):
                return meta, body
        except Exception as e:
            logger.debug(f"Failed to parse skill YAML frontmatter: {e}")
            return {}, content
    return {}, content


__all__ = ["parse_skill_frontmatter"]
