terraform {
  required_version = ">= 1.9"
  backend "local" { path = "../../.local/network.tfstate" }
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
resource "azurerm_resource_group" "network" {
  name     = "${var.name}-network"
  location = var.location
}
resource "azurerm_virtual_network" "backend" {
  name                = "${var.name}-backend"
  resource_group_name = azurerm_resource_group.network.name
  location            = var.location
  address_space       = ["10.250.0.0/16"]
}
resource "azurerm_virtual_network" "apim" {
  name                = "${var.name}-apim"
  resource_group_name = azurerm_resource_group.network.name
  location            = var.location
  address_space       = ["10.251.0.0/16"]
}
resource "azurerm_subnet" "backend" {
  for_each = {
    aks       = { cidr = "10.250.0.0/22", delegation = null, actions = [] }
    endpoints = { cidr = "10.250.4.0/24", delegation = null, actions = [] }
    agents    = { cidr = "10.250.8.0/24", delegation = "Microsoft.App/environments", actions = ["Microsoft.Network/virtualNetworks/subnets/join/action"] }
    postgres  = { cidr = "10.250.5.0/24", delegation = "Microsoft.DBforPostgreSQL/flexibleServers", actions = ["Microsoft.Network/virtualNetworks/subnets/join/action"] }
  }
  name                 = each.key
  resource_group_name  = azurerm_resource_group.network.name
  virtual_network_name = azurerm_virtual_network.backend.name
  address_prefixes     = [each.value.cidr]
  dynamic "delegation" {
    for_each = each.value.delegation == null ? [] : [each.value]
    content {
      name = each.key
      service_delegation {
        name    = delegation.value.delegation
        actions = delegation.value.actions
      }
    }
  }
}
resource "azurerm_subnet" "apim" {
  name                 = "apim-outbound"
  resource_group_name  = azurerm_resource_group.network.name
  virtual_network_name = azurerm_virtual_network.apim.name
  address_prefixes     = ["10.251.0.0/24"]
  delegation {
    name = "apim"
    service_delegation {
      name    = "Microsoft.Web/serverFarms"
      actions = ["Microsoft.Network/virtualNetworks/subnets/action"]
    }
  }
}
resource "azurerm_network_security_group" "apim" {
  name                = "${var.name}-apim"
  resource_group_name = azurerm_resource_group.network.name
  location            = var.location
}
resource "azurerm_subnet_network_security_group_association" "apim" {
  subnet_id                 = azurerm_subnet.apim.id
  network_security_group_id = azurerm_network_security_group.apim.id
}
resource "azurerm_network_security_group" "agents" {
  name                = "${var.name}-agents"
  resource_group_name = azurerm_resource_group.network.name
  location            = var.location
  security_rule {
    name                       = "deny-internet"
    priority                   = 4000
    direction                  = "Outbound"
    access                     = "Deny"
    protocol                   = "*"
    source_port_range          = "*"
    destination_port_range     = "*"
    source_address_prefix      = "*"
    destination_address_prefix = "Internet"
  }
}
resource "azurerm_subnet_network_security_group_association" "agents" {
  subnet_id                 = azurerm_subnet.backend["agents"].id
  network_security_group_id = azurerm_network_security_group.agents.id
}
resource "azurerm_virtual_network_peering" "backend_apim" {
  name                      = "backend-to-apim"
  resource_group_name       = azurerm_resource_group.network.name
  virtual_network_name      = azurerm_virtual_network.backend.name
  remote_virtual_network_id = azurerm_virtual_network.apim.id
}
resource "azurerm_virtual_network_peering" "apim_backend" {
  name                      = "apim-to-backend"
  resource_group_name       = azurerm_resource_group.network.name
  virtual_network_name      = azurerm_virtual_network.apim.name
  remote_virtual_network_id = azurerm_virtual_network.backend.id
  depends_on                = [azurerm_virtual_network_peering.backend_apim]
}
locals {
  zones = toset(["privatelink.cognitiveservices.azure.com", "privatelink.services.ai.azure.com", "privatelink.openai.azure.com", "privatelink.postgres.database.azure.com", "privatelink.vaultcore.azure.net", "privatelink.blob.core.windows.net", "privatelink.azurecr.io"])
  links = { for pair in setproduct(local.zones, ["backend", "apim"]) : "${pair[0]}-${pair[1]}" => { zone = pair[0], vnet = pair[1] } }
}
resource "azurerm_private_dns_zone" "zones" {
  for_each            = local.zones
  name                = each.key
  resource_group_name = azurerm_resource_group.network.name
}
resource "azurerm_private_dns_zone_virtual_network_link" "links" {
  for_each            = local.links
  name                = each.value.vnet
  private_dns_zone_id = azurerm_private_dns_zone.zones[each.value.zone].id
  virtual_network_id  = each.value.vnet == "backend" ? azurerm_virtual_network.backend.id : azurerm_virtual_network.apim.id
}
output "contract" {
  value = {
    resource_group_name  = azurerm_resource_group.network.name
    backend_vnet_id      = azurerm_virtual_network.backend.id
    apim_vnet_id         = azurerm_virtual_network.apim.id
    subnet_ids           = merge({ for k, v in azurerm_subnet.backend : k => v.id }, { apim = azurerm_subnet.apim.id })
    private_dns_zone_ids = { for k, v in azurerm_private_dns_zone.zones : k => v.id }
    litellm_private_ip   = "10.250.0.10"
    litellm_private_ips  = { shared = "10.250.0.10", dedicated = "10.250.0.12", user = "10.250.0.13" }
    fastmcp_private_ip   = "10.250.0.11"
    demo_private_ip      = "10.250.0.14"
    foundry_subnet_cidr  = azurerm_subnet.backend["agents"].address_prefixes[0]
    apim_subnet_cidr     = azurerm_subnet.apim.address_prefixes[0]
  }
}
