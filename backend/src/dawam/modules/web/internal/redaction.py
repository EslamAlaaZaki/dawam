"""Remove credentials before extracting, truncating or reporting any reader answer."""

import json
import re
from typing import Any
from urllib.parse import quote, quote_plus


def _key_forms(key: str) -> list[str]:
    forms = {key, json.dumps(key)[1:-1], quote(key, safe=""), quote_plus(key), quote(key)}
    forms.update(re.sub(r"%[A-F0-9]{2}", lambda m: m[0].lower(), form) for form in list(forms))
    return sorted(forms, key=len, reverse=True)


def _redact(value: Any, forms: list[str]) -> Any:
    if isinstance(value, dict):
        return {_redact(k, forms): _redact(v, forms) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact(v, forms) for v in value]
    if isinstance(value, str):
        for form in forms:
            value = value.replace(form, "[redacted]")
    return value


def redacted(value: Any, key: str | None) -> Any:
    return _redact(value, _key_forms(key)) if key else value
