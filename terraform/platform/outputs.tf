output "resource_group_name" {
  value       = azurerm_resource_group.main.name
  description = "Consumed by the search layer through terraform_remote_state."
}

output "location" {
  value = azurerm_resource_group.main.location
}

output "developer_principal_id" {
  value       = var.developer_principal_id
  description = "Passed through so the search layer grants Search roles to the same identity."
}

output "naming" {
  value = {
    project     = var.project
    environment = var.environment
    name_suffix = var.name_suffix
  }
  description = "So the search layer names the search service the same way."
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

output "document_intelligence_endpoint" {
  description = <<-EOT
    The OCR endpoint, in its custom-subdomain form. The regional form
    (westeurope.api.cognitive.microsoft.com) would also answer, but only to a
    key: it names no resource, so a bearer token has nothing to be scoped to.
  EOT
  value       = azurerm_cognitive_account.document_intelligence.endpoint
}

output "content_safety_endpoint" {
  description = <<-EOT
    The Content Safety endpoint, in its custom-subdomain form, for the same
    reason as the OCR one: the regional form answers only to a key.
  EOT
  value       = azurerm_cognitive_account.content_safety.endpoint
}

output "applicationinsights_connection_string" {
  value     = azurerm_application_insights.main.connection_string
  sensitive = true
}

output "env_file_fragment" {
  description = <<-EOT
    The platform layer's half of api/.env. Print it with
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

    DOCUMENT_INTELLIGENCE_ENDPOINT=${azurerm_cognitive_account.document_intelligence.endpoint}
    DOCUMENT_INTELLIGENCE_KEY=
    CONTENT_SAFETY_ENDPOINT=${azurerm_cognitive_account.content_safety.endpoint}
    CONTENT_SAFETY_KEY=
  EOT
}

output "managed_identity_client_id" {
  description = "Client id for AZURE_SQL_MI_ID, to be set only on deployed compute."
  value       = one(azurerm_user_assigned_identity.sql[*].client_id)
}

output "managed_identity_id" {
  description = "Resource id of the apps' identity, for a Container App's identity block."
  value       = one(azurerm_user_assigned_identity.sql[*].id)
}

output "managed_identity_principal_id" {
  description = "Principal id, so the search and app layers can assign their own roles to it."
  value       = one(azurerm_user_assigned_identity.sql[*].principal_id)
}

# --- What the app layer needs, which env_file_fragment only had inline -------

output "log_analytics_workspace_id" {
  description = "Where the Container Apps environment sends its logs."
  value       = azurerm_log_analytics_workspace.main.id
}

output "sql_database_name" {
  value = azurerm_mssql_database.main.name
}

output "cosmos_database_name" {
  value = azurerm_cosmosdb_sql_database.main.name
}

output "blob_container" {
  value = azurerm_storage_container.uploads.name
}

output "ingest_queue_name" {
  value = azurerm_storage_queue.ingestion.name
}

output "chat_deployment_name" {
  value = azurerm_cognitive_deployment.chat.name
}

output "embedding_deployment_name" {
  value = azurerm_cognitive_deployment.embedding.name
}

# --- The deploy pipeline's identity -----------------------------------------
#
# Identifiers, not credentials: with OIDC there is no secret to store, so
# these are GitHub *variables* rather than secrets. Nothing here is sensitive -
# a client id names an identity, it does not authenticate as one.
output "deploy_client_id" {
  description = "AZURE_CLIENT_ID for the deploy workflow."
  value       = azurerm_user_assigned_identity.deploy.client_id
}

output "deploy_tenant_id" {
  description = "AZURE_TENANT_ID for the deploy workflow."
  value       = azurerm_user_assigned_identity.deploy.tenant_id
}

output "deploy_subscription_id" {
  description = "AZURE_SUBSCRIPTION_ID for the deploy workflow."
  value       = data.azurerm_client_config.current.subscription_id
}
