locals {
  knowledge_base_name   = "demo-knowledge"
  knowledge_source_name = "demo-blob-source"
  knowledge_index_name  = "demo-knowledge"
  search_api_version    = "2025-11-01-preview"
}

variable "search_location" {
  description = "Agentic retrieval region. Kept separate because Search capacity can differ from the backend region."
  type        = string
  default     = "westus2"
}

# Native indexer + searchIndex knowledge source needs no skillset, model, or embeddings.
resource "azurerm_search_service" "knowledge" {
  name                          = "${var.name}-search"
  resource_group_name           = azurerm_resource_group.data.name
  location                      = var.search_location
  sku                           = "basic"
  replica_count                 = 1
  partition_count               = 1
  public_network_access_enabled = false
  local_authentication_enabled  = false
  semantic_search_sku           = "free"
  identity { type = "SystemAssigned" }
}

resource "azurerm_private_dns_zone" "search" {
  name                = "privatelink.search.windows.net"
  resource_group_name = azurerm_resource_group.data.name
}

resource "azurerm_private_dns_zone_virtual_network_link" "search" {
  name                = "backend"
  private_dns_zone_id = azurerm_private_dns_zone.search.id
  virtual_network_id  = split("/subnets/", var.endpoint_subnet_id)[0]
}

resource "azurerm_private_endpoint" "search" {
  name                = "${var.name}-search"
  resource_group_name = azurerm_resource_group.data.name
  location            = var.location
  subnet_id           = var.endpoint_subnet_id
  private_service_connection {
    name                           = "search"
    private_connection_resource_id = azurerm_search_service.knowledge.id
    subresource_names              = ["searchService"]
    is_manual_connection           = false
  }
  private_dns_zone_group {
    name                 = "search"
    private_dns_zone_ids = [azurerm_private_dns_zone.search.id]
  }
}

resource "azurerm_storage_container" "knowledge" {
  name                  = "knowledge-data"
  storage_account_id    = azurerm_storage_account.mcp.id
  container_access_type = "private"
}

resource "azurerm_search_shared_private_link_service" "knowledge_blob" {
  name               = "knowledge-blob"
  search_service_id  = azurerm_search_service.knowledge.id
  subresource_name   = "blob"
  target_resource_id = azurerm_storage_account.mcp.id
  request_message    = "Foundry IQ blob indexer for ${azurerm_search_service.knowledge.name}"
}

resource "azurerm_role_assignment" "knowledge_blob_reader" {
  scope                = azurerm_storage_container.knowledge.id
  role_definition_name = "Storage Blob Data Reader"
  principal_id         = azurerm_search_service.knowledge.identity[0].principal_id
}

resource "azurerm_role_assignment" "knowledge_seed" {
  count                = var.operator_object_id == null ? 0 : 1
  scope                = azurerm_storage_container.knowledge.id
  role_definition_name = "Storage Blob Data Contributor"
  principal_id         = var.operator_object_id
}

resource "azurerm_role_assignment" "knowledge_reader" {
  for_each             = var.secret_reader_principal_ids
  scope                = azurerm_search_service.knowledge.id
  role_definition_name = "Search Index Data Reader"
  principal_id         = each.value
}

resource "azurerm_role_assignment" "knowledge_operator" {
  for_each             = var.operator_object_id == null ? toset([]) : toset(["Search Service Contributor", "Search Index Data Reader"])
  scope                = azurerm_search_service.knowledge.id
  role_definition_name = each.value
  principal_id         = var.operator_object_id
}
