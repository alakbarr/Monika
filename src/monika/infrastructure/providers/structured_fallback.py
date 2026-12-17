# ==============================================================================
# File: analysis/providers/structured_fallback.py
# ==============================================================================

"""
Resilient Structured Output Fallback Engine.
Attempts native structured JSON generation first; gracefully falls back to
free-text generation + resilient JSON extraction when schema constraints fail.
"""

import inspect
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple, Type, Union

from pydantic import BaseModel, ValidationError

logger = logging.getLogger("TradingAgent.Providers.StructuredFallback")

from monika.infrastructure.providers.base_provider import extract_and_parse_json


@dataclass
class StructuredOutputResult:
    """Telemetry-rich container for structured output parsing and degradation status."""

    data: Dict[str, Any]
    success: bool
    degradation_stage: str  # "native" | "repaired_json" | "regex_field_recovery" | "default_fallback" | "failed"
    error: Optional[str] = None
    extracted_fields: List[str] = field(default_factory=list)
    missing_fields: List[str] = field(default_factory=list)
    model_instance: Optional[Any] = None


def extract_key_values_by_regex(text: str, fields: List[str]) -> Dict[str, Any]:
    """
    Pass 2 fallback: Extract key-value pairs from free-text LLM responses when JSON decoding fails.
    Matches quoted or unquoted keys with string, numeric, boolean, or array literals.
    Supports separators ':', '=', or 'is'.
    """
    if not text or not fields:
        return {}

    extracted = {}
    sep = r"(?::|=|is)\s*"
    for f in fields:
        # Pattern 1: string value -> "key": "value" or key is 'value' (use last match for final verdict)
        str_matches = list(
            re.finditer(rf'["\']?\b{re.escape(f)}\b["\']?\s*{sep}["\']([^"\'\r\n]+)["\']', text, re.IGNORECASE)
        )
        if str_matches:
            extracted[f] = str_matches[-1].group(1).strip()
            continue

        # Pattern 2: number/float value -> "key": 123.45 or key is 0.85 (use last match)
        num_matches = list(
            re.finditer(rf'["\']?\b{re.escape(f)}\b["\']?\s*{sep}(-?[0-9]+(?:\.[0-9]+)?)', text, re.IGNORECASE)
        )
        if num_matches:
            raw_num = num_matches[-1].group(1)
            extracted[f] = float(raw_num) if "." in raw_num else int(raw_num)
            continue

        # Pattern 3: boolean value -> "key": true / false or key is true (use last match)
        bool_matches = list(
            re.finditer(rf'["\']?\b{re.escape(f)}\b["\']?\s*{sep}(true|false|yes|no)\b', text, re.IGNORECASE)
        )
        if bool_matches:
            extracted[f] = bool_matches[-1].group(1).lower() in ("true", "yes")
            continue

        # Pattern 4: array of strings/numbers -> "key": ["a", "b"] (use last match)
        arr_matches = list(re.finditer(rf'["\']?\b{re.escape(f)}\b["\']?\s*{sep}\[([^\]]+)\]', text, re.IGNORECASE))
        if arr_matches:
            items = [item.strip().strip("\"'") for item in arr_matches[-1].group(1).split(",") if item.strip()]
            extracted[f] = items
            continue

    return extracted


def parse_structured_output(
    text: str,
    pydantic_model: Optional[Type[BaseModel]] = None,
    required_fields: Optional[List[str]] = None,
    defaults: Optional[Dict[str, Any]] = None,
) -> StructuredOutputResult:
    """
    Two-pass resilient structured output parser with telemetry.
    Pass 1: Direct JSON parsing & model validation.
    Pass 2: Fallback extraction (repaired JSON -> regex key-value extraction -> defaults).
    """
    if not text or not isinstance(text, str):
        return StructuredOutputResult(
            data=defaults or {},
            success=False,
            degradation_stage="failed",
            error="Empty or non-string input",
            missing_fields=list((defaults or {}).keys()),
        )

    # Infer fields from Pydantic model if provided
    expected_fields = list(required_fields or [])
    if pydantic_model and hasattr(pydantic_model, "model_fields"):
        expected_fields = list(set(expected_fields) | set(pydantic_model.model_fields.keys()))

    clean_text = text.strip()

    # --- Pass 1: Direct JSON parse ---
    try:
        raw_dict = json.loads(clean_text)
        if isinstance(raw_dict, dict):
            if pydantic_model:
                try:
                    instance = pydantic_model.model_validate(raw_dict)
                    return StructuredOutputResult(
                        data=raw_dict,
                        success=True,
                        degradation_stage="native",
                        extracted_fields=list(raw_dict.keys()),
                        model_instance=instance,
                    )
                except ValidationError as ve:
                    logger.debug(f"[StructuredParser] Native JSON failed Pydantic validation: {ve}")
            else:
                return StructuredOutputResult(
                    data=raw_dict,
                    success=True,
                    degradation_stage="native",
                    extracted_fields=list(raw_dict.keys()),
                )
    except Exception as exc:
        logger.debug("Native structured JSON extraction skipped: %s", exc)

    # --- Pass 2: Repaired JSON extraction ---
    repaired_dict = extract_and_parse_json(clean_text)
    if isinstance(repaired_dict, dict) and repaired_dict:
        # Check Pydantic validation if model provided
        if pydantic_model:
            try:
                instance = pydantic_model.model_validate(repaired_dict)
                return StructuredOutputResult(
                    data=repaired_dict,
                    success=True,
                    degradation_stage="repaired_json",
                    extracted_fields=list(repaired_dict.keys()),
                    model_instance=instance,
                )
            except ValidationError as exc:
                # Merge with defaults or attempt regex completion
                logger.debug(
                    "Extracted dict failed %s validation; attempting heuristic repair: %s",
                    pydantic_model.__name__,
                    exc,
                )
        else:
            return StructuredOutputResult(
                data=repaired_dict,
                success=True,
                degradation_stage="repaired_json",
                extracted_fields=list(repaired_dict.keys()),
            )

    # --- Pass 3: Regex Key-Value Extraction ---
    regex_extracted = extract_key_values_by_regex(clean_text, expected_fields)
    combined = dict(repaired_dict or {})
    for k, v in regex_extracted.items():
        if k not in combined or combined[k] is None:
            combined[k] = v

    if combined and any(f in combined for f in expected_fields):
        # Fill missing with defaults if available
        missing = [f for f in expected_fields if f not in combined]
        if defaults:
            for k, v in defaults.items():
                if k not in combined:
                    combined[k] = v

        model_inst = None
        if pydantic_model:
            try:
                model_inst = pydantic_model.model_validate(combined)
            except ValidationError as ve:
                if defaults:
                    return StructuredOutputResult(
                        data=dict(defaults),
                        success=False,
                        degradation_stage="default_fallback",
                        error=f"Regex field recovery extracted fields but failed Pydantic validation: {ve}",
                        missing_fields=expected_fields,
                    )
                return StructuredOutputResult(
                    data=combined,
                    success=False,
                    degradation_stage="failed",
                    error=f"Regex field recovery extracted fields but failed Pydantic validation: {ve}",
                    missing_fields=missing,
                    extracted_fields=list(combined.keys()),
                    model_instance=None,
                )

        is_success = not missing if expected_fields else bool(combined)
        return StructuredOutputResult(
            data=combined,
            success=is_success,
            degradation_stage="regex_field_recovery",
            extracted_fields=list(combined.keys()),
            missing_fields=missing,
            model_instance=model_inst,
            error=f"Regex field recovery missing required fields: {missing}" if missing else None,
        )

    # --- Pass 4: Default Fallback ---
    if defaults:
        return StructuredOutputResult(
            data=dict(defaults),
            success=False,
            degradation_stage="default_fallback",
            error="Parsed zero fields from LLM response; applied default fallback.",
            missing_fields=expected_fields,
        )

    return StructuredOutputResult(
        data={"raw_output": clean_text},
        success=False,
        degradation_stage="failed",
        error="Unable to extract structured data from response.",
        missing_fields=expected_fields,
    )


def _extract_raw_text(raw_output: Any) -> str:
    if raw_output is None:
        return ""
    if hasattr(raw_output, "text") and isinstance(raw_output.text, str):
        return raw_output.text
    if hasattr(raw_output, "content") and isinstance(raw_output.content, str):
        return raw_output.content
    if isinstance(raw_output, dict):
        return str(raw_output.get("text", "") or raw_output.get("content", "") or "")
    return str(raw_output)


def _find_json_validation_error(
    data: Any,
    *,
    required_fields: Optional[Sequence[str]] = None,
    schema: Optional[Dict[str, Any]] = None,
    pydantic_model: Optional[Type[BaseModel]] = None,
) -> Optional[str]:
    if not isinstance(data, dict) or not data:
        return "Output was empty or not a JSON object."

    req_keys: List[str] = []
    if required_fields:
        for k in required_fields:
            ks = str(k).strip()
            if ks and ks not in req_keys:
                req_keys.append(ks)
    if isinstance(schema, dict) and isinstance(schema.get("required"), list):
        for k in schema["required"]:
            ks = str(k).strip()
            if ks and ks not in req_keys:
                req_keys.append(ks)

    missing = [k for k in req_keys if k not in data or data.get(k) is None]
    if missing:
        return f"Missing required fields: {missing}. Provided keys: {sorted(data.keys())}"

    if pydantic_model is not None:
        try:
            pydantic_model.model_validate(data)
        except ValidationError as ve:
            return f"Pydantic validation failed: {ve}"
    return None


def _build_diagnostic_repair_prompt(base_prompt: str, error_reason: str) -> str:
    return (
        f"{base_prompt}\n\n"
        f"[SELF-CORRECTION REQUIRED]: Your previous response failed JSON/schema validation ({error_reason}). "
        f"Respond ONLY with a valid JSON object containing all required fields matching the schema (no markdown or commentary)."
    )


def _has_client_method(client: Any, name: str) -> Any:
    """Return callable method on client, avoiding auto-created unconfigured MagicMock attributes."""
    fn = getattr(client, name, None)
    if not callable(fn):
        return None
    if hasattr(client, "_mock_children"):
        inst_dict = getattr(client, "__dict__", {})
        mock_children = getattr(client, "_mock_children", {})
        if name not in inst_dict and name not in mock_children:
            return None
        if name in mock_children:
            child = mock_children[name]
            # Auto-created child MagicMock with default Async/Mock has no return_value/side_effect configured
            is_unconfigured_mock = (
                getattr(child, "_mock_return_value", None).__class__.__name__ == "_SentinelObject"
                and getattr(child, "side_effect", None) is None
                and name not in inst_dict
            )
            if is_unconfigured_mock:
                return None
    return fn


async def invoke_validated_json_with_repair(
    client: Any,
    prompt: str,
    system_prompt: str = "",
    *,
    schema: Optional[Dict[str, Any]] = None,
    pydantic_model: Optional[Type[BaseModel]] = None,
    required_fields: Optional[Sequence[str]] = None,
    defaults: Optional[Dict[str, Any]] = None,
    allow_defaults: bool = False,
    task_role: str = "",
    temperature: float = 0.0,
    max_tokens: Optional[int] = None,
    prefer_generate_content: bool = False,
    validate_schema_required: bool = True,
    extra_kwargs: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Invoke structured or free-text LLM generation with unified JSON extraction
    (`extract_and_parse_json`) and at most 1x targeted diagnostic `[SELF-CORRECTION REQUIRED]` repair retry.
    """
    req_list = [str(f) for f in required_fields] if required_fields else None
    schema_for_validation = schema if validate_schema_required else None
    last_err = "unknown error"

    # 1. Native structured classify_json path (when available & not explicitly bypassing to generate_content)
    classify_fn: Any = None if prefer_generate_content else _has_client_method(client, "classify_json")
    if classify_fn is not None:
        for attempt in range(2):
            cur_prompt = prompt if attempt == 0 else _build_diagnostic_repair_prompt(prompt, last_err)
            try:
                classify_kwargs: Dict[str, Any] = {"schema": schema}
                if task_role:
                    classify_kwargs["task_role"] = task_role
                if max_tokens is not None:
                    classify_kwargs["max_tokens"] = max_tokens
                if extra_kwargs:
                    classify_kwargs.update(extra_kwargs)
                result = await classify_fn(cur_prompt, system_prompt=system_prompt, **classify_kwargs)
            except TypeError:
                result = await classify_fn(cur_prompt, system_prompt=system_prompt, schema=schema)
            except Exception as struct_err:
                last_err = str(struct_err)
                logger.warning(
                    f"[StructuredFallback] classify_json failed for role '{task_role}' (attempt {attempt + 1}/2): {struct_err}"
                )
                break

            val_err = _find_json_validation_error(
                result,
                required_fields=req_list,
                schema=schema_for_validation,
                pydantic_model=pydantic_model,
            )
            if val_err is None and isinstance(result, dict):
                return result
            last_err = val_err or "classify_json returned empty/invalid output"
            logger.warning(
                f"[StructuredFallback] classify_json validation failed for role '{task_role}' (attempt {attempt + 1}/2): {last_err}"
            )

    # 2. generate_json / generate_content / generate with unified extractor + 1x diagnostic repair
    gen_content_fn: Any = _has_client_method(client, "generate_content")
    gen_json_fn: Any = None if prefer_generate_content else _has_client_method(client, "generate_json")
    generate_fn: Any = None if prefer_generate_content else _has_client_method(client, "generate")

    for attempt in range(2):
        cur_prompt = prompt if attempt == 0 else _build_diagnostic_repair_prompt(prompt, last_err)
        try:
            raw_output: Any = None
            if gen_content_fn is not None and (
                prefer_generate_content or (generate_fn is None and gen_json_fn is None)
            ):
                gc_kwargs: Dict[str, Any] = {
                    "system_prompt": system_prompt,
                    "user_message": cur_prompt,
                    "temperature": temperature,
                    "response_schema": schema,
                }
                if max_tokens is not None:
                    gc_kwargs["max_tokens"] = max_tokens
                if task_role:
                    gc_kwargs["task_role"] = task_role
                if extra_kwargs:
                    gc_kwargs.update(extra_kwargs)
                try:
                    raw_output = await gen_content_fn(**gc_kwargs)
                except TypeError:
                    raw_output = await gen_content_fn(
                        system_prompt=system_prompt,
                        user_message=cur_prompt,
                        response_schema=schema,
                        temperature=temperature,
                    )
            elif gen_json_fn is not None:
                try:
                    sig = inspect.signature(gen_json_fn)
                except ValueError, TypeError:
                    sig = None
                if sig is not None and "system" in sig.parameters:
                    raw_output = await gen_json_fn(prompt=cur_prompt, system=system_prompt, schema=schema)
                elif sig is not None and "system_prompt" in sig.parameters:
                    raw_output = await gen_json_fn(prompt=cur_prompt, system_prompt=system_prompt, schema=schema)
                else:
                    raw_output = await gen_json_fn(cur_prompt, system_prompt, schema=schema)
            elif generate_fn is not None:
                combined_prompt = (
                    f"{system_prompt}\n\n{cur_prompt}\n\nIMPORTANT: Respond ONLY with a valid JSON object."
                    if system_prompt
                    else f"{cur_prompt}\n\nIMPORTANT: Respond ONLY with a valid JSON object."
                )
                raw_output = await generate_fn(combined_prompt)
            else:
                break

            if isinstance(raw_output, dict):
                parsed_dict: Optional[Dict[str, Any]] = raw_output
                parse_res = StructuredOutputResult(
                    data=raw_output,
                    success=True,
                    degradation_stage="native",
                    extracted_fields=list(raw_output.keys()),
                )
            else:
                raw_text = _extract_raw_text(raw_output)
                if not raw_text:
                    last_err = "Empty response from LLM"
                    logger.warning(
                        f"[StructuredFallback] Empty output for role '{task_role}' (attempt {attempt + 1}/2)"
                    )
                    continue
                parsed_obj = extract_and_parse_json(raw_text)
                if isinstance(parsed_obj, dict):
                    parsed_dict = parsed_obj
                    parse_res = StructuredOutputResult(
                        data=parsed_obj,
                        success=True,
                        degradation_stage="repaired_json",
                        extracted_fields=list(parsed_obj.keys()),
                    )
                else:
                    parse_res = parse_structured_output(
                        raw_text,
                        pydantic_model=pydantic_model,
                        required_fields=req_list,
                        defaults=defaults,
                    )
                    parsed_dict = parse_res.data if parse_res.success else None

            val_err = _find_json_validation_error(
                parsed_dict,
                required_fields=req_list,
                schema=schema_for_validation,
                pydantic_model=pydantic_model,
            )
            if val_err is None and isinstance(parsed_dict, dict):
                return parsed_dict
            last_err = val_err or parse_res.error or "JSON parsing failed"
            logger.warning(
                f"[StructuredFallback] Attempt {attempt + 1}/2 validation failed for '{task_role}': {last_err}"
            )
        except Exception as gen_err:
            last_err = str(gen_err)
            logger.warning(f"[StructuredFallback] Attempt {attempt + 1}/2 error for '{task_role}': {gen_err}")

    if defaults and allow_defaults:
        fb = dict(defaults)
        fb["_is_fallback"] = True
        fb.setdefault("_repair_error", last_err)
        return fb
    return {"error": last_err}


async def invoke_structured_or_freetext(
    client: Any,
    prompt: str,
    system_prompt: str,
    schema: Optional[Dict[str, Any]] = None,
    pydantic_model: Optional[Type[BaseModel]] = None,
    required_fields: Optional[List[str]] = None,
    defaults: Optional[Dict[str, Any]] = None,
    allow_defaults: bool = False,
    task_role: str = "",
) -> Dict[str, Any]:
    """
    Attempts structured output generation via client.classify_json first with 1x diagnostic
    repair retry, then falls back to free-text generation + unified extraction & 1x repair retry.
    """
    has_viable_method = any(
        _has_client_method(client, name) is not None
        for name in ("classify_json", "generate_content", "generate_json", "generate")
    )
    if not has_viable_method:
        if defaults and allow_defaults:
            fb = dict(defaults)
            fb["_is_fallback"] = True
            return fb
        return {"error": "No viable generation method found on client"}

    return await invoke_validated_json_with_repair(
        client=client,
        prompt=prompt,
        system_prompt=system_prompt,
        schema=schema,
        pydantic_model=pydantic_model,
        required_fields=required_fields,
        defaults=defaults,
        allow_defaults=allow_defaults,
        task_role=task_role,
    )
