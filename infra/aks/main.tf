terraform {
  required_version = ">= 1.9"
  backend "local" { path = "../../.local/aks.tfstate" }
  required_providers {
    azurerm = { source = "hashicorp/azurerm", version = "~> 5.9" }
  }
}
provider "azurerm" {
  features {}
  subscription_id                 = var.subscription_id
  tenant_id                       = var.tenant_id
  resource_provider_registrations = "none"
}
variable "subscription_id" { type = string }
variable "tenant_id" { type = string }
variable "name" { type = string }
variable "location" {
  type    = string
  default = "eastus2"
}
variable "aks_subnet_id" { type = string }
variable "operator_object_id" { type = string }
variable "bootstrap_acr_id" {
  description = "Optional temporary build-registry pull grant. Runtime images should use the new private registry."
  type        = string
  default     = null
}
variable "node_vm_size" {
  type    = string
  default = "Standard_D4s_v7"
}
resource "azurerm_resource_group" "aks" {
  name     = "${var.name}-aks"
  location = var.location
}
resource "azurerm_user_assigned_identity" "cluster" {
  name                = "${var.name}-cluster"
  resource_group_name = azurerm_resource_group.aks.name
  location            = var.location
}
resource "azurerm_role_assignment" "network" {
  scope                = var.aks_subnet_id
  role_definition_name = "Network Contributor"
  principal_id         = azurerm_user_assigned_identity.cluster.principal_id
}
resource "azurerm_kubernetes_cluster" "aks" {
  name                              = "${var.name}-aks"
  resource_group_name               = azurerm_resource_group.aks.name
  location                          = var.location
  dns_prefix                        = var.name
  sku_tier                          = "Free"
  oidc_issuer_enabled               = true
  workload_identity_enabled         = true
  local_account_disabled            = true
  role_based_access_control_enabled = true
  node_provisioning_profile { mode = "Manual" }
  azure_active_directory_role_based_access_control {
    tenant_id          = var.tenant_id
    azure_rbac_enabled = true
  }
  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.cluster.id]
  }
  key_vault_secrets_provider { secret_rotation_enabled = true }
  oms_agent {
    log_analytics_workspace_id      = azurerm_log_analytics_workspace.gateway.id
    msi_auth_for_monitoring_enabled = true
  }
  default_node_pool {
    name           = "system"
    node_count     = 1
    vm_size        = var.node_vm_size
    vnet_subnet_id = var.aks_subnet_id
    upgrade_settings { max_surge = "10%" }
  }
  network_profile {
    network_plugin      = "azure"
    network_plugin_mode = "overlay"
    pod_cidr            = "10.252.0.0/16"
    service_cidr        = "10.253.0.0/16"
    dns_service_ip      = "10.253.0.10"
    network_policy      = "calico"
    outbound_type       = "loadBalancer"
    load_balancer_sku   = "standard"
  }
  depends_on = [azurerm_role_assignment.network, azurerm_monitor_data_collection_rule.gateway]
  lifecycle { ignore_changes = [microsoft_defender] }
}
resource "azurerm_role_assignment" "operator" {
  scope                = azurerm_kubernetes_cluster.aks.id
  role_definition_name = "Azure Kubernetes Service RBAC Cluster Admin"
  principal_id         = var.operator_object_id
}
resource "azurerm_role_assignment" "images" {
  count                = var.bootstrap_acr_id == null ? 0 : 1
  scope                = var.bootstrap_acr_id
  role_definition_name = "AcrPull"
  principal_id         = azurerm_kubernetes_cluster.aks.kubelet_identity[0].object_id
}
resource "azurerm_user_assigned_identity" "runtime" {
  for_each            = toset(["litellm", "litellm-dedicated", "fastmcp", "blob-seed"])
  name                = "${var.name}-${each.key}"
  resource_group_name = azurerm_resource_group.aks.name
  location            = var.location
}
resource "azurerm_federated_identity_credential" "runtime" {
  for_each                  = { for pair in setproduct(["gateway-shared", "gateway-dedicated", "gateway-user"], ["litellm", "fastmcp", "blob-seed"]) : "${pair[0]}-${pair[1]}" => { namespace = pair[0], service_account = pair[1], identity = pair[0] == "gateway-dedicated" && pair[1] == "litellm" ? "litellm-dedicated" : pair[1] } }
  name                      = each.key
  user_assigned_identity_id = azurerm_user_assigned_identity.runtime[each.value.identity].id
  audience                  = ["api://AzureADTokenExchange"]
  issuer                    = azurerm_kubernetes_cluster.aks.oidc_issuer_url
  subject                   = "system:serviceaccount:${each.value.namespace}:${each.value.service_account}"
}
output "contract" {
  value = {
    id                                  = azurerm_kubernetes_cluster.aks.id
    name                                = azurerm_kubernetes_cluster.aks.name
    resource_group_name                 = azurerm_resource_group.aks.name
    oidc_issuer                         = azurerm_kubernetes_cluster.aks.oidc_issuer_url
    kubelet_principal_id                = azurerm_kubernetes_cluster.aks.kubelet_identity[0].object_id
    secrets_provider_principal_id       = azurerm_kubernetes_cluster.aks.key_vault_secrets_provider[0].secret_identity[0].object_id
    identities                          = { for k, v in azurerm_user_assigned_identity.runtime : k => { id = v.id, client_id = v.client_id, principal_id = v.principal_id } }
    bootstrap_acr_id                    = var.bootstrap_acr_id
    namespaces                          = ["gateway-shared", "gateway-dedicated", "gateway-user"]
    log_analytics_workspace_id          = azurerm_log_analytics_workspace.gateway.id
    log_analytics_workspace_customer_id = azurerm_log_analytics_workspace.gateway.workspace_id
    log_analytics_table                 = "ContainerLogV2"
  }
}
