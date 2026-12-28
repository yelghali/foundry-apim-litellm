"""Query private LiteLLM 1.10827 native logs, never ContainerLogs or inference.

Set LITELLM_ADMIN_URL to the approved HTTPS operator base (optionally with its
approved reverse-proxy base path), and LITELLM_LOG_QUERY_KEY to an authorized
operator credential. This example does not provision access or expose the route.
Global counts require proxy-admin/view-only access; user/team credentials return
only their authorized scope. Completeness here is within that authorized scope.
Use --key-header x-litellm-api-key for the demo; Authorization is the default.
Set LITELLM_CA_CERTIFICATE for a private CA; TLS verification is never disabled.

Example: python examples/query_inference_logs.py --start 2026-12-01T00:00:00Z
         --end 2026-12-02T00:00:00Z --summary
Counts describe selected native log rows, not guaranteed inference-call totals.
Missing gateway audit metadata is unknown, even when native status is success.
Query a settled historical window: native offset pagination is not a database
snapshot. A capped native total is traversed until a short page; exhausting
--max-pages fails without emitting a partial summary.
"""

import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
import ipaddress
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import unquote, urlsplit

import requests


OUTCOMES = ("success", "prompt_blocked", "completion_filtered", "error", "incomplete", "unknown")
CATEGORIES = ("hate", "sexual", "violence", "self_harm", "jailbreak", "indirect_attack",
              "profanity", "protected_material_code", "protected_material_text")
UNKNOWN = "unknown/not_recorded"
PROVIDER_ID_HEADERS = ("apim-request-id", "x-request-id", "request-id", "x-ms-request-id")


def utc_time(value):
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.utcoffset() != timedelta(0):
            raise ValueError
        return parsed.astimezone(timezone.utc)
    except (ValueError, TypeError, AttributeError):
        raise ValueError("Dates must be explicit UTC ISO timestamps") from None


def safe_label(value):
    # Intentionally exclude email addresses, whitespace, and arbitrary free text.
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,159}", value):
        return value
    return UNKNOWN


def object_value(value):
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, dict) else {}
        except ValueError:
            pass
    return {}


def project(row):
    metadata = object_value(row.get("metadata"))
    audit = object_value(object_value(metadata.get("spend_logs_metadata")).get("gateway_audit"))
    outcome = audit.get("provider_outcome")
    if outcome not in OUTCOMES:
        outcome = "unknown"
    content_filter = object_value(audit.get("content_filter"))
    categories = set()
    matched_blocklists, shield_detections = set(), []
    pending = [(content_filter, 0)]
    while pending:
        filters_by_category, depth = pending.pop()
        if isinstance(filters_by_category, list):
            pending.extend((item, depth + 1) for item in filters_by_category if isinstance(item, dict))
            continue
        if not isinstance(filters_by_category, dict):
            continue
        for category in CATEGORIES:
            flags = object_value(filters_by_category.get(category))
            if flags.get("filtered") is True or flags.get("blocked") is True:
                categories.add(category)
            if category in {"jailbreak", "indirect_attack"} and flags.get("detected") is True:
                detection = {"category": category, "detected": True}
                for flag in ("filtered", "blocked"):
                    if type(flags.get(flag)) is bool:
                        detection[flag] = flags[flag]
                if detection not in shield_detections:
                    shield_detections.append(detection)
        blocklists = filters_by_category.get("custom_blocklists")
        if isinstance(blocklists, list):
            for blocklist in blocklists:
                if isinstance(blocklist, dict) and (blocklist.get("filtered") is True or blocklist.get("blocked") is True):
                    blocklist_id = safe_label(blocklist.get("id"))
                    if blocklist_id != UNKNOWN:
                        matched_blocklists.add(blocklist_id)
        # Only known provider filter wrappers, never arbitrary metadata or text.
        if depth < 6:
            for wrapper in ("completion", "prompt_filter_results", "content_filter_result", "content_filter_results"):
                nested = filters_by_category.get(wrapper)
                if isinstance(nested, (dict, list)):
                    pending.append((nested, depth + 1))
    backend_ids = []
    for item in audit.get("backend_request_ids", []) if isinstance(audit.get("backend_request_ids"), list) else []:
        if isinstance(item, dict):
            ids = {name: safe_label(item.get(name)) for name in PROVIDER_ID_HEADERS}
            ids = {name: value for name, value in ids.items() if value != UNKNOWN}
            if ids:
                backend_ids.append(ids)
    policy = object_value(audit.get("azure_content_filter_policy"))
    error = object_value(audit.get("error"))
    known_codes = {"content_filter", "ResponsibleAIPolicyViolation", "content_policy_violation"}
    return {
        "native_request_id": safe_label(row.get("request_id")),
        "litellm_call_id": safe_label(audit.get("litellm_call_id")),
        "gateway_request_id": safe_label(audit.get("correlation_id")),
        "key_alias": safe_label(object_value(audit.get("caller")).get("key_alias")),
        "outcome": outcome,
        "blocked_categories": sorted(categories),
        "matched_blocklists": sorted(matched_blocklists),
        "shield_detections": sorted(shield_detections, key=lambda item: (item["category"], str(item))),
        "policy_error_codes": sorted({value for value in (error.get("code"), error.get("innererror_code"))
                                      if isinstance(value, str) and value in known_codes}),
        "configured_policy": safe_label(policy.get("configured_policy_name")) if policy.get("source") == "deployment_config" else UNKNOWN,
        "backend_request_id": safe_label(audit.get("backend_request_id")),
        "azure_request_ids": backend_ids,
        "azure_request_ids_truncated": audit.get("backend_request_ids_truncated") is True,
    }


def operator_base(value):
    parsed = urlsplit(value)
    path = unquote(parsed.path)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or parsed.query or parsed.fragment
            or "\\" in value or any(ord(char) < 33 for char in value)
            or "//" in path or any(part in {".", ".."} for part in path.split("/"))):
        raise ValueError("LITELLM_ADMIN_URL must be the approved HTTPS operator base without credentials, query, or fragment")
    try:
        parsed.port
    except ValueError:
        raise ValueError("Invalid operator port") from None
    return value.rstrip("/"), parsed.hostname


def query(args, session):
    base, hostname = operator_base(os.environ.get("LITELLM_ADMIN_URL", ""))
    key = os.environ.get("LITELLM_LOG_QUERY_KEY", "").strip()
    if not key or "\r" in key or "\n" in key:
        raise ValueError("Set a valid LITELLM_LOG_QUERY_KEY operator credential")
    start, end = utc_time(args.start), utc_time(args.end)
    if start > end:
        raise ValueError("--start must not be after --end")
    if args.max_pages < 1:
        raise ValueError("--max-pages must be positive")
    ca = os.environ.get("LITELLM_CA_CERTIFICATE")
    if ca and not Path(ca).is_file():
        raise ValueError("LITELLM_CA_CERTIFICATE must name an existing CA file")
    try:
        loopback = ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        loopback = hostname.lower() == "localhost"
    if loopback:
        session.trust_env = False
    # Native 1.10827 accepts second-resolution SQL UTC dates, inclusively.
    server_end = end.replace(microsecond=0) + (timedelta(seconds=1) if end.microsecond else timedelta())
    params = {
        "start_date": start.strftime("%Y-%m-%d %H:%M:%S"),
        "end_date": server_end.strftime("%Y-%m-%d %H:%M:%S"),
        "page_size": 1000, "sort_by": "startTime", "sort_order": "asc",
    }
    if args.request_id:
        params["request_id"] = args.request_id
    # key_alias native search is partial; apply exact authenticated-alias matching locally.
    selected, seen = [], set()
    total = None
    scanned = 0
    for page in range(1, args.max_pages + 1):
        try:
            response = session.get(base + "/spend/logs/v2", params={**params, "page": page},
                                   headers={args.key_header: "Bearer " + key},
                                   timeout=(10, 60), verify=ca or True, allow_redirects=False)
        except requests.RequestException:
            raise RuntimeError("Native log API transport failed") from None
        if response.status_code != 200:
            raise RuntimeError(f"Native log API HTTP {response.status_code}; redirects are not followed")
        try:
            payload = response.json()
        except ValueError:
            raise RuntimeError("Native log API returned invalid JSON") from None
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            raise RuntimeError("Native log API returned an unsupported page")
        capped = payload.get("total_is_capped")
        if type(capped) is not bool:
            raise RuntimeError("Incomplete query: native total cap state is not recorded")
        reported_total = payload.get("total")
        if type(reported_total) is not int or reported_total < 0:
            raise RuntimeError("Native log API omitted an exact total")
        if total is not None and total != reported_total:
            raise RuntimeError("Incomplete query: native total changed during pagination")
        total = reported_total
        rows = payload["data"]
        if len(rows) > 1000:
            raise RuntimeError("Native log API exceeded the requested page size")
        for row in rows:
            if not isinstance(row, dict):
                raise RuntimeError("Native log API returned an invalid row")
            request_id = row.get("request_id")
            native_metadata = object_value(row.get("metadata"))
            call_id = row.get("litellm_call_id") or native_metadata.get("litellm_call_id")
            identity = (request_id, call_id if isinstance(call_id, str) else None)
            if not isinstance(request_id, str) or not request_id or identity in seen:
                raise RuntimeError("Incomplete query: missing or duplicate native row ID")
            seen.add(identity)
            scanned += 1
            try:
                timestamp = row.get("startTime")
                # Native JSON may serialize UTC database timestamps without a suffix.
                if isinstance(timestamp, str) and not re.search(r"(Z|[+-]\d\d:\d\d)$", timestamp):
                    timestamp += "Z"
                row_time = utc_time(timestamp)
            except ValueError:
                raise RuntimeError("Incomplete query: native row has no valid UTC startTime") from None
            record = project(row)
            if not start <= row_time <= end:
                continue
            if args.key_alias and record["key_alias"] != args.key_alias:
                continue
            if args.outcome and record["outcome"] != args.outcome:
                continue
            selected.append(record)
        # Native totals cap at 10,000, but LIMIT/OFFSET pages do not.
        if capped and len(rows) < 1000:
            break
        if not capped and scanned == total:
            break
        if not capped and (scanned > total or not rows or len(rows) < 1000):
            raise RuntimeError("Incomplete query: native pages do not match the exact total")
    else:
        raise RuntimeError("Incomplete query: --max-pages reached; narrow the date window or increase the bound")
    classified = sum(row["outcome"] != "unknown" for row in selected)
    result = {
        "query_native_api": "/spend/logs/v2", "complete": True,
        "window_utc_inclusive": {"start": args.start, "end": args.end},
        "native_rows_scanned": scanned, "selected_native_log_rows": len(selected),
        "total_matching_records": len(selected),
        "unique_logical_calls": len({row["litellm_call_id"] for row in selected if row["litellm_call_id"] != UNKNOWN}),
        "records_without_logical_call_id": sum(row["litellm_call_id"] == UNKNOWN for row in selected),
        "classification_coverage": {"classified_rows": classified, "unknown_rows": len(selected) - classified},
        "count_scope": "outcome/key counts are native records; unique logical calls use recorded audit litellm_call_id only, without inferring retry outcomes",
        "rows": selected,
    }
    if args.summary:
        result["counts_by_outcome"] = {outcome: sum(row["outcome"] == outcome for row in selected) for outcome in OUTCOMES}
        result["counts_by_authenticated_key_alias"] = dict(sorted(Counter(row["key_alias"] for row in selected).items()))
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--start", required=True, help="Inclusive UTC ISO timestamp")
    parser.add_argument("--end", required=True, help="Inclusive UTC ISO timestamp")
    parser.add_argument("--request-id", help="Native request_id or litellm_call_id")
    parser.add_argument("--key-alias", help="Exact authenticated audit key alias (not client-supplied user)")
    parser.add_argument("--outcome", choices=OUTCOMES, help="Local audit classification filter; never native status_filter")
    parser.add_argument("--summary", action="store_true")
    parser.add_argument("--max-pages", type=int, default=100)
    parser.add_argument("--key-header", choices=("Authorization", "x-litellm-api-key"), default="Authorization")
    args = parser.parse_args(argv)
    with requests.Session() as session:
        result = query(args, session)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as error:
        print(str(error) + "; no summary emitted.", file=sys.stderr)
        sys.exit(1)
    except (ValueError, OSError, requests.RequestException):
        # Never echo exception text: requests errors may contain credential-bearing URLs.
        print("Native log query failed; check operator access, dates, TLS, and complete pagination. No summary emitted.", file=sys.stderr)
        sys.exit(1)
