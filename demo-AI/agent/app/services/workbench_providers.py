"""Server-owned text inference routes. A saved custom route ID cannot be repointed."""

import hashlib
import json
import re
from dataclasses import dataclass
from functools import lru_cache
from types import MappingProxyType
from urllib.parse import urlsplit

from ..config import get_settings


@dataclass(frozen=True)
class Route:
    name: str
    protocol: str
    endpoint: str
    model: str
    auth: str
    limit: str

    @property
    def origin(self):
        return "https://" + urlsplit(self.endpoint).netloc


_CHAT = "openai-chat"
_MESSAGES = "anthropic-messages"
_GENERATE = "gemini-generate-content"
_BUILTINS = {
    r.name: r for r in (
        Route("openai", _CHAT, "https://api.openai.com/v1/chat/completions", "gpt-5.4-mini", "bearer", "max_completion_tokens"),
        Route("openrouter", _CHAT, "https://openrouter.ai/api/v1/chat/completions", "openai/gpt-5.4-mini", "bearer", "max_tokens"),
        Route("groq", _CHAT, "https://api.groq.com/openai/v1/chat/completions", "openai/gpt-oss-20b", "bearer", "max_completion_tokens"),
        Route("gemini", _GENERATE, "https://generativelanguage.googleapis.com/v1beta/models", "gemini-3.5-flash-lite", "x-goog-api-key", "maxOutputTokens"),
        Route("anthropic", _MESSAGES, "https://api.anthropic.com/v1/messages", "claude-sonnet-4-6", "x-api-key", "max_tokens"),
    )
}
BUILTIN_MODELS = MappingProxyType({k: r.model for k, r in _BUILTINS.items()})
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}")
_SHORT_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


def valid_model(protocol, model):
    pattern = _SHORT_MODEL if protocol == _GENERATE else _MODEL
    return isinstance(model, str) and pattern.fullmatch(model) and "://" not in model and ".." not in model


def _endpoint(value):
    # Admin may deliberately register an internal TLS gateway. The browser never supplies a URL.
    if not isinstance(value, str) or not re.fullmatch(r"https://[A-Za-z0-9.:-]+/[A-Za-z0-9._~/-]+", value):
        raise ValueError
    p = urlsplit(value)
    if not p.hostname or len(p.hostname) > 253 or not all(_DNS_LABEL.fullmatch(s) for s in p.hostname.split(".")):
        raise ValueError
    if not 0 < (p.port if p.port is not None else 443) < 65536 or p.netloc.endswith(":"):
        raise ValueError
    if any(segment in ("", ".", "..") for segment in p.path[1:].split("/")):
        raise ValueError
    return f"https://{p.hostname}{':' + str(p.port) if p.port not in (443, None) else ''}{p.path}"


def _unique_pairs(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


@lru_cache(maxsize=4)
def _configured(raw):
    routes = _BUILTINS.copy()
    try:
        if len(raw) > 32768:
            raise ValueError
        aliases = json.loads(raw, object_pairs_hook=_unique_pairs) if raw else {}
        if not isinstance(aliases, dict) or len(aliases) > 64:
            raise ValueError
        for name, cfg in aliases.items():
            if (not re.fullmatch(r"[a-z][a-z0-9-]{0,29}", name) or name in (*_BUILTINS, "github")
                    or not isinstance(cfg, dict) or set(cfg) - {"protocol", "endpoint", "model", "auth", "limit"}):
                raise ValueError
            protocol, model, url = cfg["protocol"], cfg["model"], _endpoint(cfg["endpoint"])
            if protocol not in (_CHAT, _MESSAGES, _GENERATE) or not valid_model(protocol, model):
                raise ValueError
            template = {_CHAT: _BUILTINS["openrouter"], _MESSAGES: _BUILTINS["anthropic"], _GENERATE: _BUILTINS["gemini"]}[protocol]
            auth, limit = cfg.get("auth", template.auth), cfg.get("limit", template.limit)
            if (auth not in (("bearer", "api-key") if protocol == _CHAT else (template.auth,))
                    or limit not in (("max_tokens", "max_completion_tokens") if protocol == _CHAT else (template.limit,))):
                raise ValueError
            # The existing vault authenticates this ID with AES-GCM. Changing the endpoint
            # (even on the same origin), protocol or auth invalidates old/stale selections.
            identity = json.dumps([protocol, url, auth], separators=(",", ":")).encode()
            route_id = name + "@" + hashlib.sha256(identity).hexdigest()[:32]
            routes[route_id] = Route(name, protocol, url, model, auth, limit)
    except (ValueError, KeyError, TypeError, RecursionError):
        raise ValueError("Invalid WORKBENCH_PROVIDER_ROUTES; check the server-side protocol, HTTPS endpoint and model configuration.") from None
    return MappingProxyType(routes)


def routes():
    settings = get_settings()
    all_routes = _configured(settings.workbench_provider_routes)
    if not settings.disable_anthropic_api:
        return all_routes
    return {i: r for i, r in all_routes.items()
            if r.protocol != _MESSAGES and urlsplit(r.endpoint).hostname != "api.anthropic.com"}


def issuer_origin(name):
    return "https://api.github.com" if name == "github" else _BUILTINS[name].origin
