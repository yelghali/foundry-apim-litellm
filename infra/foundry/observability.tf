variable "log_analytics_workspace_id" {
  description = "Explicit AKS root contract.log_analytics_workspace_id. Native Foundry diagnostics share this workspace; no prompt/body forwarding or Event Hub is configured."
  type        = string
}

data "azurerm_monitor_diagnostic_categories" "foundry" {
  resource_id = module.foundry.account.id
}

locals {
  # ARM's actual category names on AIServices are not AzureOpenAIRequestResponse.
  foundry_log_categories = setintersection(
    toset(data.azurerm_monitor_diagnostic_categories.foundry.log_category_types),
    toset(["Audit", "RequestResponse", "AzureOpenAIRequestUsage"])
  )
}

resource "azurerm_monitor_diagnostic_setting" "foundry" {
  name                       = "gateway-correlation"
  target_resource_id         = module.foundry.account.id
  log_analytics_workspace_id = var.log_analytics_workspace_id
  # Omitted means AzureDiagnostics. ARM normalizes the explicit
  # "AzureDiagnostics" value to null; setting it causes perpetual drift.
  dynamic "enabled_log" {
    for_each = local.foundry_log_categories
    content {
      category = enabled_log.value
    }
  }
}

output "diagnostic_log_categories" {
  value = local.foundry_log_categories
}
