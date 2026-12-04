terraform {
  required_version = ">= 1.9"
  backend "local" { path = "../../.local/logging-validation.tfstate" }
  required_providers {
    azapi = { source = "Azure/azapi", version = "~> 2.8" }
  }
}

provider "azapi" {
  subscription_id = var.subscription_id
  tenant_id       = var.tenant_id
}

variable "subscription_id" { type = string }
variable "tenant_id" { type = string }
variable "account_id" { type = string }
variable "location" {
  type    = string
  default = "eastus2"
}

locals {
  markers = {
    prompt     = "AUDIT_PROMPT_BLOCK_20261204"
    completion = "AUDIT_COMPLETION_BLOCK_20261204"
  }
}

resource "azapi_resource" "blocklist" {
  for_each  = local.markers
  type      = "Microsoft.CognitiveServices/accounts/raiBlocklists@2024-10-01"
  parent_id = var.account_id
  name      = "audit-validation-${each.key}"
  body = {
    properties = {
      description = "Synthetic benign logging verification marker; no production content."
    }
  }
}

# This API accepts item PUT/list but rejected individual GET in live validation.
# Items are reconciled by PUT and removed when their owned parent list is deleted.
resource "azapi_resource_action" "item" {
  for_each    = local.markers
  type        = "Microsoft.CognitiveServices/accounts/raiBlocklists@2024-10-01"
  resource_id = azapi_resource.blocklist[each.key].id
  action      = "raiBlocklistItems/${uuidv5("dns", "audit-validation-${each.key}")}"
  method      = "PUT"
  body = {
    properties = {
      pattern = each.value
      isRegex = false
    }
  }
}

resource "azapi_resource" "policy" {
  type      = "Microsoft.CognitiveServices/accounts/raiPolicies@2024-10-01"
  parent_id = var.account_id
  name      = "audit-validation"
  body = {
    properties = {
      basePolicyName = "Microsoft.Default"
      customBlocklists = [
        {
          blocklistName = azapi_resource.blocklist["prompt"].name
          blocking      = true
          source        = "Prompt"
        },
        {
          blocklistName = azapi_resource.blocklist["completion"].name
          blocking      = true
          source        = "Completion"
        }
      ]
      contentFilters = [
        for pair in setproduct(["Prompt", "Completion"], ["Hate", "Sexual", "Violence", "Selfharm"]) : {
          name              = pair[1]
          source            = pair[0]
          enabled           = true
          blocking          = true
          severityThreshold = "Medium"
        }
      ]
    }
  }
  depends_on = [azapi_resource_action.item]
}

resource "azapi_resource" "model" {
  type      = "Microsoft.CognitiveServices/accounts/deployments@2024-10-01"
  parent_id = var.account_id
  name      = "audit-validation"
  body = {
    sku = {
      name     = "GlobalStandard"
      capacity = 1
    }
    properties = {
      model = {
        format  = "OpenAI"
        name    = "gpt-4o-mini"
        version = "2024-07-18"
      }
      raiPolicyName = azapi_resource.policy.name
    }
  }
}

output "contract" {
  value = {
    account_id         = var.account_id
    deployment         = azapi_resource.model.name
    deployment_id      = azapi_resource.model.id
    policy             = azapi_resource.policy.name
    prompt_marker      = local.markers.prompt
    completion_marker  = local.markers.completion
    production_changed = false
  }
}
