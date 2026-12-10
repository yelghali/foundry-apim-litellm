variable "allow_lab_management_audience" {
  description = "Legacy lab compatibility only, not a recommended service-caller default. Normal callers must request the gateway API audience; never enable this in production."
  type        = bool
  default     = false
}
variable "profiles" {
  description = "Explicit API paths, backend IPs and actual gateway API token audiences (app GUID for v2 tokens, not ARM). No default audience; empty means no public APIs."
  type = map(object({
    path           = string
    backend_ip     = string
    audiences      = set(string)
    delegated_user = bool
  }))
  default = {}
  validation {
    condition     = alltrue([for p in values(var.profiles) : length(p.audiences) > 0 && can(regex("^[a-z0-9-]+$", p.path))])
    error_message = "Every published API needs at least one explicit caller audience and a lowercase path segment."
  }
}
variable "browser_origins" {
  description = "Explicit trusted SPA origins; empty keeps browser CORS disabled. Never use wildcard origins."
  type        = set(string)
  default     = []
  validation {
    condition = alltrue([for origin in var.browser_origins :
      can(regex("^https://[a-zA-Z0-9.-]+(:[0-9]+)?$", origin)) ||
      can(regex("^http://localhost:[0-9]+$", origin))
    ])
    error_message = "Use explicit HTTPS origins or a localhost development origin, without paths or wildcards."
  }
}
check "lab_management_audience" {
  assert {
    condition     = var.allow_lab_management_audience || alltrue(flatten([for p in values(var.profiles) : [for a in p.audiences : !startswith(a, "https://management.")]]))
    error_message = "Management audiences require explicit allow_lab_management_audience=true."
  }
}
resource "azurerm_api_management_backend" "profile" {
  for_each            = var.profiles
  name                = "litellm-${each.key}"
  resource_group_name = azurerm_resource_group.apim.name
  api_management_name = azurerm_api_management.gateway.name
  protocol            = "http"
  url                 = "https://${each.value.backend_ip}:443"
  tls {
    validate_certificate_chain = !var.allow_demo_self_signed_backend
    validate_certificate_name  = !var.allow_demo_self_signed_backend
  }
  lifecycle {
    precondition {
      condition     = var.allow_lab_management_audience || alltrue([for a in each.value.audiences : !startswith(a, "https://management.")])
      error_message = "Management-audience tokens are only allowed with the explicit lab flag."
    }
    precondition {
      condition     = !each.value.delegated_user || alltrue([for a in each.value.audiences : !startswith(a, "https://management.")])
      error_message = "Delegated-user routes must use the gateway app audience, never the management audience."
    }
  }
}
resource "azurerm_api_management_api" "profile" {
  for_each              = var.profiles
  name                  = each.key
  resource_group_name   = azurerm_resource_group.apim.name
  api_management_name   = azurerm_api_management.gateway.name
  revision              = "1"
  display_name          = each.key
  path                  = each.value.path
  protocols             = ["https"]
  subscription_required = false
}
resource "azurerm_api_management_api_operation" "profile" {
  for_each            = { for pair in setproduct(keys(var.profiles), ["GET", "POST", "DELETE"]) : "${pair[0]}-${pair[1]}" => { profile = pair[0], method = pair[1] } }
  operation_id        = lower(each.value.method)
  api_name            = azurerm_api_management_api.profile[each.value.profile].name
  api_management_name = azurerm_api_management.gateway.name
  resource_group_name = azurerm_resource_group.apim.name
  display_name        = "${each.value.method} protocol passthrough"
  method              = each.value.method
  url_template        = "/*"
}
resource "azurerm_api_management_api_policy" "profile" {
  for_each            = var.profiles
  api_name            = azurerm_api_management_api.profile[each.key].name
  api_management_name = azurerm_api_management.gateway.name
  resource_group_name = azurerm_resource_group.apim.name
  # Match Azure's rawxml serialization without ignoring actual policy changes.
  xml_content = replace(chomp(templatefile("${path.module}/profile-policy.xml.tftpl", {
    tenant_id      = var.tenant_id
    audiences      = sort(tolist(each.value.audiences))
    delegated_user = each.value.delegated_user
    path           = each.value.path
    backend_id     = azurerm_api_management_backend.profile[each.key].name
    browser_origins = length(var.browser_origins) == 0 ? [] : sort(distinct(concat(
      tolist(var.browser_origins), [trimsuffix(azurerm_api_management.gateway.gateway_url, "/")]
    )))
  })), "/condition='([^']*)'/", "condition=\"$1\"")
}
output "profile_endpoints" {
  value = { for k, v in var.profiles : k => "${azurerm_api_management.gateway.gateway_url}/${v.path}" }
}
