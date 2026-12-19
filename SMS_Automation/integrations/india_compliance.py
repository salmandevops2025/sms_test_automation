"""India Readiness (Phase 4): TRAI DLT validation, GSM-7/UCS-2 segmentation, and Twilio signature verification."""

from __future__ import annotations

import base64
import hmac
import re
from dataclasses import asdict, dataclass
from hashlib import sha1
from typing import Any

# Official GSM 03.38 7-bit basic character set + space/newline
GSM7_BASIC = set(
    "@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞ\x1bÆæßÉ !\"#¤%&'()*+,-./"
    "0123456789:;<=>?¡ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÑÜ§¿"
    "abcdefghijklmnopqrstuvwxyzäöñüà"
)
GSM7_EXTENDED = set("^{}\\[~]|€")

DLT_VAR_RE = re.compile(r"\{#(?:var|numeric|alphanumeric|url)#\}", re.IGNORECASE)


@dataclass
class EncodingAnalysis:
    encoding: str  # "GSM-7" or "UCS-2"
    char_count: int
    septet_count: int
    segments: int
    is_multipart: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def analyze_sms_encoding(text: str) -> EncodingAnalysis:
    """Detect GSM-7 vs UCS-2 encoding and count SMS segments."""
    if not text:
        return EncodingAnalysis(encoding="GSM-7", char_count=0, septet_count=0, segments=1, is_multipart=False)

    septets = 0
    is_gsm7 = True
    for ch in text:
        if ch in GSM7_BASIC:
            septets += 1
        elif ch in GSM7_EXTENDED:
            septets += 2
        else:
            is_gsm7 = False
            break

    if is_gsm7:
        if septets <= 160:
            segments = 1
        else:
            segments = (septets + 152) // 153
        return EncodingAnalysis(
            encoding="GSM-7",
            char_count=len(text),
            septet_count=septets,
            segments=segments,
            is_multipart=segments > 1,
        )

    # UCS-2 (UTF-16 code units; surrogate pairs like emoji count as 2 code units)
    utf16_units = len(text.encode("utf-16-be")) // 2
    if utf16_units <= 70:
        segments = 1
    else:
        segments = (utf16_units + 66) // 67
    return EncodingAnalysis(
        encoding="UCS-2",
        char_count=len(text),
        septet_count=utf16_units,
        segments=segments,
        is_multipart=segments > 1,
    )


def validate_dlt_metadata(entity_id: str | None, sender_id: str | None, dlt_template_id: str | None) -> tuple[bool, list[str]]:
    """Validate TRAI DLT Principal Entity ID, 6-char Header/Sender ID, and Template ID."""
    errors: list[str] = []
    if not entity_id or not entity_id.strip().isdigit() or len(entity_id.strip()) < 10:
        errors.append("entity_id must be a numeric Principal Entity ID (at least 10 digits).")
    if not sender_id or not re.fullmatch(r"[A-Za-z0-9]{6}", sender_id.strip()):
        errors.append("sender_id (DLT Header) must be exactly 6 alphanumeric characters.")
    if not dlt_template_id or not dlt_template_id.strip().isdigit() or len(dlt_template_id.strip()) < 10:
        errors.append("dlt_template_id must be a numeric Template ID (at least 10 digits).")
    return (len(errors) == 0), errors


def validate_dlt_message_against_template(rendered_message: str, dlt_template_pattern: str) -> tuple[bool, str]:
    """
    Validate a rendered SMS against a TRAI DLT registered template pattern.
    Each {#var#} (or typed tag) allows 1..30 characters per TRAI DLT guidelines.
    """
    parts = DLT_VAR_RE.split(dlt_template_pattern)
    regex_parts = [re.escape(parts[0])]
    for part in parts[1:]:
        regex_parts.append(r".{1,30}")
        regex_parts.append(re.escape(part))
    pattern = "^" + "".join(regex_parts) + "$"
    if re.fullmatch(pattern, rendered_message, flags=re.DOTALL):
        return True, "OK"
    return False, f"Message does not match registered DLT template pattern '{dlt_template_pattern}' (or variable exceeded 30 chars)."


def compute_twilio_signature(auth_token: str, url: str, params: dict[str, Any]) -> str:
    """Compute official Twilio X-Twilio-Signature (HMAC-SHA1 + Base64)."""
    s = url
    if params:
        for param_name in sorted(params.keys()):
            val = params[param_name]
            values = val if isinstance(val, list) else [val]
            for v in sorted(str(x) for x in values):
                s += f"{param_name}{v}"
    mac = hmac.new(auth_token.encode("utf-8"), s.encode("utf-8"), sha1)
    return base64.b64encode(mac.digest()).decode("utf-8")


def validate_twilio_signature(auth_token: str, url: str, params: dict[str, Any], incoming_signature: str | None) -> bool:
    """Validate X-Twilio-Signature using timing-safe comparison."""
    if not auth_token or not incoming_signature:
        return False
    expected = compute_twilio_signature(auth_token, url, params)
    return hmac.compare_digest(expected, incoming_signature.strip())
