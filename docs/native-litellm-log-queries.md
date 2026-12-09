# Query native LiteLLM logs

This guide is merged into the
[AKS/on-premises walkthrough](logging-walkthrough.md#3-query-native-litellm-history-if-enabled).
It includes the live-tested `/spend/logs/v2` request and actual result.

Native LiteLLM history requires database persistence. It does not automatically
contain the extra fields in our separate custom audit stream.
See the [main article](litellm-foundry-correlation.md) for that distinction and
the Foundry correlation queries.
