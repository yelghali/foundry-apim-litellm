terraform {
  required_version = ">= 1.9"
  backend "local" { path = "../../.local/apim.tfstate" }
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
variable "apim_subnet_id" { type = string }
variable "publisher_email" { type = string }
variable "allow_demo_self_signed_backend" {
  description = "Explicit demo-only opt-in for the locally generated LiteLLM certificate. Production requires a trusted backend certificate."
  type        = bool
  default     = false
}
variable "litellm_private_ip" {
  type = string
  validation {
    condition     = can(cidrhost("${var.litellm_private_ip}/32", 0))
    error_message = "Supply the reserved private LiteLLM IPv4 address from network."
  }
}
resource "azurerm_resource_group" "apim" {
  name     = "${var.name}-apim"
  location = var.location
}
resource "azurerm_api_management" "gateway" {
  name                 = "${var.name}-apim"
  resource_group_name  = azurerm_resource_group.apim.name
  location             = var.location
  publisher_name       = "Foundry gateway"
  publisher_email      = var.publisher_email
  sku_name             = "StandardV2_1"
  virtual_network_type = "External"
  virtual_network_configuration { subnet_id = var.apim_subnet_id }
  identity { type = "SystemAssigned" }
}
resource "azurerm_api_management_backend" "litellm" {
  name                = "litellm-private"
  resource_group_name = azurerm_resource_group.apim.name
  api_management_name = azurerm_api_management.gateway.name
  protocol            = "http"
  url                 = "https://${var.litellm_private_ip}:443"
  tls {
    validate_certificate_chain = !var.allow_demo_self_signed_backend
    validate_certificate_name  = !var.allow_demo_self_signed_backend
  }
}
output "contract" {
  value = {
    id                  = azurerm_api_management.gateway.id
    name                = azurerm_api_management.gateway.name
    resource_group_name = azurerm_resource_group.apim.name
    gateway_url         = azurerm_api_management.gateway.gateway_url
    principal_id        = azurerm_api_management.gateway.identity[0].principal_id
    backend_id          = azurerm_api_management_backend.litellm.name
    backend_url         = azurerm_api_management_backend.litellm.url
  }
}
