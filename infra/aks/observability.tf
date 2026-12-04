variable "log_daily_quota_gb" {
  description = "Workspace daily ingestion cap; not a hard billing ceiling. Reaching it interrupts audit visibility."
  type        = number
  default     = 1
  validation {
    condition     = var.log_daily_quota_gb > 0 && var.log_daily_quota_gb <= 10
    error_message = "Use an explicit positive daily quota of at most 10 GB for this accelerator."
  }
}

resource "azurerm_log_analytics_workspace" "gateway" {
  name                         = "${var.name}-gateway-logs"
  resource_group_name          = azurerm_resource_group.aks.name
  location                     = var.location
  sku                          = "PerGB2018"
  retention_in_days            = 30
  daily_quota_gb               = var.log_daily_quota_gb
  local_authentication_enabled = false
}

# This DCR's transform is the workspace-ingestion safety boundary, including
# greenfield bootstrap before Kubernetes configuration can be installed.
# The AKS ARM addon does not create an additional unfiltered DCR association.
# After the first root apply and normal kubeconfig setup, from the repo root:
# kubectl --kubeconfig .local\kubeconfig apply -f infra\aks\container-azm-ms-agentconfig.yaml
# Apply it before enabling the addon when the cluster already exists. This
# clusterwide kube-system ConfigMap is defense in depth, NOT a gateway overlay
# resource (namespace transformers would move it out of kube-system).
# AMA uses managed identity and public Azure Monitor outbound endpoints.
# This is not an AMPLS/private-ingestion deployment. Only the V2 log stream
# is enabled: no inventory, environment, performance, or Kubernetes events.
resource "azurerm_monitor_data_collection_rule" "gateway" {
  name                = "${var.name}-gateway-audit"
  resource_group_name = azurerm_resource_group.aks.name
  location            = var.location
  kind                = "Linux"
  destinations {
    log_analytics {
      name                  = "gateway"
      workspace_resource_id = azurerm_log_analytics_workspace.gateway.id
    }
  }
  data_sources {
    extension {
      name           = "ContainerInsightsExtension"
      extension_name = "ContainerInsights"
      streams        = ["Microsoft-ContainerLogV2"]
      extension_json = jsonencode({
        dataCollectionSettings = {
          interval               = "1m"
          namespaceFilteringMode = "Include"
          namespaces             = ["gateway-shared", "gateway-dedicated", "gateway-user"]
          enableContainerLogV2   = true
        }
      })
    }
  }
  data_flow {
    streams       = ["Microsoft-ContainerLogV2"]
    destinations  = ["gateway"]
    transform_kql = "source | where PodNamespace in ('gateway-shared', 'gateway-dedicated', 'gateway-user') | where ContainerName == 'litellm' and LogSource == 'stdout' | where tostring(parse_json(tostring(LogMessage)).schema) == 'gateway.audit.v1'"
  }
}

resource "azurerm_monitor_data_collection_rule_association" "gateway" {
  name                    = "gateway-audit"
  target_resource_id      = azurerm_kubernetes_cluster.aks.id
  data_collection_rule_id = azurerm_monitor_data_collection_rule.gateway.id
}

output "log_analytics_workspace_id" {
  value = azurerm_log_analytics_workspace.gateway.id
}

output "log_analytics_workspace_customer_id" {
  description = "Nonsecret workspace GUID for Azure Monitor Logs queries; not an ingestion key."
  value       = azurerm_log_analytics_workspace.gateway.workspace_id
}
