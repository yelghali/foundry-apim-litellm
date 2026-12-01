locals {
  knowledge_acl_index_name          = "demo-knowledge-acl"
  knowledge_acl_source_name         = "demo-acl-source"
  knowledge_acl_base_name           = "demo-knowledge-acl"
  knowledge_acl_excluded_index_name = "demo-knowledge-acl-excluded"
  knowledge_acl_api_version         = "2026-10-01"
}

# Trusted synthetic-document publisher only; the baseline Blob index is untouched.
resource "azurerm_role_assignment" "knowledge_acl_publisher" {
  for_each             = var.operator_object_id == null ? toset([]) : toset([local.knowledge_acl_index_name, local.knowledge_acl_excluded_index_name])
  scope                = "${azurerm_search_service.knowledge.id}/indexes/${each.value}"
  role_definition_name = "Search Index Data Contributor"
  principal_id         = var.operator_object_id
}
