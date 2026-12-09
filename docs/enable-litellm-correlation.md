# Enable LiteLLM correlation

This guide is merged into the two canonical pages:

- [Main article: concepts, headers and queries](litellm-foundry-correlation.md).
- [Walkthrough: AKS or on-premises setup](logging-walkthrough.md).

Required custom activation: `audit:install` **and** `audit.logger`, with
[audit.py](../extensions/audit.py) on the runtime import path.
