"""Direct Responses authentication for fixed administrator-registered Foundry agents."""

import os
from functools import wraps
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx
from fastapi import HTTPException

from identity import credential, required

_exchange = None


def install():
    """Keep published agent protocol versioning separate from project Responses."""
    from litellm.llms.openai.responses.transformation import OpenAIResponsesAPIConfig

    original = OpenAIResponsesAPIConfig.get_complete_url
    if getattr(original, "_foundry_responses_version", False):
        return
    hosted = os.environ.get("FOUNDRY_HOSTED_RESPONSES_BASE", "").rstrip("/")
    project = os.environ.get("FOUNDRY_PROMPT_RESPONSES_BASE", "").rstrip("/")

    @wraps(original)
    def endpoint(self, api_base, litellm_params):
        url = original(self, api_base, litellm_params)
        target = api_base.rstrip("/") if api_base else None
        if target and target in {hosted, project}:
            parsed = urlsplit(url)
            query = [
                (key, value) for key, value in parse_qsl(parsed.query, keep_blank_values=True)
                if key.lower() != "api-version"
            ]
            if target == hosted or urlsplit(target).path.endswith("/endpoint/protocols/openai"):
                query.append(("api-version", "2025-11-15-preview"))
            return urlunsplit(parsed._replace(query=urlencode(query)))
        return url

    endpoint._foundry_responses_version = True
    OpenAIResponsesAPIConfig.get_complete_url = endpoint


async def authenticate(data, body, *, authorization=None):
    global _exchange
    aliases = {
        "prompt-agent-responses": "FOUNDRY_PROMPT_RESPONSES_BASE",
        "hosted-agent-responses": "FOUNDRY_HOSTED_RESPONSES_BASE",
    }
    variable = aliases.get(body.get("model"))
    if variable is None or not os.environ.get(variable):
        raise HTTPException(403, "The agent Responses alias is not configured")
    if os.environ.get("AUTHENTICATION_SCENARIO") == "delegated-user":
        from obo import OnBehalfOf

        if _exchange is None:
            _exchange = OnBehalfOf(None)
        async with httpx.AsyncClient(timeout=120, trust_env=False) as client:
            token = await _exchange.get_token(authorization, "https://ai.azure.com/.default", client=client)
    else:
        async with credential() as identity:
            token = (await identity.get_token("https://ai.azure.com/.default")).token
    # These are deployment-owned destinations. Incoming overrides are denied
    # before this hook, and ordinary native-key model permissions still apply.
    data["api_key"] = token
    data["api_base"] = required(variable)
    return data
