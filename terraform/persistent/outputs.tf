output "resource_group_name" {
  value       = azurerm_resource_group.main.name
  description = "Consumed by the ephemeral layer through terraform_remote_state."
}

output "location" {
  value = azurerm_resource_group.main.location
}

output "developer_principal_id" {
  value       = var.developer_principal_id
  description = "Passed through so the ephemeral layer grants Search roles to the same identity."
}

output "naming" {
  value = {
    project     = var.project
    environment = var.environment
    name_suffix = var.name_suffix
  }
  description = "So the ephemeral layer names the search service the same way."
}

output "blob_account_url" {
  value = azurerm_storage_account.main.primary_blob_endpoint
}

output "cosmos_endpoint" {
  value = azurerm_cosmosdb_account.main.endpoint
}

output "sql_server_fqdn" {
  value = azurerm_mssql_server.main.fully_qualified_domain_name
}

output "azure_openai_endpoint" {
  value = azurerm_cognitive_account.openai.endpoint
}

output "applicationinsights_connection_string" {
  value     = azurerm_application_insights.main.connection_string
  sensitive = true
}

output "env_file_fragment" {
  description = <<-EOT
    The persistent half of api/.env. Print it with
    `terraform output -raw env_file_fragment`. Every key is deliberately
    blank: this layer is keyless throughout.
  EOT
  value       = <<-EOT
    AZURE_SQL_SERVER=${azurerm_mssql_server.main.fully_qualified_domain_name}
    AZURE_SQL_DATABASE=${azurerm_mssql_database.main.name}
    USE_DB_AUTH_MI=true
    # Blank on purpose: set this only where the API runs as the managed
    # identity. Locally it must stay empty so DefaultAzureCredential uses
    # your `az login` instead of hunting for an identity that is not there.
    AZURE_SQL_MI_ID=

    COSMOS_ENDPOINT=${azurerm_cosmosdb_account.main.endpoint}
    COSMOS_KEY=
    COSMOS_DATABASE=${azurerm_cosmosdb_sql_database.main.name}

    BLOB_ACCOUNT_URL=${azurerm_storage_account.main.primary_blob_endpoint}
    BLOB_CONNECTION_STRING=
    BLOB_CONTAINER=${azurerm_storage_container.uploads.name}
    INGEST_QUEUE_NAME=${azurerm_storage_queue.ingestion.name}

    LLM_CHAT_MODEL=azure_openai:${azurerm_cognitive_deployment.chat.name}
    LLM_EMBEDDING_MODEL=azure_openai:${azurerm_cognitive_deployment.embedding.name}
    AZURE_OPENAI_ENDPOINT=${azurerm_cognitive_account.openai.endpoint}
    AZURE_OPENAI_API_KEY=
  EOT
}

output "managed_identity_client_id" {
  description = "Client id for AZURE_SQL_MI_ID, to be set only on deployed compute."
  value       = one(azurerm_user_assigned_identity.sql[*].client_id)
}
