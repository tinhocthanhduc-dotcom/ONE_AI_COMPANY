"""Reviewed real-model catalog (ONE-025): prices, limits and how the worker builds adapters.

Prices are USD cents per million tokens from the providers' official pricing pages on
2026-12-07 (platform.claude.com/docs/en/about-claude/pricing, developers.openai.com/api/docs/pricing),
standard tier, no caching, no batch, global routing. Costs are converted to đồng at a fixed,
deliberately high rate and always rounded up, so the budget errs on the side of overcounting.
Changing a price, the rate or the list is a reviewed code change.
"""
import ipaddress
import math
import os
import re
import socket
from dataclasses import dataclass
from urllib.parse import urlsplit

USD_VND = 27_000  # above the late-2026 bank selling rate; review when it changes materially
MAX_OUTPUT_TOKENS = 4096
# Estimated prompt size cap. Keeps every request far below the providers' long-context price
# tiers (Haiku 5.5: 100k tokens; OpenAI: 272k) so the listed prices hold.
MAX_INPUT_TOKENS = 60_000
# Tool/output schema, system prompt and provider tool-use overhead not visible in message text.
INPUT_OVERHEAD_TOKENS = 2_000
# ONE-029: the framing announcement sent with every request (STABLE_PREFIX); bytes bound tokens.
FRAMING_ANNOUNCEMENT_TOKENS = 1_200
TIMEOUT_SECONDS = 120


@dataclass(frozen=True)
class ModelSpec:
    key: str
    provider: str  # "anthropic" | "openai" | "local"
    model: str  # provider model id
    label: str
    input_cents_per_mtok: int
    output_cents_per_mtok: int

    def cost_minor(self, input_tokens, output_tokens):
        """Cost in đồng for measured usage, rounded up; at least 1 đồng for any call."""
        cents = input_tokens * self.input_cents_per_mtok + output_tokens * self.output_cents_per_mtok
        return max(1, math.ceil(cents * USD_VND / (100 * 1_000_000)))


CATALOG = {spec.key: spec for spec in (
    ModelSpec("anthropic:claude-haiku-5-5", "anthropic", "claude-haiku-5-5", "Claude Haiku 5.5", 10, 50),
    ModelSpec("anthropic:claude-sonnet-5-5", "anthropic", "claude-sonnet-5-5", "Claude Sonnet 5.5", 200, 1000),
    ModelSpec("openai:gpt-6-luna", "openai", "gpt-6-luna", "OpenAI GPT-6 Luna", 10, 50),
    ModelSpec("openai:gpt-6.2-sol", "openai", "gpt-6.2-sol", "OpenAI GPT-6.2 Sol", 200, 1000),
    # ONE-060: a model served on the owner's own machine through an OpenAI-compatible API (vLLM, Ollama,
    # llama.cpp server...). No provider price: each call is charged the 1 đồng minimum so the run is
    # still metered. The model id comes from ONE_LOCAL_MODEL_NAME at build time.
    ModelSpec("local:openai-compatible", "local", "", "Model chạy tại chỗ (OpenAI-compatible)", 0, 0),
)}
LOCAL = "local:openai-compatible"
LOCAL_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}$")
FAKE = "fake"
MODEL_KEYS = (FAKE, *CATALOG)
API_KEY_ENV = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY", "local": "ONE_LOCAL_MODEL_KEY"}


class ProviderDisabled(RuntimeError):
    """Real models are switched off on this worker, or the provider key is missing."""


def public_catalog():
    """What the API shows: no secrets, no enablement state (that lives only in the worker)."""
    rows = [{"key": FAKE, "provider": "fake", "label": "Model giả (không tốn tiền)",
             "input_vnd_per_mtok": 0, "output_vnd_per_mtok": 0}]
    for spec in CATALOG.values():
        rows.append({"key": spec.key, "provider": spec.provider, "label": spec.label,
                     "input_vnd_per_mtok": math.ceil(spec.input_cents_per_mtok * USD_VND / 100),
                     "output_vnd_per_mtok": math.ceil(spec.output_cents_per_mtok * USD_VND / 100)})
    return rows


def real_models_enabled(env=None):
    env = os.environ if env is None else env
    return env.get("ONE_REAL_MODELS", "0") == "1"


def api_key(provider, env=None):
    env = os.environ if env is None else env
    value = env.get(API_KEY_ENV[provider], "")
    return value if value.strip() else None


def local_models_enabled(env=None):
    env = os.environ if env is None else env
    return env.get("ONE_LOCAL_MODELS", "0") == "1"


def _private_address(value):
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    return (address.is_private or address.is_loopback) and not (address.is_link_local or address.is_multicast
                                                                 or address.is_unspecified)


_resolve = socket.getaddrinfo  # replaced in tests


def local_endpoint(env=None):
    """(base URL, model name) of the local model, or ProviderDisabled. The server must be on this machine or the
    local network: every address its host resolves to is private or loopback, so prompts never leave the premises.
    Link-local (cloud metadata) addresses are refused."""
    env = os.environ if env is None else env
    url = env.get("ONE_LOCAL_MODEL_URL", "").strip()
    name = env.get("ONE_LOCAL_MODEL_NAME", "").strip()
    if not LOCAL_NAME.match(name):
        raise ProviderDisabled("local model name is not configured")
    parts = urlsplit(url)
    if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password
            or parts.query or parts.fragment or not parts.path.rstrip("/").endswith("/v1")):
        raise ProviderDisabled("local model URL must be http(s)://host:port/v1")
    try:
        addresses = {info[4][0] for info in _resolve(parts.hostname, parts.port or 443, proto=socket.IPPROTO_TCP)}
    except OSError:
        raise ProviderDisabled("local model host does not resolve") from None
    if not addresses or not all(_private_address(a.split("%")[0]) for a in addresses):
        raise ProviderDisabled("local model host must be on this machine or the local network")
    return url.rstrip("/"), name


def build_adapter(model_key, *, env=None, http_client=None):
    """None for the fake model (each agent builds its own synthetic response); otherwise a
    reviewed RealProviderModel. Fails closed before any network use."""
    if model_key == FAKE:
        return None
    spec = CATALOG.get(model_key)
    if spec is None:
        raise ProviderDisabled("model is not in the reviewed catalog")
    if spec.provider == "local":
        if not local_models_enabled(env):
            raise ProviderDisabled("local models are disabled on this worker")
        url, name = local_endpoint(env)
        from model_gateway import RealProviderModel
        inner, sdk = _local_model(name, url, api_key("local", env) or "none", http_client)
        return RealProviderModel(spec, inner, sdk=sdk if http_client is None else None, model_name=name)
    if not real_models_enabled(env):
        raise ProviderDisabled("real models are disabled on this worker")
    key = api_key(spec.provider, env)
    if key is None:
        raise ProviderDisabled("provider API key is not configured")
    # Local import: model_gateway imports this module at load time.
    from model_gateway import RealProviderModel
    inner, sdk = _inner_model(spec, key, http_client)
    # A caller-supplied http_client belongs to the caller; only close a client created here.
    return RealProviderModel(spec, inner, sdk=sdk if http_client is None else None)


# ONE-028 eval on Z2: pydantic-ai adds its framing announcement to the system prompt only once
# the history needs it (the output-correction turn), so the request prefix changed between the
# two attempts and Anthropic rejected the replayed thinking block (an extra HTTP request and a
# lost prompt cache). Announcing from the first request keeps the prefix byte-stable; it costs
# about 300 input tokens per call, already counted by the reservation estimate.
STABLE_PREFIX = {"framing_announcement": "always"}


def _inner_model(spec, key, http_client):
    # max_retries=0: the SDKs retry up to twice by default, and every attempt can be billed,
    # while GuardedModel reserves budget for exactly one request. Output corrections (ONE-028)
    # are new requests through GuardedModel, each reserved separately.
    if spec.provider == "anthropic":
        from anthropic import AsyncAnthropic
        from pydantic_ai.models.anthropic import AnthropicModel
        from pydantic_ai.providers.anthropic import AnthropicProvider
        sdk = AsyncAnthropic(api_key=key, http_client=http_client, max_retries=0, timeout=TIMEOUT_SECONDS)
        return AnthropicModel(spec.model, provider=AnthropicProvider(anthropic_client=sdk), settings=STABLE_PREFIX), sdk
    # Responses API: Chat Completions rejects tools (our structured output) on reasoning models.
    from openai import AsyncOpenAI
    from pydantic_ai.models.openai import OpenAIResponsesModel
    from pydantic_ai.providers.openai import OpenAIProvider
    sdk = AsyncOpenAI(api_key=key, http_client=http_client, max_retries=0, timeout=TIMEOUT_SECONDS)
    return OpenAIResponsesModel(spec.model, provider=OpenAIProvider(openai_client=sdk), settings=STABLE_PREFIX), sdk


def _local_model(name, url, key, http_client):
    # Chat Completions: what local OpenAI-compatible servers implement (the Responses API mostly is not).
    from openai import AsyncOpenAI
    from pydantic_ai.models.openai import OpenAIChatModel
    from pydantic_ai.profiles.openai import OpenAIModelProfile, openai_model_profile
    from pydantic_ai.providers.openai import OpenAIProvider
    sdk = AsyncOpenAI(base_url=url, api_key=key, http_client=http_client, max_retries=0, timeout=TIMEOUT_SECONDS)
    # Local servers (vLLM, Ollama, llama.cpp) all honour the classic `max_tokens` cap; not all know
    # `max_completion_tokens`, and an ignored cap would break the reservation bound.
    profile = OpenAIModelProfile(**{**openai_model_profile(name), "openai_chat_supports_max_completion_tokens": False})
    return OpenAIChatModel(name, provider=OpenAIProvider(openai_client=sdk), profile=profile), sdk
