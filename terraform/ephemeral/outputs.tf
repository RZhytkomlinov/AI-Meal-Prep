output "search_endpoint" {
  value       = "https://${azurerm_search_service.main.name}.search.windows.net"
  description = "Stable across teardowns, because the name is derived from name_suffix."
}

output "search_service_name" {
  value = azurerm_search_service.main.name
}

output "env_file_fragment" {
  description = <<-EOT
    The Search half of api/.env: `terraform output -raw env_file_fragment`.
    Identical on every apply, so after the first time there is nothing to
    copy - the teardown cycle leaves .env alone.
  EOT
  value       = <<-EOT
    SEARCH_ENDPOINT=https://${azurerm_search_service.main.name}.search.windows.net
    SEARCH_KEY=
    SEARCH_INDEX_NAME=recipes-index
    SEARCH_USE_SEMANTIC_RANKER=${var.search_sku != "free" && var.semantic_search_sku != null}
  EOT
}
