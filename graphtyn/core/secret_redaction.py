"""Removes credentials from text before it reaches a memory store.

Historical imports copy whole conversations, so a key pasted once in a chat would be stored, indexed
and returned to other agents. ``SECRET_PATTERNS`` always redact. ``_ASSIGNMENT`` finds ``name = value``
pairs whose name suggests a credential; ``_is_secret`` then decides, because transcripts are full of
code such as ``access_token = self.load()`` that is worth remembering.
"""

from __future__ import annotations

import re

REDACTED = "[REDACTED]"

# Order and replacement format are part of the stored text: re-importing a session compares it.
SECRET_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"(?i)\b(authorization)(?:\\*[\"'])?\s*[:=]\s*(?:\\*[\"'])?(?:Basic|Token|ApiKey)\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    re.compile(r"(?i)\bhttps?://[^\s/:@]+:[^\s/@]+@[^\s]+"),
    re.compile(r"(?i)\b(api[_-]?key|token|password|passwd|secret|authorization)\s*[:=]\s*['\"]?([^\s,'\"]+)"),
    re.compile(r"\b(?:ghp|github_pat|sk|xox[baprs])[-_][A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\b(?:gh[ousr]_|glpat-|npm_|hf_|pypi-|dop_v1_|shp(?:at|ss|ca)_|xapp-|AIza)[A-Za-z0-9_-]{16,}"),
    # vendor_api_<random>, vendor_live_<random>: the prefix says credential, the digit says random.
    re.compile(r"\b[A-Za-z][A-Za-z0-9]{1,20}_(?:api|key|token|pat|secret|live|test)_(?=[A-Za-z]*\d)[A-Za-z0-9]{16,}\b"),
)

_STRONG_NAME = (r"(?:api[_-]?key|token|password|passwd|secret|credential|authorization|"
                r"secret[_-]?(?:access[_-]?)?key|access[_-]?key|private[_-]?key)")
_ASSIGNMENT = re.compile(
    r"(?<![A-Za-z0-9_])(?P<name>[A-Za-z0-9_.-]{0,60}?(?:(?P<strong>" + _STRONG_NAME + r")|[_-]key)(?:_?\d{1,2})?)"
    r"(?P<sep>(?:\\*[\"'])?\s*(?::(?!:)|=(?!=))\s*)"
    r"(?:(?P<quote>\\*[\"'])(?P<quoted>[^\"'\\\r\n]{6,})(?=\\*[\"'])|(?P<bare>[^\s,;\"'\\]{6,}))", re.I)
_REFERENCE = re.compile(
    r"[$<{\[%*]|(?:self|cls|this|os|process|env|config|settings|request|req|ctx|args|secrets|import\.meta)[.\[]|[\w.]+[(\[]")
_NAME_LIKE = re.compile(r"(?i)[a-z_.-]*" + _STRONG_NAME)
_PUBLIC_NAME = re.compile(r"(?i)request[_-]?token|public[_-]?key|nopasswd")
_NOT_VALUES = {"string", "optional", "required", "undefined", "boolean", "number", "integer", "unknown", "missing"}
_RANDOM_RUN = re.compile(r"(?=[A-Za-z+/]*\d)(?=[0-9+/]*[A-Za-z])[A-Za-z0-9+/]{16,}")

# A key pasted on its own ("the gateway token:" and then a code block) has no name beside it. A
# random-looking value alone on its line or in backticks counts when the sentence just before it
# introduces a credential and nothing says it is a hash or an identifier.
_CREDENTIAL_WORD = re.compile(
    r"(?i)\b(?:token|api[ _-]?key|key|password|contraseña|passwd|secret|secreto|credencial(?:es)?|credentials?"
    r"|clave\s+(?:de\s+)?(?:la\s+)?(?:api|acceso|secreta|privada))\b")
# The value must be what the text introduces: shortly after the word and after ":", "=", "is" or a
# table cell. "**Token:** `v`" reaches here as "Token=[REDACTED] `v`", because the "Token:" pattern
# above takes "**" as the value.
_INTRODUCES = re.compile(r"(?i)(?:[:=|]|\b(?:es|is|son|are)\b)(?:\[REDACTED\])?[\s`>*|]*$")
_NOT_CREDENTIAL = re.compile(
    r"(?i)\b(?:commit|sha\d*|hash|checksum|digest|uuid|public[ _-]?key|clave pública|sesión|session|mensaje|message)\b")
_LONE_VALUE = re.compile(r"(?m)(?:^[ \t>]*`{0,3}|`)(?P<value>[A-Za-z0-9_+/=-]{20,})(?=`|[ \t]*$)")
_CONTEXT = 160
_GAP = 80


def _is_secret(match: re.Match) -> bool:
    quoted = match.group("quoted")
    value = quoted if quoted is not None else match.group("bare")
    if REDACTED in value or _REFERENCE.match(value) or _PUBLIC_NAME.search(match.group("name")):
        return False
    if not match.group("strong"):  # cache_key, primary_key...: only a random-looking value
        return bool(_RANDOM_RUN.search(value))
    if quoted is not None:
        return True
    folded = value.rstrip(").]}").casefold()
    return folded not in _NOT_VALUES and not _NAME_LIKE.fullmatch(folded)


def redact_secrets(text: str) -> tuple[str, int]:
    """``text`` without credentials, and how many were removed."""
    count = 0

    def replace(match: re.Match) -> str:
        nonlocal count
        count += 1
        return f"{match.group(1)}={REDACTED}" if match.lastindex and match.group(1) else REDACTED

    def replace_assignment(match: re.Match) -> str:
        nonlocal count
        if not _is_secret(match):
            return match.group(0)
        count += 1
        return f"{match.group('name')}{match.group('sep')}{match.group('quote') or ''}{REDACTED}"

    def replace_lone(match: re.Match) -> str:
        nonlocal count
        before = match.string[max(0, match.start("value") - _CONTEXT):match.start("value")]
        words = list(_CREDENTIAL_WORD.finditer(before))
        gap = before[words[-1].end():] if words else ""
        if (not words or len(gap) > _GAP or not _INTRODUCES.search(gap) or _NOT_CREDENTIAL.search(before)
                or not _RANDOM_RUN.search(match.group("value"))):
            return match.group(0)
        count += 1
        return match.group(0)[:match.start("value") - match.start()] + REDACTED

    for pattern in SECRET_PATTERNS:
        text = pattern.sub(replace, text)
    text = _ASSIGNMENT.sub(replace_assignment, text)
    return _LONE_VALUE.sub(replace_lone, text), count
