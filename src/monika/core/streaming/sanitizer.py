"""
Text Sanitizer, Unicode Box-Drawing Table Renderer, and Telegram HTML Converter.
Canonical pure patterns for stripping emojis/emoticons, converting Markdown (including
tables, lists, blockquotes, links, strikethrough) to valid Telegram ParseMode.HTML,
and balancing/splitting HTML safely across Telegram's 4096-character limit.
"""

from __future__ import annotations

from datetime import UTC, datetime
import html
import math
import re
from typing import Any, Optional, Sequence

EMOJI_PATTERN = re.compile(
    "["
    "\U0001f600-\U0001f64f"  # Emoticons
    "\U0001f300-\U0001f5ff"  # Symbols & Pictographs
    "\U0001f680-\U0001f6ff"  # Transport & Map
    "\U0001f700-\U0001f77f"  # Alchemical Symbols
    "\U0001f780-\U0001f7ff"  # Geometric Shapes Extended
    "\U0001f800-\U0001f8ff"  # Supplemental Arrows-C
    "\U0001f900-\U0001f9ff"  # Supplemental Symbols
    "\U0001fa00-\U0001fa6f"  # Chess / Symbols
    "\U0001fa70-\U0001faff"  # Symbols and Pictographs Extended-A
    "\U00002700-\U000027bf"  # Dingbats
    "\U00002600-\U000026ff"  # Miscellaneous Symbols
    "\U00002300-\U000023ff"  # Misc Technical
    "\U00002b50-\U00002b55"  # Stars / Circles
    "\U0001f1e6-\U0001f1ff"  # Flags
    "\U0000fe00-\U0000fe0f"  # Variation Selectors
    "\U0000200d"  # Zero-Width Joiner (ZWJ)
    "]+",
    flags=re.UNICODE,
)

ASCII_EMOTICON_PATTERN = re.compile(
    r"(?:(?<=^)|(?<=\s))(?:[:;=8]-?[)D(\]pP3/\\oO@*sS]|\^_\^|\^\^|-_-|[xX]_[xX]|<3|XD|xd)(?:(?=$)|(?=[\s.,!?]))"
)

_VOID_TAGS = frozenset({"br", "hr", "img"})
_HTML_TAG_TOKEN_RE = re.compile(r"<\s*(/?)\s*([a-zA-Z0-9-]+)((?:\s+[^>]*)?)>")
_VALID_TG_TAG_RE = re.compile(
    r"</?(?:b|strong|i|em|u|ins|s|strike|del|span|tg-spoiler|code|pre|blockquote)(?:\s+[^>]*)?>|"
    r"</?a(?:\s+href=['\"][^'\"]*['\"])?>",
    re.IGNORECASE,
)
_PRE_HTML_RE = re.compile(r"<pre(?:\s+[^>]*)?>([\s\S]*?)</pre>", re.IGNORECASE)
_FENCED_CODE_RE = re.compile(r"```(?:[a-zA-Z0-9_-]+\n)?([\s\S]*?)```")
_MD_SEP_CELL_RE = re.compile(r"^:?-{2,}:?$")
_RAW_AMP_RE = re.compile(r"&(?!amp;|lt;|gt;|quot;|#x?[0-9a-fA-F]+;)")


def _escape_raw_html(text: str) -> str:
    """Escape raw &, <, > without double-escaping existing valid HTML entities."""
    return _RAW_AMP_RE.sub("&amp;", text).replace("<", "&lt;").replace(">", "&gt;")


def _strip_emojis_preserving_whitespace(text: str) -> str:
    """Strip Unicode emojis and ASCII emoticons without altering alignment whitespace."""
    if not text:
        return ""
    from monika.core.native.rust_bridge import strip_unicode_emojis_utf8

    cleaned = strip_unicode_emojis_utf8(text)
    if cleaned is None:
        cleaned = EMOJI_PATTERN.sub("", text)
    return ASCII_EMOTICON_PATTERN.sub("", cleaned)


def strip_emojis_and_emoticons(text: str) -> str:
    """
    Remove all Unicode emojis and text-based ASCII emoticons from text.
    Preserves all numbers, math operators, prices, and punctuation.
    """
    if not text:
        return ""
    text = _strip_emojis_preserving_whitespace(text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r" +(?=\n)", "", text)
    text = re.sub(r"(?<=\n) +", "", text)
    return text.strip()


def render_unicode_table(
    headers: Sequence[str],
    rows: Sequence[Sequence[str]],
    *,
    align: Optional[Sequence[str]] = None,
) -> str:
    """Render a crisp, fixed-width Unicode box-drawing table suitable for Telegram <pre> blocks."""
    clean_headers = [strip_emojis_and_emoticons(str(h)) for h in headers]
    if not clean_headers:
        return ""
    col_count = len(clean_headers)
    clean_rows: list[list[str]] = []
    for row in rows:
        cells = [strip_emojis_and_emoticons(str(c)) for c in row[:col_count]]
        if len(cells) < col_count:
            cells.extend([""] * (col_count - len(cells)))
        clean_rows.append(cells)

    col_align: list[str] = []
    for idx in range(col_count):
        raw_a = str(align[idx]).lower() if align and idx < len(align) else "l"
        col_align.append(raw_a if raw_a in ("l", "r", "c") else "l")

    widths = [len(h) for h in clean_headers]
    for row in clean_rows:
        for idx, cell in enumerate(row):
            if len(cell) > widths[idx]:
                widths[idx] = len(cell)

    def _fmt_cell(val: str, width: int, mode: str) -> str:
        if mode == "r":
            return val.rjust(width)
        if mode == "c":
            return val.center(width)
        return val.ljust(width)

    def _fmt_row(cells: Sequence[str]) -> str:
        inner = " │ ".join(_fmt_cell(cells[i], widths[i], col_align[i]) for i in range(col_count))
        return f"│ {inner} │"

    top = "┌" + "┬".join("─" * (w + 2) for w in widths) + "┐"
    mid = "├" + "┼".join("─" * (w + 2) for w in widths) + "┤"
    bot = "└" + "┴".join("─" * (w + 2) for w in widths) + "┘"

    lines = [top, _fmt_row(clean_headers), mid]
    for row in clean_rows:
        lines.append(_fmt_row(row))
    lines.append(bot)
    return "\n".join(lines)


def _split_md_table_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def _parse_md_alignment(sep_cells: list[str]) -> Optional[list[str]]:
    if not sep_cells:
        return None
    aligns: list[str] = []
    for cell in sep_cells:
        compact = cell.replace(" ", "")
        if not _MD_SEP_CELL_RE.match(compact):
            return None
        if compact.startswith(":") and compact.endswith(":"):
            aligns.append("c")
        elif compact.endswith(":"):
            aligns.append("r")
        else:
            aligns.append("l")
    return aligns


def _convert_markdown_tables(text: str, pre_blocks: list[str]) -> str:
    """Detect Markdown pipe tables and replace them with <pre> Unicode box-drawing placeholders."""
    lines = text.split("\n")
    out: list[str] = []
    i = 0
    n = len(lines)
    while i < n:
        if i + 1 < n and "|" in lines[i] and "|" in lines[i + 1]:
            header_cells = _split_md_table_row(lines[i])
            sep_cells = _split_md_table_row(lines[i + 1])
            aligns = _parse_md_alignment(sep_cells) if len(header_cells) == len(sep_cells) and header_cells else None
            if aligns is not None:
                body_rows: list[list[str]] = []
                j = i + 2
                while j < n and "|" in lines[j] and lines[j].strip():
                    body_rows.append(_split_md_table_row(lines[j]))
                    j += 1
                table_str = render_unicode_table(header_cells, body_rows, align=aligns)
                pre_blocks.append(table_str)
                out.append(f"___PRE_BLOCK_{len(pre_blocks) - 1}___")
                i = j
                continue
        out.append(lines[i])
        i += 1
    return "\n".join(out)


def balance_telegram_html_chunk(chunk: str) -> tuple[str, str]:
    """
    Balance unclosed HTML tags in a split chunk, preserving opening tag attributes
    (such as <blockquote expandable> or <a href="...">).
    Returns (balanced_chunk, reopen_prefix_for_next_chunk).
    """
    stack: list[tuple[str, str]] = []
    for m in _HTML_TAG_TOKEN_RE.finditer(chunk):
        is_close = bool(m.group(1))
        tag_name = m.group(2).lower()
        attrs = m.group(3) or ""
        if tag_name in _VOID_TAGS:
            continue
        if not is_close:
            stack.append((tag_name, f"<{tag_name}{attrs}>"))
        else:
            for idx in range(len(stack) - 1, -1, -1):
                if stack[idx][0] == tag_name:
                    stack.pop(idx)
                    break
    if not stack:
        return chunk, ""
    close_suffix = "".join(f"</{name}>" for name, _ in reversed(stack))
    reopen_prefix = "".join(open_tag for _, open_tag in stack)
    return chunk + close_suffix, reopen_prefix


def balance_telegram_html(html_text: str) -> str:
    """Close any unclosed Telegram HTML tags cleanly."""
    if not html_text:
        return ""
    balanced, _ = balance_telegram_html_chunk(html_text)
    return balanced


def _safe_html_cut_index(text: str, max_len: int) -> int:
    """Find a split index <= max_len that avoids cutting inside an HTML tag or entity."""
    split_at = text.rfind("\n\n", 0, max_len)
    if split_at != -1 and split_at >= max_len // 2:
        cut = split_at + 2
    else:
        split_at = text.rfind("\n", 0, max_len)
        if split_at != -1 and split_at >= max_len // 3:
            cut = split_at + 1
        else:
            split_at = text.rfind(" ", 0, max_len)
            cut = split_at + 1 if (split_at != -1 and split_at >= max_len // 3) else max_len

    # Avoid splitting in the middle of an HTML tag (<...>)
    last_lt = text.rfind("<", 0, cut)
    last_gt = text.rfind(">", 0, cut)
    if last_lt > last_gt and last_lt > 0:
        cut = last_lt
    return cut


def split_telegram_html(html_text: str, max_len: int = 4096) -> list[str]:
    """Split Telegram HTML text into balanced chunks strictly respecting max_len."""
    if not html_text:
        return []
    if len(html_text) <= max_len:
        return [balance_telegram_html(html_text)]

    # Reserve room for closing tags appended during chunk balancing
    effective_limit = max(64, max_len - 96)
    chunks: list[str] = []
    remaining = html_text
    while remaining:
        if len(remaining) <= max_len:
            chunks.append(balance_telegram_html(remaining))
            break
        cut = _safe_html_cut_index(remaining, effective_limit)
        head = remaining[:cut].rstrip()
        tail = remaining[cut:].lstrip()
        balanced_head, reopen_prefix = balance_telegram_html_chunk(head)
        chunks.append(balanced_head)
        remaining = f"{reopen_prefix}{tail}" if tail else ""
    return chunks


def _convert_markdown_blockquotes(content: str) -> str:
    """Group consecutive Markdown blockquote lines (&gt; ...) into Telegram <blockquote> blocks."""
    lines = content.split("\n")
    out: list[str] = []
    quote_buf: list[str] = []

    def _flush() -> None:
        if quote_buf:
            out.append("<blockquote>" + "\n".join(quote_buf) + "</blockquote>")
            quote_buf.clear()

    for line in lines:
        m = re.match(r"^&gt;\s?(.*)$", line)
        if m:
            quote_buf.append(m.group(1))
        else:
            _flush()
            out.append(line)
    _flush()
    return "\n".join(out)


def sanitize_telegram_html(text: str) -> str:
    """
    Safely converts Markdown/plain-text/HTML into Telegram ParseMode.HTML compliant markup,
    preserving <pre> alignment and Unicode box-drawing tables while guaranteeing zero emojis.
    """
    if not text:
        return ""

    # Step 1: Extract existing <pre>...</pre> and fenced ```...``` blocks BEFORE whitespace cleanup
    pre_blocks: list[str] = []

    def _save_raw_pre(match: re.Match) -> str:
        pre_blocks.append(html.unescape(_strip_emojis_preserving_whitespace(match.group(1))).strip("\r\n"))
        return f"___PRE_BLOCK_{len(pre_blocks) - 1}___"

    def _save_fenced_pre(match: re.Match) -> str:
        pre_blocks.append(_strip_emojis_preserving_whitespace(match.group(1)).strip("\r\n"))
        return f"___PRE_BLOCK_{len(pre_blocks) - 1}___"

    content = _PRE_HTML_RE.sub(_save_raw_pre, text)
    content = _FENCED_CODE_RE.sub(_save_fenced_pre, content)

    # Step 2: Convert Markdown pipe tables into <pre> Unicode box-drawing tables
    content = _convert_markdown_tables(content, pre_blocks)

    # Step 3: Clean emojis/emoticons & whitespace on non-<pre> body
    content = strip_emojis_and_emoticons(content)

    # Step 4: Temporarily extract inline code (`...`)
    code_blocks: list[str] = []

    def _save_code(match: re.Match) -> str:
        code_blocks.append(match.group(1))
        return f"___CODE_BLOCK_{len(code_blocks) - 1}___"

    content = re.sub(r"`([^`\n]+)`", _save_code, content)

    # Step 5: Protect existing valid Telegram HTML tags before escaping raw HTML
    valid_tags: list[str] = []

    def _save_tag(match: re.Match) -> str:
        valid_tags.append(match.group(0))
        return f"___TGTAG_{len(valid_tags) - 1}___"

    content = _VALID_TG_TAG_RE.sub(_save_tag, content)

    # Step 6: Escape raw HTML characters in body (&, <, >) without double-escaping valid entities
    content = _escape_raw_html(content)

    # Step 7: Markdown headers (# Header -> <b>Header</b>)
    content = re.sub(r"(?m)^#{1,6}\s*(.+?)\s*$", r"<b>\1</b>", content)

    # Step 8: Markdown blockquotes (> text -> <blockquote>text</blockquote>)
    content = _convert_markdown_blockquotes(content)

    # Step 9: Markdown bullet lists (* item / - item -> • item) BEFORE bold/italic parsing
    content = re.sub(r"(?m)^[ \t]*[\*\-]\s+(.+)$", r"• \1", content)

    # Step 10: Strikethrough (~~text~~) and Markdown links ([label](https://...))
    content = re.sub(r"~~(.+?)~~", r"<s>\1</s>", content)
    content = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", r'<a href="\2">\1</a>', content)

    # Step 11: Bold (**text** and isolated *text*)
    content = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", content)
    content = re.sub(r"(?<![\w*])\*([^\n*]+?)\*(?![\w*])", r"<b>\1</b>", content)

    # Step 12: Italic (_text_) — skip snake_case identifiers
    content = re.sub(r"(?<![\w_])_([^\n_]+?)_(?![\w_])", r"<i>\1</i>", content)

    # Step 13: Clean excessive empty lines
    content = re.sub(r"\n{3,}", "\n\n", content)

    # Step 14: Restore inline code blocks
    for i, code_text in enumerate(code_blocks):
        escaped_code = html.escape(code_text, quote=False)
        content = content.replace(f"___CODE_BLOCK_{i}___", f"<code>{escaped_code}</code>")

    # Step 15: Restore pre blocks (preserving exact spacing & alignment)
    for i, pre_text in enumerate(pre_blocks):
        escaped_pre = html.escape(pre_text, quote=False)
        content = content.replace(f"___PRE_BLOCK_{i}___", f"<pre>{escaped_pre}</pre>")

    # Step 16: Restore valid Telegram HTML tags
    for i, tag_str in enumerate(valid_tags):
        content = content.replace(f"___TGTAG_{i}___", tag_str)

    return balance_telegram_html(content.strip())


_INDEX_PREFIXES = ("US500", "US100", "US30", "JP225", "DE30", "UK100", "EU50", "FR40", "AU200", "HK50", "USTEC", "SPX")
_COMMODITY_PREFIXES = ("XAU", "XAG", "XTI", "XBR", "WTI", "BRENT")
_CRYPTO_PREFIXES = ("BTC", "ETH", "SOL", "XRP", "BNB")


def format_human_utc(raw: Any, *, now: Optional[datetime] = None) -> str:
    """Format an ISO timestamp or datetime into human-friendly UTC with relative age."""
    if raw is None or raw == "":
        return "N/A"
    dt: Optional[datetime] = None
    if isinstance(raw, datetime):
        dt = raw
    elif isinstance(raw, str):
        try:
            dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
        except ValueError:
            return raw.strip()
    else:
        return str(raw)

    dt_utc = dt.astimezone(UTC) if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
    ref = (
        now.astimezone(UTC)
        if (now is not None and now.tzinfo is not None)
        else (now.replace(tzinfo=UTC) if now is not None else datetime.now(UTC))
    )
    delta_s = int((ref - dt_utc).total_seconds())
    base = dt_utc.strftime("%d %b %Y, %H:%M UTC")
    if delta_s < 0:
        return base
    if delta_s < 60:
        rel = "just now"
    elif delta_s < 3600:
        rel = f"{delta_s // 60}m ago"
    elif delta_s < 86400:
        rel = f"{delta_s // 3600}h ago"
    else:
        rel = f"{delta_s // 86400}d ago"
    return f"{base} ({rel})"


def format_signed_usd(amount: Any) -> str:
    """Format a USD currency amount with leading sign before '$' (+$0.00 / -$12.34)."""
    try:
        val = float(amount or 0.0)
    except TypeError, ValueError:
        return "$0.00"
    if not math.isfinite(val):
        return "$0.00"
    return f"+${val:,.2f}" if val >= 0 else f"-${abs(val):,.2f}"


def format_instrument_price(symbol: str, price: Any) -> str:
    """Format price/SL levels with instrument-appropriate decimal precision."""
    if price is None:
        return "-"
    try:
        val = float(price)
    except TypeError, ValueError:
        return str(price)
    if not math.isfinite(val):
        return "-"
    sym = (symbol or "").upper()
    if sym.startswith(_INDEX_PREFIXES) or sym.startswith(_COMMODITY_PREFIXES) or sym.startswith(_CRYPTO_PREFIXES):
        return f"{val:,.2f}"
    if sym.endswith("JPY"):
        return f"{val:,.3f}"
    return f"{val:.5f}"


def format_grouped_universe(symbols: Sequence[str]) -> str:
    """Group an asset universe by asset class for compact expandable display."""
    indices: list[str] = []
    commodities: list[str] = []
    crypto: list[str] = []
    fx: list[str] = []
    for raw_sym in symbols:
        sym = str(raw_sym).strip().upper()
        if not sym:
            continue
        if sym.startswith(_INDEX_PREFIXES):
            indices.append(sym)
        elif sym.startswith(_COMMODITY_PREFIXES):
            commodities.append(sym)
        elif sym.startswith(_CRYPTO_PREFIXES):
            crypto.append(sym)
        else:
            fx.append(sym)
    parts: list[str] = []
    if indices:
        parts.append(f"<b>Indices ({len(indices)}):</b> {', '.join(indices)}")
    if commodities:
        parts.append(f"<b>Metals &amp; Energy ({len(commodities)}):</b> {', '.join(commodities)}")
    if crypto:
        parts.append(f"<b>Crypto ({len(crypto)}):</b> {', '.join(crypto)}")
    if fx:
        parts.append(f"<b>FX ({len(fx)}):</b> {', '.join(fx)}")
    return "\n".join(parts)


__all__ = [
    "EMOJI_PATTERN",
    "ASCII_EMOTICON_PATTERN",
    "strip_emojis_and_emoticons",
    "render_unicode_table",
    "balance_telegram_html_chunk",
    "balance_telegram_html",
    "split_telegram_html",
    "sanitize_telegram_html",
    "format_human_utc",
    "format_signed_usd",
    "format_instrument_price",
    "format_grouped_universe",
]
