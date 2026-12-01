terraform {
  required_version = ">= 1.9"
  backend "local" { path = "../../.local/data.tfstate" }
  required_providers {
    azurerm = { source = "hashicorp/azurerm", version = "~> 5.9" }
    azapi   = { source = "Azure/azapi", version = "~> 2.8" }
    random  = { source = "hashicorp/random", version = "~> 3.7" }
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
variable "postgres_location" {
  type    = string
  default = "centralus"
}
variable "postgres_subnet_id" {
  description = "Optional same-region delegated subnet. Null uses Private Link (required for the cross-region live deployment)."
  type        = string
  default     = null
}
variable "endpoint_subnet_id" { type = string }
variable "postgres_dns_zone_id" { type = string }
variable "vault_dns_zone_id" { type = string }
variable "secret_reader_principal_ids" { type = set(string) }
variable "operator_object_id" {
  description = "Optional operator authorized to create lifecycle credentials in this deployment's vault."
  type        = string
  default     = null
}
variable "blob_dns_zone_id" { type = string }
variable "blob_reader_principal_id" {
  type    = string
  default = null
}
variable "blob_seed_principal_id" {
  type    = string
  default = null
}
resource "azurerm_resource_group" "data" {
  name     = "${var.name}-data"
  location = var.location
}
resource "random_password" "postgres" {
  length  = 32
  special = false
}
resource "random_password" "litellm" {
  length  = 40
  special = false
}
resource "azurerm_postgresql_flexible_server" "db" {
  name                          = "${var.name}-pg"
  resource_group_name           = azurerm_resource_group.data.name
  location                      = var.postgres_location
  version                       = "16"
  delegated_subnet_id           = var.postgres_subnet_id
  private_dns_zone_id           = var.postgres_subnet_id == null ? null : var.postgres_dns_zone_id
  public_network_access_enabled = false
  administrator_login           = "litellmadmin"
  administrator_password        = random_password.postgres.result
  sku_name                      = "B_Standard_B1ms"
  storage_mb                    = 32768
  backup_retention_days         = 7
  authentication {
    password_auth_enabled         = true
    active_directory_auth_enabled = false
  }
  lifecycle {
    # Azure chooses an available zone when none is requested.
    ignore_changes = [zone]
    precondition {
      condition     = var.postgres_subnet_id == null || !endswith(lower(var.postgres_dns_zone_id), "/privatelink.postgres.database.azure.com")
      error_message = "Delegated PostgreSQL networking requires a delegated-mode private DNS zone; the network root's privatelink zone is only for Private Link. Leave postgres_subnet_id null for cross-region Private Link."
    }
  }
}
resource "azurerm_private_endpoint" "postgres" {
  count               = var.postgres_subnet_id == null ? 1 : 0
  name                = "${var.name}-postgres"
  resource_group_name = azurerm_resource_group.data.name
  location            = var.location
  subnet_id           = var.endpoint_subnet_id
  private_service_connection {
    name                           = "postgres"
    private_connection_resource_id = azurerm_postgresql_flexible_server.db.id
    subresource_names              = ["postgresqlServer"]
    is_manual_connection           = false
  }
  private_dns_zone_group {
    name                 = "postgres"
    private_dns_zone_ids = [var.postgres_dns_zone_id]
  }
}
resource "azurerm_postgresql_flexible_server_database" "litellm" {
  name      = "litellm"
  server_id = azurerm_postgresql_flexible_server.db.id
  charset   = "UTF8"
  collation = "en_US.utf8"
}
resource "azurerm_postgresql_flexible_server_database" "profiles" {
  for_each  = toset(["shared", "dedicated", "user"])
  name      = "litellm_${each.key}"
  server_id = azurerm_postgresql_flexible_server.db.id
  charset   = "UTF8"
  collation = "en_US.utf8"
}
resource "azurerm_key_vault" "runtime" {
  name                          = "${var.name}-kv"
  resource_group_name           = azurerm_resource_group.data.name
  location                      = var.location
  tenant_id                     = var.tenant_id
  sku_name                      = "standard"
  rbac_authorization_enabled    = true
  public_network_access_enabled = false
  soft_delete_retention_days    = 7
}
resource "azurerm_private_endpoint" "vault" {
  name                = "${var.name}-kv"
  resource_group_name = azurerm_resource_group.data.name
  location            = var.location
  subnet_id           = var.endpoint_subnet_id
  private_service_connection {
    name                           = "vault"
    private_connection_resource_id = azurerm_key_vault.runtime.id
    subresource_names              = ["vault"]
    is_manual_connection           = false
  }
  private_dns_zone_group {
    name                 = "vault"
    private_dns_zone_ids = [var.vault_dns_zone_id]
  }
}
resource "azurerm_role_assignment" "secrets" {
  for_each             = var.secret_reader_principal_ids
  scope                = azurerm_key_vault.runtime.id
  role_definition_name = "Key Vault Secrets User"
  principal_id         = each.value
}
resource "azurerm_role_assignment" "operator_secrets" {
  count                = var.operator_object_id == null ? 0 : 1
  scope                = azurerm_key_vault.runtime.id
  role_definition_name = "Key Vault Secrets Officer"
  principal_id         = var.operator_object_id
}
locals {
  secrets = {
    "postgres-password"  = random_password.postgres.result
    "database-url"       = "postgresql://litellmadmin:${random_password.postgres.result}@${azurerm_postgresql_flexible_server.db.fqdn}:5432/litellm?sslmode=require"
    "litellm-master-key" = "sk-${random_password.litellm.result}"
  }
  profile_database_urls = { for profile in ["shared", "dedicated", "user"] : profile => "postgresql://litellmadmin:${random_password.postgres.result}@${azurerm_postgresql_flexible_server.db.fqdn}:5432/litellm_${profile}?sslmode=require" }
}
# ARM secret writes bootstrap a private vault without opening its data endpoint.
resource "azapi_resource" "secrets" {
  for_each  = toset(["postgres-password", "database-url", "litellm-master-key"])
  type      = "Microsoft.KeyVault/vaults/secrets@2024-11-01"
  name      = each.key
  parent_id = azurerm_key_vault.runtime.id
  body      = { properties = { value = local.secrets[each.key] } }
}
resource "azapi_resource" "profile_database_urls" {
  for_each  = toset(["shared", "dedicated", "user"])
  type      = "Microsoft.KeyVault/vaults/secrets@2024-11-01"
  name      = "database-url-${each.key}"
  parent_id = azurerm_key_vault.runtime.id
  body      = { properties = { value = local.profile_database_urls[each.key] } }
}
resource "azurerm_storage_account" "mcp" {
  name                            = "${replace(var.name, "-", "")}blob"
  resource_group_name             = azurerm_resource_group.data.name
  location                        = var.location
  account_tier                    = "Standard"
  account_replication_type        = "LRS"
  min_tls_version                 = "TLS1_2"
  public_network_access           = "Disabled"
  shared_access_key_enabled       = false
  default_to_oauth_authentication = true
  allow_nested_items_to_be_public = false
}
resource "azurerm_storage_container" "mcp" {
  name                  = "demo-data"
  storage_account_id    = azurerm_storage_account.mcp.id
  container_access_type = "private"
}
resource "azurerm_private_endpoint" "blob" {
  name                = "${var.name}-blob"
  resource_group_name = azurerm_resource_group.data.name
  location            = var.location
  subnet_id           = var.endpoint_subnet_id
  private_service_connection {
    name                           = "blob"
    private_connection_resource_id = azurerm_storage_account.mcp.id
    subresource_names              = ["blob"]
    is_manual_connection           = false
  }
  private_dns_zone_group {
    name                 = "blob"
    private_dns_zone_ids = [var.blob_dns_zone_id]
  }
}
resource "azurerm_role_assignment" "blob_reader" {
  count                = var.blob_reader_principal_id == null ? 0 : 1
  scope                = azurerm_storage_container.mcp.id
  role_definition_name = "Storage Blob Data Reader"
  principal_id         = var.blob_reader_principal_id
}
resource "azurerm_role_assignment" "blob_seed" {
  count                = var.blob_seed_principal_id == null ? 0 : 1
  scope                = azurerm_storage_container.mcp.id
  role_definition_name = "Storage Blob Data Contributor"
  principal_id         = var.blob_seed_principal_id
}
output "contract" {
  value = {
    postgres_id                       = azurerm_postgresql_flexible_server.db.id
    postgres_location                 = azurerm_postgresql_flexible_server.db.location
    postgres_fqdn                     = azurerm_postgresql_flexible_server.db.fqdn
    database                          = azurerm_postgresql_flexible_server_database.litellm.name
    profile_databases                 = { for k, v in azurerm_postgresql_flexible_server_database.profiles : k => v.name }
    profile_database_url_secret_names = { for k in ["shared", "dedicated", "user"] : k => "database-url-${k}" }
    username                          = "litellmadmin"
    port                              = 5432
    sslmode                           = "require"
    key_vault_id                      = azurerm_key_vault.runtime.id
    key_vault_name                    = azurerm_key_vault.runtime.name
    key_vault_uri                     = azurerm_key_vault.runtime.vault_uri
    secret_names                      = ["postgres-password", "database-url", "litellm-master-key"]
    blob_account_url                  = azurerm_storage_account.mcp.primary_blob_endpoint
    blob_container                    = azurerm_storage_container.mcp.name
    blob_account_id                   = azurerm_storage_account.mcp.id
    subscription_id                   = var.subscription_id
    tenant_id                         = var.tenant_id
    search_id                         = azurerm_search_service.knowledge.id
    search_endpoint                   = "https://${azurerm_search_service.knowledge.name}.search.windows.net"
    search_api_version                = local.search_api_version
    knowledge_container               = azurerm_storage_container.knowledge.name
    knowledge_index                   = local.knowledge_index_name
    knowledge_source                  = local.knowledge_source_name
    knowledge_base                    = local.knowledge_base_name
    knowledge_acl_index               = local.knowledge_acl_index_name
    knowledge_acl_source              = local.knowledge_acl_source_name
    knowledge_acl_base                = local.knowledge_acl_base_name
    knowledge_acl_excluded_index      = local.knowledge_acl_excluded_index_name
    knowledge_acl_api_version         = local.knowledge_acl_api_version
    foundry_iq_acl_mcp_url            = "https://${azurerm_search_service.knowledge.name}.search.windows.net/knowledgebases/${local.knowledge_acl_base_name}/mcp?api-version=${local.knowledge_acl_api_version}"
    foundry_iq_mcp_url                = "https://${azurerm_search_service.knowledge.name}.search.windows.net/knowledgebases/${local.knowledge_base_name}/mcp?api-version=${local.search_api_version}"
  }
}
output "runtime_secrets" {
  description = "Private bootstrap only: capture directly into a process/secret store; never print or commit."
  sensitive   = true
  value = {
    postgres_password  = random_password.postgres.result
    database_urls      = local.profile_database_urls
    litellm_master_key = "sk-${random_password.litellm.result}"
  }
}
