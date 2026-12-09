# Query logs directly in LiteLLM

For a beginner-friendly example following the **same request** from this API
to the custom audit and Foundry, see [the end-to-end walkthrough](logging-walkthrough.md).

**Yes: on-premises or on AKS, LiteLLM can query its own PostgreSQL request
records through its API/UI. Azure Monitor and KQL are not required.**

Tested live on **LiteLLM 1.110.2**: a real Azure inference was persisted, then
retrieved through `/spend/logs/v2` and the UI's backing endpoint. This tests the
native database/API path on AKS, not an actual on-premises installation.

## 1. Enable native persistence

Use your existing PostgreSQL connection/master key. Merge these settings into
the existing configuration and restart LiteLLM:

```yaml
general_settings:
  disable_spend_logs: false
litellm_settings:
  turn_off_message_logging: true
```

Keep all other configuration/callbacks. The second setting disables native
message-content logging, not request metadata. Our custom audit extension has
its own independent `AUDIT_LOG_CONTENT` setting; keep it false too.

**Demo default:** native spend logs remain disabled on normal profiles. We
enabled them only in an isolated test gateway, using the existing database,
then removed that gateway. Existing requests are not backfilled when you
enable persistence. Allow time for asynchronous database writes.

## 2. Get the LiteLLM call ID

Send a normal inference request using a restricted consumer key. Read the
**`x-litellm-call-id` response header**.

Do not confuse it with our `x-gateway-request-id` or Azure's `apim-request-id`.
The native record also has a `request_id`, which in our Chat test was the
provider completion body ID. In this version the API's `request_id` filter
accepted either that record ID or the LiteLLM call ID; both were tested.

## 3. Query the native API

Use an authorized administrator/log-reader credential over a private HTTPS
connection, not the public demo APIM inference route. The examples below use
standard LiteLLM authentication. **For this demo**, replace the authentication
header with `x-litellm-api-key: Bearer $LITELLM_ADMIN_KEY`.

Set `LITELLM_URL`, `LITELLM_ADMIN_KEY`, and `LITELLM_CALL_ID` securely.
Never paste real keys into source or shared command history.

```bash
# Example UTC range; choose the period containing your request.
START="2026-12-07 00:00:00"
END="2026-12-08 00:00:00"

curl --fail-with-body --silent --show-error --get \
  "$LITELLM_URL/spend/logs/v2" \
  -H "Authorization: Bearer $LITELLM_ADMIN_KEY" \
  --data-urlencode "request_id=$LITELLM_CALL_ID" \
  --data-urlencode "start_date=$START" \
  --data-urlencode "end_date=$END" \
  --data-urlencode "page=1" \
  --data-urlencode "page_size=20" \
  | jq '{total, page, data: [.data[] | {
      request_id, litellm_call_id, model, model_group,
      prompt_tokens, completion_tokens, total_tokens, spend, status
    }]}'
```

`jq` only projects safe fields for display; the API itself can return more
metadata, including key hashes, user/IP fields and provider details. Restrict
access and do not publish entire raw responses. Use the approved TLS CA
(`curl --cacert ...`) for a private certificate; do not use `-k`.

To list a developer key's requests instead, replace the `request_id` parameter
with:

```bash
--data-urlencode "key_alias=consumer-shared-iq"
```

Retain the time range and pagination. The response includes `data`, `total`,
`page`, `page_size`, `total_pages` and, in the tested version, `total_is_capped`.
Model/status/user filters are also available; inspect your installed API schema.

## 4. Actual result

The live query returned the following selected fields on **2026-12-07**:

```json
{
  "request_id": "chatcmpl-EsUr7SQhFVfFMDJT6m64VKiIKup61",
  "litellm_call_id": "59ae3c6b-9d5a-433b-849f-4fff3d20e3e8",
  "model": "azure/gpt-4o-mini",
  "model_group": "enterprise-chat",
  "prompt_tokens": 14,
  "completion_tokens": 5,
  "total_tokens": 19,
  "spend": 0.0000051,
  "status": "success"
}
```

Verified: HTTP 200 for admin queries by call ID, native record ID and key alias.
Invalid and ordinary consumer keys received **401**. Access delegation beyond
the tested admin role can depend on version/edition.

The native `/spend/logs/ui` endpoint also returned the matching database record.
The Admin UI's request-log view uses this native data path; we tested its
backing API, not a visual browser workflow. Payload viewing requires separately
configured storage/logging; the metadata record alone is not a full transcript.

## 5. Does this replace the custom correlation query?

**No.** In this test, native API records did **not** contain our
`gateway_request_id`, `backend_request_id` or `apim-request-id` fields.
Our extension writes those to its separate JSON stdout audit stream.

Think of this as two notebooks: LiteLLM writes usage records in its database;
our extension writes correlation records to stdout. Querying the first notebook
does not search the second. `litellm_call_id` is the shared reference that lets
you find the matching audit record; that record then supplies the Azure ID.

| Need | Query |
|---|---|
| Request usage/cost/model/status through LiteLLM itself | Native `/spend/logs/v2` or Admin UI |
| Our gateway-to-Azure correlation and explicit filter outcomes | Custom audit stream in your local collector or [Azure query](litellm-foundry-correlation.md#litellm-side-query-no-foundry-join) |

Use the native `litellm_call_id` to locate the corresponding custom audit
record, then its Azure request ID for the Foundry join. Showing the extra
custom fields directly in LiteLLM's native API/UI would need an additional
persistence integration; it is not implemented here.
