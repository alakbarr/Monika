"""
Unit tests for Log Redactor (H7), Container (I1), Spillover (I6), Plugin Hooks (M1), and Credential Pool (M2).
"""

import io
import logging
import os
import sys
import tempfile
from unittest.mock import patch

import pytest

from monika.application.plugins.engine.engine import PluginEngine
from monika.core.container import ServiceContainer
from monika.core.security.log_redactor import (
    RedactingFormatter,
    SensitiveDataFilter,
    mask_credential,
    redact_sensitive_text,
)
from monika.infrastructure.credentials.credential_pool import CredentialPool
from monika.infrastructure.llm.context_compaction import spill_tool_output


def test_h7_log_redactor_masks_secrets():
    """H7: Log redactor masks sensitive API keys, tokens, and database passwords."""
    raw_log = (
        "Connected using postgresql://postgres:SuperSecretP@ss@localhost:5432/tradingdb. "
        "Anthropic key: sk-ant-api03-abcdef1234567890abcdef1234567890. "
        "OpenAI key: sk-proj-1234567890abcdef1234567890abcdef. "
        "Gemini key: AIzaSyD1234567890abcdef1234567890abcdef. "
        "Bot token: 123456789:ABCdefGhIJKlmNoPQRsTUVwxyZ123456789. "
        "Bearer token: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0."
    )

    redacted = redact_sensitive_text(raw_log)

    assert "SuperSecretP@ss" not in redacted
    assert "[REDACTED_PASSWORD]" in redacted
    assert "sk-ant-api03-" not in redacted
    assert "[REDACTED_ANTHROPIC_KEY]" in redacted
    assert "sk-proj-1234567890" not in redacted
    assert "[REDACTED_OPENAI_KEY]" in redacted
    assert "AIzaSyD123456" not in redacted
    assert "[REDACTED_GEMINI_KEY]" in redacted
    assert "123456789:ABC" not in redacted
    assert "[REDACTED_TELEGRAM_TOKEN]" in redacted
    assert "eyJhbGciOiJIUzI1" not in redacted


def test_i1_service_container():
    """I1: ServiceContainer registers and resolves singleton services and lazy factories."""
    container = ServiceContainer()
    container.register("settings", {"app_name": "TradeAgent"})
    container.register_factory("double_val", lambda c: 21 * 2)

    assert container.settings == {"app_name": "TradeAgent"}
    assert container.get("double_val") == 42
    assert container.has("settings") is True
    assert container.has("nonexistent") is False


def test_i6_tool_spillover():
    """I6: Oversized tool output spills to disk and returns preview reference."""
    with tempfile.TemporaryDirectory() as tmpdir:
        huge_output = "Line of price history: open=1.08 close=1.09\n" * 200  # > 5000 chars
        spilled_text = spill_tool_output(
            huge_output, tool_name="get_price_history", threshold_chars=500, spill_dir=tmpdir
        )

        assert len(spilled_text) < len(huge_output)
        assert "Full raw output spilled to disk" in spilled_text
        assert tmpdir in spilled_text

        # Verify file exists and content matches
        spill_files = os.listdir(tmpdir)
        assert len(spill_files) == 1
        with open(os.path.join(tmpdir, spill_files[0]), "r", encoding="utf-8") as f:
            saved_content = f.read()
        assert saved_content == huge_output


@pytest.mark.asyncio
async def test_m1_plugin_manager_lifecycle_hooks():
    """M1: PluginEngine emits lifecycle hooks including pre_order, on_startup."""
    engine = PluginEngine()
    engine.hook_manager.clear()
    events_received = []

    def on_startup():
        events_received.append("started")

    async def pre_order(**kwargs):
        events_received.append(f"pre_order:{kwargs.get('symbol')}")

    engine.register_hook("on_startup", on_startup)
    engine.register_hook("pre_order", pre_order)

    await engine.emit_hook("on_startup")
    await engine.emit_hook("pre_order", symbol="EURUSD")

    assert events_received == ["started", "pre_order:EURUSD"]


def test_m2_credential_pool_rotation_and_cooldown():
    """M2: CredentialPool rotates active keys and respects cooldown on rate limits."""
    pool = CredentialPool()
    pool.add_key("test_provider", "key_A")
    pool.add_key("test_provider", "key_B")

    # Initial get selects first key
    k1 = pool.get_key("test_provider")
    assert k1 in ("key_A", "key_B")

    # Next get selects the other key (LRU)
    k2 = pool.get_key("test_provider")
    assert k2 in ("key_A", "key_B")
    assert k1 != k2

    # Put k2 into cooldown for 60 seconds
    pool.report_rate_limit("test_provider", k2, cooldown_seconds=60.0)

    # Next call must only return k1 (since k2 is in cooldown)
    k3 = pool.get_key("test_provider")
    assert k3 == k1


def test_redact_sensitive_text_non_str_urls_and_vault_fallback():
    """Cover non-string passthrough, URL query secret redaction, and vault exception fallback."""
    from typing import Any

    non_str_none: Any = None
    non_str_int: Any = 12345
    assert redact_sensitive_text(non_str_none) is None
    assert redact_sensitive_text(non_str_int) == 12345

    url_text = (
        "GET https://api.example.com/v1/rates?api_key=MySecretApiKey99&symbol=EURUSD&token=MySecretToken1234567890"
    )
    redacted_url = redact_sensitive_text(url_text)
    assert "MySecretApiKey99" not in redacted_url
    assert "MySecretToken1234567890" not in redacted_url
    assert "&symbol=EURUSD" in redacted_url

    from monika.core.security import credential_vault

    clean_line = "Order EURUSD checked at price 1.0850 without credentials"
    with patch.object(credential_vault.vault, "redact", return_value="Order EURUSD [VAULT_REDACTED]") as mock_vault:
        assert redact_sensitive_text(clean_line) == "Order EURUSD [VAULT_REDACTED]"
        mock_vault.assert_called_once_with(clean_line)

    with patch.object(credential_vault.vault, "redact", side_effect=RuntimeError("vault failure")):
        fallback = redact_sensitive_text("secret=TopSecretValue42")
        assert "TopSecretValue42" not in fallback
        assert "[REDACTED]" in fallback


def test_mask_credential_branches():
    """Cover empty, short (<=4 chars), and standard credential masking."""
    assert mask_credential(None) == "[NONE]"
    assert mask_credential("") == "[NONE]"
    assert mask_credential("abcd") == "[PROTECTED]"
    assert mask_credential(" 12 ") == "[PROTECTED]"
    assert mask_credential("  sk-12345678  ") == "...5678"


def test_sensitive_data_filter_exc_info_nested_args_and_numeric_preservation():
    """SensitiveDataFilter redacts exc_info/exc_text/stack_info and nested args while keeping int/float types."""
    flt = SensitiveDataFilter()

    # 1. exc_info traceback containing URL query secret + Anthropic key, with %d/%.2f args
    try:
        raise RuntimeError(
            "Request failed for https://api.example.com/data?api_key=UrlSecretKey8899&pair=EURUSD "
            "using sk-ant-api03-abcdef1234567890abcdef1234567890"
        )
    except RuntimeError:
        exc_info = sys.exc_info()

    rec = logging.LogRecord(
        name="test.redactor",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg="Order failed id=%d slip=%.2f key=sk-proj-1234567890abcdefghijklmnop",
        args=(42, 1.25),
        exc_info=exc_info,
    )
    rec.stack_info = "Stack: token=StackSecretToken1234567890"
    assert flt.filter(rec) is True
    assert isinstance(rec.args, tuple)
    assert isinstance(rec.args[0], int)
    assert isinstance(rec.args[1], float)

    plain_fmt = logging.Formatter("%(levelname)s %(message)s")
    rendered = plain_fmt.format(rec)
    assert "Order failed id=42 slip=1.25" in rendered
    assert "UrlSecretKey8899" not in rendered
    assert "sk-ant-api03-" not in rendered
    assert "sk-proj-1234567890" not in rendered
    assert "StackSecretToken1234567890" not in rendered
    assert rec.exc_text is not None
    assert "UrlSecretKey8899" not in rec.exc_text

    # 2. Pre-existing exc_text, non-str msg, no args, and invalid exc_info tuple
    rec_pre = logging.LogRecord(
        name="test.redactor",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg={"non_str": 1},
        args=(),
        exc_info=(None, None, None),
    )
    rec_pre.exc_text = "Traceback: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjMifQ."
    assert flt.filter(rec_pre) is True
    assert "eyJhbGciOiJIUzI1" not in rec_pre.exc_text

    # 3. Nested dict/list/tuple in args without breaking numeric formatting
    rec_nested = logging.LogRecord(
        name="test.redactor",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="Count=%(n)d Ratio=%(r).2f Meta=%(meta)s",
        args=(
            {
                "n": 7,
                "r": 2.5,
                "meta": {
                    "api_key": "NestedSecretValue99",
                    "token": "gsk_1234567890abcdefghijklmnop",
                    1: "non_str_key",
                    "items": ["gsk_1234567890abcdefghijklmnop", 99],
                    ("k",): ("sk-proj-1234567890abcdefghijklmnop", 3),
                },
            },
        ),
        exc_info=None,
    )
    assert flt.filter(rec_nested) is True
    formatted_nested = rec_nested.getMessage()
    assert "Count=7 Ratio=2.50" in formatted_nested
    assert "NestedSecretValue99" not in formatted_nested
    assert "gsk_1234567890" not in formatted_nested
    assert "sk-proj-1234567890" not in formatted_nested

    # 4. Tuple args containing nested dict & list
    rec_tup_nested = logging.LogRecord(
        name="test.redactor",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="ID=%d Info=%s",
        args=(9, {"secret": "TupleNestedSecret55", "arr": ["tvly-1234567890abcdefghijklmnop"]}),
        exc_info=None,
    )
    assert flt.filter(rec_tup_nested) is True
    assert "ID=9" in rec_tup_nested.getMessage()
    assert "TupleNestedSecret55" not in rec_tup_nested.getMessage()
    assert "tvly-1234567890" not in rec_tup_nested.getMessage()


def test_redacting_formatter_exc_info_and_exc_text_cache():
    """RedactingFormatter scrubs exc_info, cached record.exc_text, and stack_info without breaking %d/%.2f."""
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(RedactingFormatter("%(levelname)s %(message)s"))

    test_logger = logging.getLogger("monika.test.redacting_formatter_audit")
    test_logger.handlers.clear()
    test_logger.propagate = False
    test_logger.setLevel(logging.DEBUG)
    test_logger.addHandler(handler)

    captured_records: list[logging.LogRecord] = []

    class _CaptureFilter(logging.Filter):
        def filter(self, record: logging.LogRecord) -> bool:
            captured_records.append(record)
            return True

    test_logger.addFilter(_CaptureFilter())

    try:
        raise ValueError("HTTP 401 https://broker.example.com/auth?api_key=FormatterSecret9876&v=1")
    except ValueError:
        test_logger.exception("Sync failed code=%d pct=%.2f", 401, 99.5, stack_info=True)

    output = stream.getvalue()
    assert "Sync failed code=401 pct=99.50" in output
    assert "FormatterSecret9876" not in output
    assert len(captured_records) == 1
    assert captured_records[0].exc_text is not None
    assert "FormatterSecret9876" not in captured_records[0].exc_text

    # Pre-populated exc_text must also be scrubbed by RedactingFormatter
    pre_rec = logging.LogRecord(
        name="monika.test",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg="Pre=%d",
        args=(5,),
        exc_info=None,
    )
    pre_rec.exc_text = "Cached traceback: password=CachedSecretPass123"
    pre_out = RedactingFormatter("%(message)s").format(pre_rec)
    assert "CachedSecretPass123" not in pre_out
    assert "CachedSecretPass123" not in pre_rec.exc_text

    # Plain record without exc_info/exc_text
    plain_rec = logging.LogRecord(
        name="monika.test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="OK n=%d token=PlainSecret999",
        args=(3,),
        exc_info=None,
    )
    plain_out = RedactingFormatter("%(message)s").format(plain_rec)
    assert plain_out == "OK n=3 token=[REDACTED]"
    assert plain_rec.exc_text is None
