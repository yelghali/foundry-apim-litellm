"""Configure only the existing demo public client and export public SPA metadata."""

import argparse
import json
from pathlib import Path
from urllib.parse import urlsplit

from azure.identity import AzureCliCredential

from lifecycle.control import save_receipt
from lifecycle.entra_setup import GraphClient, require_scope

WORKIQ = "fdcc1f02-fc51-4226-8753-f668596af7f7"


def redirect_uri(value):
    uri = urlsplit(value)
    if (uri.username or uri.password or uri.query or uri.fragment or not uri.hostname
            or not (uri.scheme == "https" or uri.scheme == "http" and uri.hostname == "localhost")):
        raise ValueError("SPA redirects require HTTPS, or explicit http://localhost for local development.")
    return value


def configure(args):
    identity = json.loads(Path(args.identity).read_text(encoding="utf-8-sig"))
    redirects = [redirect_uri(value) for value in args.redirect_uri]
    infra = json.loads(Path(args.contract).read_text(encoding="utf-8-sig"))
    gateway = infra["profile_endpoints"]["shared"].rstrip("/")
    if not args.apply:
        print(json.dumps({
            "mode": "plan", "existing_public_client": identity["test_client"]["app_id"],
            "add_spa_redirects": redirects, "declare_delegated_permission": "WorkIQAgent.Ask",
            "grants_admin_consent": False, "creates_credentials": False,
        }, indent=2))
        return
    graph = GraphClient(AzureCliCredential(tenant_id=identity["tenant_id"]), "")
    app = graph.request(
        "GET", "/applications/" + identity["test_client"]["object_id"]
        + "?$select=id,appId,spa,requiredResourceAccess",
    )
    if app["appId"] != identity["test_client"]["app_id"]:
        raise ValueError("The public application does not match the reviewed identity receipt.")
    resources = graph.list(f"/servicePrincipals?$filter=appId eq '{WORKIQ}'")
    if len(resources) != 1:
        raise ValueError("Initialize the genuine WorkIQ resource service principal before configuring the demo.")
    permissions = [scope for scope in resources[0].get("oauth2PermissionScopes", [])
                   if scope.get("value") == "WorkIQAgent.Ask" and scope.get("isEnabled")]
    if len(permissions) != 1:
        raise ValueError("WorkIQ does not advertise an enabled WorkIQAgent.Ask delegated scope.")
    require_scope(graph, app, WORKIQ, permissions[0]["id"])
    spa = dict(app.get("spa") or {})
    spa["redirectUris"] = list(dict.fromkeys([*(spa.get("redirectUris") or []), *redirects]))
    graph.request("PATCH", "/applications/" + app["id"], {"spa": spa})
    for uri in redirects:
        label = "local" if urlsplit(uri).scheme == "http" else "azure"
        save_receipt(str(Path(args.output_directory) / f"demo-{label}.json"), {
            "tenantId": identity["tenant_id"], "clientId": app["appId"],
            "gatewayScope": identity["gateway"]["audience"].rstrip("/") + "/.default",
            "gatewayUrl": gateway, "redirectUri": uri, "modelAlias": "enterprise-chat",
        })
    print("Existing public client configured; public app metadata exported. Browser consent is still required.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--identity", default=".local/identity.json")
    parser.add_argument("--contract", default=".local/infrastructure.json")
    parser.add_argument("--redirect-uri", action="append", required=True)
    parser.add_argument("--output-directory", default=".local")
    parser.add_argument("--apply", action="store_true")
    configure(parser.parse_args())


if __name__ == "__main__":
    main()
