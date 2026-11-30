"""Explicit post-azd step: enable A2A/Responses for an existing prompt version.

The installed azd extension rejects prompt agentEndpoint fields. This script
only publishes an existing agent version; it creates no project/model/agent.
"""

import argparse
import json
from pathlib import Path
from urllib.parse import urlsplit

from azure.ai.projects import AIProjectClient
from azure.ai.projects.models import (
    AgentCard, AgentCardSkill, AgentEndpointConfig, A2AProtocolConfiguration,
    FixedRatioVersionSelectionRule, ProtocolConfiguration,
    ResponsesProtocolConfiguration, VersionSelector,
)
from azure.identity import AzureCliCredential


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-endpoint", required=True)
    parser.add_argument("--tenant-id", required=True)
    parser.add_argument("--version", required=True, help="Existing version returned by azd deploy prompt.")
    parser.add_argument("--output", default=".local/prompt-publication.json")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    parsed = urlsplit(args.project_endpoint)
    if (parsed.scheme != "https" or not parsed.hostname
            or not parsed.hostname.endswith(".services.ai.azure.com")
            or not parsed.path.startswith("/api/projects/")
            or parsed.username or parsed.password or parsed.query or parsed.fragment):
        raise ValueError("Use the explicit Foundry project HTTPS endpoint without credentials or query")
    if not args.apply:
        print("Plan: publish existing demo-prompt version", args.version, "over A2A and Responses; no writes.")
        return
    with AzureCliCredential(tenant_id=args.tenant_id) as identity:
        with AIProjectClient(endpoint=args.project_endpoint, credential=identity, allow_preview=True) as client:
            version = client.agents.get_version(agent_name="demo-prompt", agent_version=args.version)
            if str(version.status).lower() not in {"active", "succeeded", "agentversionstatus.active"}:
                raise RuntimeError(f"Existing prompt version is not active: {version.status}")
            client.agents.update_details(
                agent_name="demo-prompt",
                agent_card=AgentCard(version="1.0.0", description="Model-only prompt demo",
                                     skills=[AgentCardSkill(id="chat", name="Chat",
                                                            description="Answer using the approved model.", tags=["chat"])]),
                agent_endpoint=AgentEndpointConfig(
                    version_selector=VersionSelector(version_selection_rules=[
                        FixedRatioVersionSelectionRule(agent_version=args.version, traffic_percentage=100),
                    ]),
                    protocol_configuration=ProtocolConfiguration(
                        a2a=A2AProtocolConfiguration(), responses=ResponsesProtocolConfiguration(),
                    ),
                ),
            )
            agent = client.agents.get(agent_name="demo-prompt")
            if agent.agent_endpoint is None:
                raise RuntimeError("Publication readback omitted agent endpoint")
    target = Path(args.output)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({
        "agent": "demo-prompt", "version": args.version,
        "project_endpoint": args.project_endpoint, "published": True,
        "invocation_tested": False,
    }, indent=2), encoding="utf-8")
    print("Published existing prompt version. Invocation still needs live testing.")


if __name__ == "__main__":
    main()
