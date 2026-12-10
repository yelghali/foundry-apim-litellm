terraform {
  required_version = ">= 1.9"
  backend "local" { path = "../../.local/foundry.tfstate" }
  required_providers {
    azurerm = { source = "hashicorp/azurerm", version = "~> 5.9" }
    azapi   = { source = "Azure/azapi", version = "~> 2.8" }
  }
}
provider "azurerm" {
  features {}
  subscription_id                 = var.subscription_id
  tenant_id                       = var.tenant_id
  resource_provider_registrations = "none"
}
provider "azapi" {
  subscription_id = var.subscription_id
  tenant_id       = var.tenant_id
}
variable "subscription_id" { type = string }
variable "tenant_id" { type = string }
variable "name" { type = string }
variable "location" {
  type    = string
  default = "eastus2"
}
variable "endpoint_subnet_id" { type = string }
variable "agent_subnet_id" { type = string }
variable "private_dns_zone_ids" { type = list(string) }
variable "operator_object_id" { type = string }
variable "litellm_principal_id" { type = string }
variable "hosted_agent_principal_ids" {
  description = "Instance identities returned by native hosted-agent deployment; grant new model-account inference explicitly."
  type        = set(string)
  default     = []
}
variable "additional_model_principal_ids" {
  type    = set(string)
  default = []
}
variable "native_project_acr_assignment_name" {
  description = "Use native azd ARM guid(scope,projectPrincipal,roleDefinitionId) so both tools agree on the same grant."
  type        = string
  default     = null
}
variable "deploy_model" {
  type    = bool
  default = true
}
variable "model_name" {
  description = "Model/deployment name. Existing labs retain their default; select an available model for new deployments."
  type        = string
  default     = "gpt-4o-mini"
}
variable "model_version" {
  description = "Explicit model version supported in the selected region."
  type        = string
  default     = "2024-07-18"
}
variable "model_capacity" {
  description = "GlobalStandard quota units (1,000 TPM each for this deployment). Ten units support sequential educational end-to-end tests."
  type        = number
  default     = 10
  validation {
    condition     = var.model_capacity > 0 && floor(var.model_capacity) == var.model_capacity
    error_message = "Model capacity must be a positive integer quota allocation."
  }
}
variable "bootstrap_acr_id" {
  description = "Optional temporary bootstrap registry. Native deployments should use this root's private registry."
  type        = string
  default     = null
}
variable "registry_dns_zone_id" { type = string }
variable "aks_kubelet_principal_id" {
  type    = string
  default = null
}
resource "azurerm_resource_group" "foundry" {
  name     = "${var.name}-foundry"
  location = var.location
}
module "foundry" {
  source               = "../modules/foundry"
  name                 = var.name
  resource_group_id    = azurerm_resource_group.foundry.id
  resource_group_name  = azurerm_resource_group.foundry.name
  location             = var.location
  pe_location          = var.location
  pe_subnet_id         = var.endpoint_subnet_id
  agent_subnet_id      = var.agent_subnet_id
  private_dns_zone_ids = var.private_dns_zone_ids
  model                = var.deploy_model ? { name = var.model_name, version = var.model_version, sku = "GlobalStandard", capacity = var.model_capacity } : null
}
module "project" {
  source                  = "../modules/project"
  name                    = "gateway"
  account_id              = module.foundry.account.id
  account_endpoint        = module.foundry.account.endpoint
  location                = var.location
  subscription_id         = var.subscription_id
  developer_principal_ids = [var.operator_object_id]
  depends_on              = [module.foundry]
}
resource "azurerm_role_assignment" "model" {
  for_each             = { litellm = var.litellm_principal_id, project = module.project.project.principal_id }
  scope                = module.foundry.account.id
  role_definition_name = "Cognitive Services OpenAI User"
  principal_id         = each.value
}
resource "azurerm_role_assignment" "project_account" {
  scope              = module.foundry.account.id
  role_definition_id = "/subscriptions/${var.subscription_id}/providers/Microsoft.Authorization/roleDefinitions/53ca6127-db72-4b80-b1b0-d745d6d5456d"
  principal_id       = module.project.project.principal_id
  principal_type     = "ServicePrincipal"
}
resource "azurerm_role_definition" "project_responses" {
  name              = "${var.name}-project-responses"
  scope             = azurerm_resource_group.foundry.id
  description       = "Invoke project Responses without agent management, storage, or control-plane administration."
  assignable_scopes = [azurerm_resource_group.foundry.id]
  permissions {
    actions      = []
    data_actions = ["Microsoft.CognitiveServices/accounts/AIServices/responses/*"]
  }
}
resource "azurerm_role_assignment" "project_responses" {
  for_each           = merge({ litellm = var.litellm_principal_id }, { for id in var.additional_model_principal_ids : id => id })
  scope              = module.project.project.id
  role_definition_id = azurerm_role_definition.project_responses.role_definition_resource_id
  principal_id       = each.value
  principal_type     = "ServicePrincipal"
}
resource "azurerm_role_assignment" "hosted_model" {
  for_each             = setunion(var.hosted_agent_principal_ids, var.additional_model_principal_ids)
  scope                = module.foundry.account.id
  role_definition_name = "Cognitive Services OpenAI User"
  principal_id         = each.value
  principal_type       = "ServicePrincipal"
}
resource "azurerm_role_assignment" "agents" {
  for_each           = merge({ litellm = var.litellm_principal_id, operator = var.operator_object_id }, { for id in var.additional_model_principal_ids : id => id })
  scope              = module.project.project.id
  role_definition_id = "/subscriptions/${var.subscription_id}/providers/Microsoft.Authorization/roleDefinitions/eed3b665-ab3a-47b6-8f48-c9382fb1dad6"
  principal_id       = each.value
}
resource "azurerm_role_assignment" "images" {
  for_each             = var.bootstrap_acr_id == null ? {} : { account = module.foundry.account.principal_id, project = module.project.project.principal_id }
  scope                = var.bootstrap_acr_id
  role_definition_name = "AcrPull"
  principal_id         = each.value
}
resource "azurerm_container_registry" "private" {
  name                          = "${replace(var.name, "-", "")}acr"
  resource_group_name           = azurerm_resource_group.foundry.name
  location                      = var.location
  sku                           = "Premium"
  admin_enabled                 = false
  public_network_access_enabled = false
  network_rule_bypass_option    = "AzureServices"
}
resource "azurerm_private_endpoint" "registry" {
  name                = "${var.name}-acr"
  resource_group_name = azurerm_resource_group.foundry.name
  location            = var.location
  subnet_id           = var.endpoint_subnet_id
  private_service_connection {
    name                           = "registry"
    private_connection_resource_id = azurerm_container_registry.private.id
    subresource_names              = ["registry"]
    is_manual_connection           = false
  }
  private_dns_zone_group {
    name                 = "registry"
    private_dns_zone_ids = [var.registry_dns_zone_id]
  }
}
resource "azurerm_role_assignment" "private_images" {
  for_each             = { account = module.foundry.account.principal_id, project = module.project.project.principal_id }
  scope                = azurerm_container_registry.private.id
  role_definition_name = "AcrPull"
  principal_id         = each.value
  # ARM guid() uses this UUIDv5 namespace and joins its arguments with hyphens.
  name = each.key == "project" ? coalesce(var.native_project_acr_assignment_name, uuidv5(
    "11fb06fb-712d-4ddd-98c7-e71bbd588830",
    join("-", [
      azurerm_container_registry.private.id,
      module.project.project.principal_id,
      "/subscriptions/${var.subscription_id}/providers/Microsoft.Authorization/roleDefinitions/7f951dda-4ed3-4680-a7ca-43fe172d538d"
    ])
  )) : null
}
resource "azurerm_role_assignment" "aks_private_images" {
  count                = var.aks_kubelet_principal_id == null ? 0 : 1
  scope                = azurerm_container_registry.private.id
  role_definition_name = "AcrPull"
  principal_id         = var.aks_kubelet_principal_id
}
output "contract" {
  value = {
    account_id                 = module.foundry.account.id
    account_name               = var.name
    account_principal_id       = module.foundry.account.principal_id
    project_id                 = module.project.project.id
    project_endpoint           = module.project.project.endpoint
    project_principal_id       = module.project.project.principal_id
    model_endpoint             = "https://${var.name}.openai.azure.com/"
    model_deployment           = var.deploy_model ? var.model_name : null
    model_deployment_id        = module.foundry.account.deployment_id
    model_capacity             = var.deploy_model ? var.model_capacity : null
    agent_subnet_id            = var.agent_subnet_id
    registry_id                = azurerm_container_registry.private.id
    registry_login_server      = azurerm_container_registry.private.login_server
    log_analytics_workspace_id = var.log_analytics_workspace_id
    diagnostic_log_categories  = local.foundry_log_categories
    diagnostic_log_table       = "AzureDiagnostics"
  }
}
