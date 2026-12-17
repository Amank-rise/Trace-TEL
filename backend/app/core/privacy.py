"""
TRACE-TEL — Role-based PII masking helpers for read-only viewers and auditors.

Masks phone numbers (MSISDNs), device IMEIs, and IP addresses so read-only
VIEWER / AUDITOR accounts can inspect case analytics without harvesting full
personal identifiers.
"""
from __future__ import annotations

import ipaddress
from typing import Any

_MSISDN_KEYS = {
    "subscriber_id",
    "a_party",
    "b_party",
    "contact",
    "counterparty",
    "counterparty_norm",
    "a_party_norm",
    "b_party_norm",
    "subscriber_id_norm",
    "calling_number",
    "called_number",
    "msisdn",
}
_IMEI_KEYS = {"imei", "imei_norm"}
_IP_KEYS = {"dst_ip", "src_ip", "translated_ip", "ip"}


def should_mask_pii(role: str, case_role: str | None = None) -> bool:
    """Return True when the user's effective privilege should receive masked PII."""
    if role == "AUDITOR":
        return True
    if role == "INVESTIGATOR" and case_role == "VIEWER":
        return True
    return False


def mask_msisdn(value: str | None) -> str | None:
    if not value:
        return value
    text = str(value).strip()
    if len(text) <= 4:
        return "*" * len(text)
    prefix_len = 3 if text.startswith("+91") and len(text) > 7 else min(2, max(0, len(text) - 5))
    suffix = text[-4:]
    stars = "*" * max(3, len(text) - prefix_len - 4)
    return f"{text[:prefix_len]}{stars}{suffix}"


def mask_imei(value: str | None) -> str | None:
    if not value:
        return value
    text = str(value).strip()
    if len(text) <= 6:
        return "*" * len(text)
    return f"{text[:2]}{'*' * (len(text) - 6)}{text[-4:]}"


def mask_ip(value: str | None) -> str | None:
    if not value:
        return value
    text = str(value).strip()
    try:
        addr = ipaddress.ip_address(text)
    except ValueError:
        return mask_msisdn(text)
    if isinstance(addr, ipaddress.IPv4Address):
        octets = text.split(".")
        return f"{octets[0]}.{octets[1]}.*.*"
    parts = addr.exploded.split(":")
    return f"{parts[0]}:{parts[1]}:****:****"


def _mask_tagged_entity(value: str) -> str:
    if value.startswith("SUB:"):
        return f"SUB:{mask_msisdn(value[4:])}"
    if value.startswith("IMEI:"):
        return f"IMEI:{mask_imei(value[5:])}"
    if value.startswith("IP:"):
        return f"IP:{mask_ip(value[3:])}"
    return mask_msisdn(value) or value


def mask_analytics_data(obj: Any, mask: bool = True) -> Any:
    """Recursively mask subscriber, IMEI, and IP fields in analytics payloads."""
    if not mask:
        return obj
    if isinstance(obj, list):
        return [mask_analytics_data(item, mask=True) for item in obj]
    if isinstance(obj, dict):
        result: dict[str, Any] = {}
        node_kind = obj.get("kind")
        for key, value in obj.items():
            if value is None:
                result[key] = None
            elif key in _MSISDN_KEYS and isinstance(value, str):
                result[key] = mask_msisdn(value)
            elif key in _IMEI_KEYS and isinstance(value, str):
                result[key] = mask_imei(value)
            elif key in _IP_KEYS and isinstance(value, str):
                result[key] = mask_ip(value)
            elif key in ("subscribers", "shared_with_subscribers") and isinstance(value, list):
                result[key] = [
                    mask_msisdn(item) if isinstance(item, str) else item
                    for item in value
                ]
            elif key in ("primary_entity", "secondary_entity") and isinstance(value, str):
                result[key] = (
                    mask_imei(value)
                    if value.isdigit() and len(value) in (14, 15, 16)
                    else mask_msisdn(value)
                )
            elif key in ("source", "target") and isinstance(value, str):
                result[key] = _mask_tagged_entity(value)
            elif key == "id" and isinstance(value, str) and value.startswith(("SUB:", "IMEI:", "IP:")):
                result[key] = _mask_tagged_entity(value)
            elif key == "label" and isinstance(value, str) and node_kind in ("SUBSCRIBER", "IMEI", "IP"):
                if node_kind == "SUBSCRIBER":
                    result[key] = mask_msisdn(value)
                elif node_kind == "IMEI":
                    result[key] = f"IMEI ****{value[-4:]}" if len(value) >= 4 else "IMEI ****"
                else:
                    result[key] = mask_ip(value)
            else:
                result[key] = mask_analytics_data(value, mask=True)
        return result
    return obj
