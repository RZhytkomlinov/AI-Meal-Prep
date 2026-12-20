output "api_url" {
  description = "The deployed API. Cold-starts when api_min_replicas is 0."
  value       = "https://${azurerm_container_app.api.ingress[0].fqdn}"
}

output "ui_url" {
  description = "Static Web App hostname. The API's CORS_ORIGINS is set to exactly this."
  value       = "https://${azurerm_static_web_app.ui.default_host_name}"
}

output "registry_login_server" {
  description = "For `az acr login`, and the prefix of the tag the deploy workflow pushes."
  value       = azurerm_container_registry.main.login_server
}

output "image" {
  description = "The image reference every app is currently pinned to."
  value       = local.image
}

output "mcp_internal_fqdns" {
  description = <<-EOT
    The tool servers' internal hostnames. They resolve only inside the
    Container Apps environment; a request from outside does not reach them,
    which is the point of an internal ingress.
  EOT
  value       = { for key, app in azurerm_container_app.mcp : key => app.ingress[0].fqdn }
}

output "ui_deployment_token" {
  description = "Static Web Apps deployment token, for the UI half of the deploy workflow."
  value       = azurerm_static_web_app.ui.api_key
  sensitive   = true
}

output "ui_env_fragment" {
  description = <<-EOT
    The UI's build-time configuration: `terraform output -raw ui_env_fragment`
    into `simple_ui/.env`. Vite inlines these at build time, so the UI must be
    rebuilt when the API's hostname changes.
  EOT
  value       = <<-EOT
    VITE_API_BASE_URL=https://${azurerm_container_app.api.ingress[0].fqdn}
    VITE_AZURE_CLIENT_ID=${var.entra_client_id}
    VITE_AZURE_TENANT_ID=${var.entra_tenant_id}
  EOT
}
