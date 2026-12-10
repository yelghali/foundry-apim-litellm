variable "demo_private_ip" {
  description = "Optional static demo asset service address. Null publishes no demo UI."
  type        = string
  default     = null
  validation {
    condition     = var.demo_private_ip == null ? true : can(cidrhost("${var.demo_private_ip}/32", 0))
    error_message = "The demo requires the explicit private frontend address from the network contract."
  }
}
resource "azurerm_api_management_backend" "demo" {
  count               = var.demo_private_ip == null ? 0 : 1
  name                = "demo-static"
  resource_group_name = azurerm_resource_group.apim.name
  api_management_name = azurerm_api_management.gateway.name
  protocol            = "http"
  url                 = "http://${var.demo_private_ip}:8080"
}
resource "azurerm_api_management_api" "demo" {
  count                 = var.demo_private_ip == null ? 0 : 1
  name                  = "demo-ui"
  resource_group_name   = azurerm_resource_group.apim.name
  api_management_name   = azurerm_api_management.gateway.name
  revision              = "1"
  display_name          = "IQ demo static frontend"
  path                  = "demo"
  protocols             = ["https"]
  subscription_required = false
}
resource "azurerm_api_management_api_operation" "demo" {
  for_each            = var.demo_private_ip == null ? toset([]) : toset(["GET", "HEAD"])
  operation_id        = lower(each.value)
  api_name            = azurerm_api_management_api.demo[0].name
  api_management_name = azurerm_api_management.gateway.name
  resource_group_name = azurerm_resource_group.apim.name
  display_name        = "${each.value} static demo assets"
  method              = each.value
  url_template        = "/*"
}
resource "azurerm_api_management_api_policy" "demo" {
  count               = var.demo_private_ip == null ? 0 : 1
  api_name            = azurerm_api_management_api.demo[0].name
  api_management_name = azurerm_api_management.gateway.name
  resource_group_name = azurerm_resource_group.apim.name
  xml_content         = <<-XML
    <policies>
      <inbound>
        <base />
        <set-backend-service backend-id="${azurerm_api_management_backend.demo[0].name}" />
      </inbound>
      <backend><forward-request timeout="30" /></backend>
      <outbound><base /></outbound>
      <on-error><base /></on-error>
    </policies>
  XML
}
