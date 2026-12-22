/**
 * Platform layer: the stores, the model, observability and identity -
 * everything the application depends on and nothing it is deployed as.
 *
 * Nothing here has a fixed hourly charge of any size. Azure OpenAI bills per
 * token, Cosmos is serverless and bills per request, the SQL database is
 * serverless and pauses when idle, and Blob and Log Analytics cost pennies at
 * this volume. So this layer is applied once and left alone.
 *
 * The one resource with a real idle cost - Azure AI Search - lives in
 * ../search, which can be applied and destroyed around a test session. See
 * ../README.md for why each layer is separate.
 */

locals {
  # Hyphens where the resource type allows them, nothing where it does not
  # (storage accounts and Cosmos account names reject them).
  base      = "${var.project}-${var.environment}-${var.name_suffix}"
  base_flat = "${var.project}${var.environment}${var.name_suffix}"

  # A blank override means "generate the name"; a value means "adopt the
  # resource that already carries this name" (see imports.tf).
  rg_name         = var.resource_group_name != "" ? var.resource_group_name : "rg-${local.base}"
  openai_name     = var.openai_account_name != "" ? var.openai_account_name : "oai-${local.base}"
  sql_server_name = var.sql_server_name != "" ? var.sql_server_name : "sql-${local.base}"

  tags = merge({
    project     = var.project
    environment = var.environment
    managed_by  = "terraform"
    layer       = "platform"
  }, var.tags)
}

resource "azurerm_resource_group" "main" {
  name     = local.rg_name
  location = var.location
  tags     = local.tags
}

# --- Blob Storage: uploaded recipe files, and the ingestion queue -----------

resource "azurerm_storage_account" "main" {
  name                     = local.base_flat
  resource_group_name      = azurerm_resource_group.main.name
  location                 = azurerm_resource_group.main.location
  account_tier             = "Standard"
  account_replication_type = "LRS"
  min_tls_version          = "TLS1_2"

  # The application never uses an access key: it authenticates with
  # DefaultAzureCredential against BLOB_ACCOUNT_URL. Key access stays enabled
  # at the control plane only because Terraform creates the container and the
  # queue through the data plane, and on a first apply the role assignment
  # below does not exist yet - so disabling keys here makes the very apply
  # that grants the role fail. Leave BLOB_CONNECTION_STRING blank in .env.
  shared_access_key_enabled = true

  blob_properties {
    # Uploaded recipes are the source of truth for the search index, so a
    # mistaken delete is recoverable for a week.
    delete_retention_policy {
      days = 7
    }

    # Soft delete covers a deleted blob; versioning covers an overwritten one,
    # which is the failure mode that matters now that all three layers keep
    # their state here. A corrupt or truncated state file is written, not
    # deleted, and state is the only thing in this project that cannot be
    # rebuilt from the repository - three resources are adopted, one of them
    # a free-tier offer that cannot be recreated. The whole history is a few
    # hundred KB of a 70 KB file.
    versioning_enabled = true
  }

  tags = local.tags
}

resource "azurerm_storage_container" "uploads" {
  name                  = "recipe-uploads"
  storage_account_id    = azurerm_storage_account.main.id
  container_access_type = "private"
}

# Where all three layers keep their state, this one included. Versioning is on
# so a bad apply or a lost migration can be rolled back to the previous blob:
# state is the one thing here that cannot be rebuilt from the repository.
# See the backend block in versions.tf.
resource "azurerm_storage_container" "tfstate" {
  name                  = "tfstate"
  storage_account_id    = azurerm_storage_account.main.id
  container_access_type = "private"
}

resource "azurerm_storage_queue" "ingestion" {
  name               = "recipe-ingestion"
  storage_account_id = azurerm_storage_account.main.id
}

# --- Cosmos DB: plan state, pantry, memory, LangGraph checkpoints -----------

resource "azurerm_cosmosdb_account" "main" {
  name                = local.base
  resource_group_name = azurerm_resource_group.main.name
  location            = azurerm_resource_group.main.location
  offer_type          = "Standard"
  kind                = "GlobalDocumentDB"

  # Free tier beats serverless here. Serverless bills per request unit and
  # costs nothing idle, but the free tier covers the first 1000 RU/s and
  # 25 GB outright - more than this project will ever use - and the two are
  # mutually exclusive. Free tier can only be set when the account is
  # created, and only one account per subscription may hold it.
  free_tier_enabled = var.cosmos_free_tier

  dynamic "capabilities" {
    for_each = var.cosmos_serverless ? [1] : []
    content {
      name = "EnableServerless"
    }
  }

  lifecycle {
    precondition {
      condition     = !(var.cosmos_free_tier && var.cosmos_serverless)
      error_message = "cosmos_free_tier and cosmos_serverless are mutually exclusive; the free tier needs provisioned throughput."
    }
  }

  # Keys off. The app reads COSMOS_ENDPOINT with DefaultAzureCredential and
  # the data-plane role assigned below; COSMOS_KEY stays blank.
  local_authentication_enabled = false

  consistency_policy {
    # Session is the default and the right one here: one user's agent run
    # reads its own writes, and there is no cross-user ordering requirement.
    consistency_level = "Session"
  }

  geo_location {
    location          = azurerm_resource_group.main.location
    failover_priority = 0
  }

  tags = local.tags
}

resource "azurerm_cosmosdb_sql_database" "main" {
  name                = var.cosmos_database_name
  resource_group_name = azurerm_resource_group.main.name
  account_name        = azurerm_cosmosdb_account.main.name

  # Shared across every container, so the five containers below cost one
  # allocation rather than five. Null under serverless, where throughput is
  # not provisioned at all.
  throughput = var.cosmos_serverless ? null : var.cosmos_throughput
}

resource "azurerm_cosmosdb_sql_container" "containers" {
  # Partitioned by /user_id throughout, so one agent run reads a single
  # partition. docs/azure-resources.md lists what each one holds.
  for_each = toset([
    "week_plans",
    "pantry",
    "grocery_lists",
    "memory",
  ])

  name                = each.value
  resource_group_name = azurerm_resource_group.main.name
  account_name        = azurerm_cosmosdb_account.main.name
  database_name       = azurerm_cosmosdb_sql_database.main.name
  partition_key_paths = ["/user_id"]
  partition_key_kind  = "Hash"
}

# LangGraph's CosmosDBSaver reads and writes by /partition_key, so checkpoints
# cannot share the /user_id layout above.
resource "azurerm_cosmosdb_sql_container" "checkpoints" {
  name                = "checkpoints"
  resource_group_name = azurerm_resource_group.main.name
  account_name        = azurerm_cosmosdb_account.main.name
  database_name       = azurerm_cosmosdb_sql_database.main.name
  partition_key_paths = ["/partition_key"]
  partition_key_kind  = "Hash"
}

# Same container under a new address. Without this, Terraform could try to
# create the new one before destroying the old one of the same name.
moved {
  from = azurerm_cosmosdb_sql_container.containers["checkpoints"]
  to   = azurerm_cosmosdb_sql_container.checkpoints
}

# --- Azure SQL: users, allergies, preferences -------------------------------

resource "azurerm_mssql_server" "main" {
  name                = local.sql_server_name
  resource_group_name = azurerm_resource_group.main.name
  location            = azurerm_resource_group.main.location
  version             = "12.0"

  # No SQL login at all. Allergies are a hard safety constraint read from this
  # database, so the fewer credentials that can reach it, the better.
  azuread_administrator {
    login_username              = var.sql_admin_login
    object_id                   = var.sql_admin_object_id
    azuread_authentication_only = var.sql_azuread_only
  }

  tags = local.tags
}

resource "azurerm_mssql_database" "main" {
  name      = var.sql_database_name
  server_id = azurerm_mssql_server.main.id

  # Serverless General Purpose: compute pauses after an idle period and stops
  # billing. The trade is a cold start of roughly a minute on the first query
  # after a pause, which is fine for a dev environment and is the reason this
  # database can sit in the platform layer at all.
  sku_name = "GP_S_Gen5_2"

  # Terraform defaults this to "Geo", which bills for geo-redundant backup
  # storage. "Local" is what the free offer provisions and is the only value
  # that keeps the database at zero cost. Changing it is a real, billable
  # difference, not cosmetic - the first plan against the adopted database
  # tried to flip it.
  storage_account_type        = var.sql_backup_redundancy
  min_capacity                = var.sql_min_capacity
  auto_pause_delay_in_minutes = var.sql_auto_pause_minutes
  max_size_gb                 = 32
  collation                   = "SQL_Latin1_General_CP1_CI_AS"

  tags = local.tags
}

resource "azurerm_mssql_firewall_rule" "azure_services" {
  name             = "AllowAzureServices"
  server_id        = azurerm_mssql_server.main.id
  start_ip_address = "0.0.0.0"
  end_ip_address   = "0.0.0.0"
}

resource "azurerm_mssql_firewall_rule" "developer" {
  count = var.developer_ip_address == "" ? 0 : 1

  name             = "AllowDeveloper"
  server_id        = azurerm_mssql_server.main.id
  start_ip_address = var.developer_ip_address
  end_ip_address   = var.developer_ip_address
}

# --- Models -----------------------------------------------------------------

resource "azurerm_cognitive_account" "openai" {
  name                = local.openai_name
  resource_group_name = azurerm_resource_group.main.name
  location            = var.openai_location
  kind                = "OpenAI"
  sku_name            = "S0"

  # langchain-openai builds its URLs against https://<name>.openai.azure.com,
  # which only exists when the account has a custom subdomain.
  custom_subdomain_name = local.openai_name

  # Keyless: the app holds a token from DefaultAzureCredential and the
  # Cognitive Services OpenAI User role below. AZURE_OPENAI_API_KEY stays
  # blank.
  local_auth_enabled = false

  tags = local.tags
}

# Chat and embeddings must be separate deployments, each named after its
# model, so LLM_CHAT_MODEL=azure_openai:gpt-4o-mini needs no further mapping.
resource "azurerm_cognitive_deployment" "chat" {
  name                 = var.chat_model.name
  cognitive_account_id = azurerm_cognitive_account.openai.id

  model {
    format  = "OpenAI"
    name    = var.chat_model.name
    version = var.chat_model.version
  }

  sku {
    name     = "Standard"
    capacity = var.chat_model.capacity
  }
}

resource "azurerm_cognitive_deployment" "embedding" {
  name                 = var.embedding_model.name
  cognitive_account_id = azurerm_cognitive_account.openai.id

  model {
    format  = "OpenAI"
    name    = var.embedding_model.name
    version = var.embedding_model.version
  }

  sku {
    name     = "Standard"
    capacity = var.embedding_model.capacity
  }

  # One deployment at a time per account: concurrent creates on the same
  # Cognitive Services account conflict.
  depends_on = [azurerm_cognitive_deployment.chat]
}

# --- Document Intelligence: OCR for photos and scanned PDFs -----------------

# A second Cognitive Services account, not another deployment on the OpenAI
# one: `prebuilt-read` is a different kind (FormRecognizer) and cannot live on
# a `kind = "OpenAI"` account.
#
# Created rather than adopted, unlike the OpenAI account. The abuse guardrail
# that makes that one un-recreatable applies to model deployments, and this
# account holds none - and F0 carries no soft-delete surprise, so destroying
# and re-creating it is free in both senses.
#
# Nothing stands: an account with no calls bills nothing, so unlike the search
# layer this can be left applied between demos.
resource "azurerm_cognitive_account" "document_intelligence" {
  name                = "di-${local.base}"
  resource_group_name = azurerm_resource_group.main.name
  location            = azurerm_resource_group.main.location
  kind                = "FormRecognizer"
  sku_name            = var.document_intelligence_sku

  # Keyless needs this. The regional endpoint
  # (https://westeurope.api.cognitive.microsoft.com) names no resource, so
  # there is nothing for a token to be scoped to and it accepts keys only;
  # with a custom subdomain the account answers at
  # https://di-<base>.cognitiveservices.azure.com and takes a bearer token
  # against the Cognitive Services User role below.
  custom_subdomain_name = "di-${local.base}"

  # Same reasoning as the OpenAI account: the app holds a token from
  # DefaultAzureCredential, so DOCUMENT_INTELLIGENCE_KEY stays blank and there
  # is no key for anyone to leak.
  local_auth_enabled = false

  tags = local.tags
}

# --- Content Safety ---------------------------------------------------------
#
# Moderation on what a user types, and Prompt Shields on what comes back out of
# the search index. The second is the one this application actually needs: an
# uploaded recipe is untrusted text that reaches the model as retrieved
# context, so a "method" section saying to ignore the allergy list is indirect
# prompt injection, and the allergen guard downstream is deterministic but can
# only check a plan the model has already written.
#
# F0 is free: 5,000 text records a month (a record is 1,000 characters) and
# 1,000 a minute, which is why the code caps how many retrieved chunks one
# search shields and skips chunks too short to carry an instruction. One F0
# account per region per subscription, and West Europe has it - checked with
# `az cognitiveservices account list-skus --kind ContentSafety`.
#
# Created rather than adopted, for the same reasons as Document Intelligence:
# no model deployments, so no abuse guardrail to re-roll, and no soft-delete
# on F0. An account with no calls bills nothing, so it stays applied.
resource "azurerm_cognitive_account" "content_safety" {
  name                = "cs-${local.base}"
  resource_group_name = azurerm_resource_group.main.name
  location            = azurerm_resource_group.main.location
  kind                = "ContentSafety"
  sku_name            = var.content_safety_sku

  # Keyless, and for the same reason as the OCR account: the regional endpoint
  # names no resource, so a bearer token has nothing to be scoped to. With the
  # subdomain the account answers at
  # https://cs-<base>.cognitiveservices.azure.com.
  custom_subdomain_name = "cs-${local.base}"
  local_auth_enabled    = false

  tags = local.tags
}

# --- Observability ----------------------------------------------------------

resource "azurerm_log_analytics_workspace" "main" {
  name                = "log-${local.base}"
  resource_group_name = azurerm_resource_group.main.name
  location            = azurerm_resource_group.main.location
  sku                 = "PerGB2018"
  retention_in_days   = 30
  tags                = local.tags
}

resource "azurerm_application_insights" "main" {
  name                = "appi-${local.base}"
  resource_group_name = azurerm_resource_group.main.name
  location            = azurerm_resource_group.main.location
  workspace_id        = azurerm_log_analytics_workspace.main.id
  application_type    = "web"

  # Keyless first, here too. The instrumentation key in the connection string
  # addresses the resource; with local auth off, ingestion additionally needs
  # an Entra token, which `azurerm_role_assignment.metrics` below grants. The
  # 4.x spelling `local_authentication_disabled` is deprecated and gone in
  # azurerm 5, so this is the one that survives the upgrade.
  local_authentication_enabled = false
  tags                         = local.tags
}

# --- Managed identity for the API's SQL connection --------------------------
#
# Created here but not attached to anything: there is no compute yet. At
# deploy time it goes on the Container App, and a contained user must be made
# for it inside the database - an Azure role assignment is not enough:
#
#   CREATE USER [<name>] FROM EXTERNAL PROVIDER;
#   ALTER ROLE db_datareader ADD MEMBER [<name>];
#   ALTER ROLE db_datawriter ADD MEMBER [<name>];
#
# Leave AZURE_SQL_MI_ID blank for local work. The code passes it to
# DefaultAzureCredential as managed_identity_client_id, and a value there
# makes the credential look for a user-assigned identity that does not exist
# on a laptop, instead of falling through to your `az login`.

resource "azurerm_user_assigned_identity" "sql" {
  count = var.managed_identity_name != "" ? 1 : 0

  name                = var.managed_identity_name
  resource_group_name = azurerm_resource_group.main.name
  location            = azurerm_resource_group.main.location
  tags                = local.tags
}

# --- Data-plane access for the developer identity ---------------------------
#
# Each of these is a data-plane role. Owner on the subscription grants none of
# them, which is the usual reason a keyless setup returns 403 from a service
# the portal happily shows you.

resource "azurerm_role_assignment" "blob" {
  scope                = azurerm_storage_account.main.id
  role_definition_name = "Storage Blob Data Contributor"
  principal_id         = var.developer_principal_id
}

resource "azurerm_role_assignment" "queue" {
  # The ingestion worker reads and deletes messages, so Contributor rather
  # than the message-processor role.
  scope                = azurerm_storage_account.main.id
  role_definition_name = "Storage Queue Data Contributor"
  principal_id         = var.developer_principal_id
}

# The developer runs the worker locally against the live service, so the same
# role a container needs.
resource "azurerm_role_assignment" "document_intelligence" {
  count = var.developer_principal_id != "" ? 1 : 0

  scope                = azurerm_cognitive_account.document_intelligence.id
  role_definition_name = "Cognitive Services User"
  principal_id         = var.developer_principal_id
}

# The developer runs the worker and the API locally against the live service.
resource "azurerm_role_assignment" "content_safety" {
  count = var.developer_principal_id != "" ? 1 : 0

  scope                = azurerm_cognitive_account.content_safety.id
  role_definition_name = "Cognitive Services User"
  principal_id         = var.developer_principal_id
}

resource "azurerm_role_assignment" "openai" {
  scope                = azurerm_cognitive_account.openai.id
  role_definition_name = "Cognitive Services OpenAI User"
  principal_id         = var.developer_principal_id
}

resource "azurerm_role_assignment" "metrics" {
  scope                = azurerm_application_insights.main.id
  role_definition_name = "Monitoring Metrics Publisher"
  principal_id         = var.developer_principal_id
}

resource "azurerm_cosmosdb_sql_role_assignment" "data_contributor" {
  resource_group_name = azurerm_resource_group.main.name
  account_name        = azurerm_cosmosdb_account.main.name
  principal_id        = var.developer_principal_id

  # The built-in "Cosmos DB Built-in Data Contributor" definition. Cosmos
  # does not expose its data-plane roles by name the way azurerm_role_
  # assignment does, so the id is constructed: 0...002 is the documented GUID
  # for that built-in role. Scoped to the whole account.
  role_definition_id = "${azurerm_cosmosdb_account.main.id}/sqlRoleDefinitions/00000000-0000-0000-0000-000000000002"
  scope              = azurerm_cosmosdb_account.main.id
}

# --- Data-plane access for the deployed apps --------------------------------
#
# The same set again, for the user-assigned identity the Container Apps run as.
# It lives here rather than in `app/` deliberately: a system-assigned identity
# would be destroyed with the apps, so every bring-up would re-create five sets
# of role assignments - and on this subscription `az role assignment create`
# fails outright with MissingSubscription (see docs/azure-resources.md), so
# re-creating them by hand is not a fallback.
#
# AcrPull is the exception and lives in `app/`, because the registry does.

locals {
  # Null when no identity name is configured, which is how a local-only setup
  # skips all of this.
  app_identity_principal_id = one(azurerm_user_assigned_identity.sql[*].principal_id)
  app_identity_count        = var.managed_identity_name != "" ? 1 : 0
}

resource "azurerm_role_assignment" "app_blob" {
  count = local.app_identity_count

  scope                = azurerm_storage_account.main.id
  role_definition_name = "Storage Blob Data Contributor"
  principal_id         = local.app_identity_principal_id
}

resource "azurerm_role_assignment" "app_queue" {
  count = local.app_identity_count

  scope                = azurerm_storage_account.main.id
  role_definition_name = "Storage Queue Data Contributor"
  principal_id         = local.app_identity_principal_id
}

resource "azurerm_role_assignment" "app_openai" {
  count = local.app_identity_count

  scope                = azurerm_cognitive_account.openai.id
  role_definition_name = "Cognitive Services OpenAI User"
  principal_id         = local.app_identity_principal_id
}

resource "azurerm_role_assignment" "app_document_intelligence" {
  count = local.app_identity_count

  # Only the worker actually calls this - the API never OCRs, because a
  # request must not block for twenty seconds or bill a page - but both
  # containers run under one identity, so the grant covers both.
  scope                = azurerm_cognitive_account.document_intelligence.id
  role_definition_name = "Cognitive Services User"
  principal_id         = local.app_identity_principal_id
}

resource "azurerm_role_assignment" "app_content_safety" {
  count = local.app_identity_count

  # Unlike OCR, both containers really do call this: the API screens what a
  # user types and the worker moderates what they upload.
  scope                = azurerm_cognitive_account.content_safety.id
  role_definition_name = "Cognitive Services User"
  principal_id         = local.app_identity_principal_id
}

resource "azurerm_role_assignment" "app_metrics" {
  count = local.app_identity_count

  # Telemetry ingestion is Entra-authenticated, and the account carries
  # local_authentication_enabled = false, so without this the apps export
  # nothing at all.
  scope                = azurerm_application_insights.main.id
  role_definition_name = "Monitoring Metrics Publisher"
  principal_id         = local.app_identity_principal_id
}

resource "azurerm_cosmosdb_sql_role_assignment" "app_data_contributor" {
  count = local.app_identity_count

  resource_group_name = azurerm_resource_group.main.name
  account_name        = azurerm_cosmosdb_account.main.name
  principal_id        = local.app_identity_principal_id
  role_definition_id  = "${azurerm_cosmosdb_account.main.id}/sqlRoleDefinitions/00000000-0000-0000-0000-000000000002"
  scope               = azurerm_cosmosdb_account.main.id
}

# Only for the subscription id, which the deploy workflow needs and which no
# resource here exposes directly.
data "azurerm_client_config" "current" {}

# --- The deploy pipeline's identity -----------------------------------------
#
# GitHub Actions authenticates as this identity through OIDC: the workflow
# asks GitHub for a short-lived token, Azure trusts it because of the
# federated credential below, and nothing long-lived is stored anywhere. That
# is the whole point - there is no client secret to put in a GitHub secret, to
# rotate, or to leak. The three values the workflow needs (client, tenant and
# subscription id) are identifiers, not credentials, and are published as
# outputs for `gh variable set`.
#
# A user-assigned managed identity rather than an app registration, which is
# the part worth knowing: a federated credential can hang off either, but only
# the managed identity is an ARM resource. An app registration lives in Graph,
# which this configuration deliberately holds no permissions for - the same
# reason the UI's redirect URI has to be registered by hand. So the app
# registration route would mean creating the identity outside Terraform and
# importing it, while this is just a resource.
resource "azurerm_user_assigned_identity" "deploy" {
  name                = "id-deploy-${local.base}"
  resource_group_name = local.rg_name
  location            = var.location
  tags                = local.tags
}

# GitHub presents a SUBJECT, and it is not necessarily the documented
# `repo:<owner>/<name>:...`. This repository has immutable subject claims
# enabled - the default for new repositories - so the real subject carries
# the numeric owner and repository ids:
#
#   repo:RZhytkomlinov@72506889/AI-Meal-Prep@1489983479:ref:refs/heads/main
#
# which is the better form to match, not a quirk to work around. A name-based
# subject is matched by any repository that later holds that name, including
# one deleted and recreated by someone else; the id-based one is not, and it
# survives a rename. That is exactly the guarantee `github_repository`'s
# description claims, so this is the spelling that makes the claim true.
#
# Read the exact prefix from the repository rather than assembling it:
#   gh api repos/<owner>/<name>/actions/oidc/customization/sub --jq .sub_claim_prefix
# An empty `github_subject_prefix` falls back to the legacy name-based form,
# which is still what a repository with `use_immutable_subject: false` sends.
locals {
  github_subject_prefix = (
    var.github_subject_prefix != ""
    ? var.github_subject_prefix
    : "repo:${var.github_repository}"
  )
}

# One credential per subject, because GitHub's subject is not a pattern.
# `ref:refs/heads/main` covers a workflow_dispatch run on main, which is where
# the deploy workflow is pinned; `environment:production` covers the same
# workflow once it declares `environment: production`, which is what adds a
# required-reviewer gate in front of an apply. Both exist so the gate can be
# switched on without a Terraform change - an identity may hold 20.
resource "azurerm_federated_identity_credential" "deploy_main" {
  name = "github-main"

  # `user_assigned_identity_id`, not `parent_id` + `resource_group_name`:
  # azurerm 4.81 deprecates both of those and drops them in 5.x.
  user_assigned_identity_id = azurerm_user_assigned_identity.deploy.id
  audience                  = ["api://AzureADTokenExchange"]
  issuer                    = "https://token.actions.githubusercontent.com"
  subject                   = "${local.github_subject_prefix}:ref:refs/heads/main"
}

resource "azurerm_federated_identity_credential" "deploy_environment" {
  name = "github-environment-production"

  # `user_assigned_identity_id`, not `parent_id` + `resource_group_name`:
  # azurerm 4.81 deprecates both of those and drops them in 5.x.
  user_assigned_identity_id = azurerm_user_assigned_identity.deploy.id
  audience                  = ["api://AzureADTokenExchange"]
  issuer                    = "https://token.actions.githubusercontent.com"
  subject                   = "${local.github_subject_prefix}:environment:production"
}

# Contributor over the one resource group, because the app layer creates the
# registry, the Container Apps environment, five apps and the Static Web App.
# Not subscription scope: a deploy pipeline has no business outside the group
# it deploys into.
resource "azurerm_role_assignment" "deploy_contributor" {
  scope                = azurerm_resource_group.main.id
  role_definition_name = "Contributor"
  principal_id         = azurerm_user_assigned_identity.deploy.principal_id
}

# The state lives in blobs and the backend is keyless, so Contributor is not
# enough on its own - control-plane rights over a storage account do not carry
# data-plane rights over its contents. This is the same distinction that makes
# a subscription Owner get 403 on a blob.
resource "azurerm_role_assignment" "deploy_state" {
  scope                = azurerm_storage_account.main.id
  role_definition_name = "Storage Blob Data Contributor"
  principal_id         = azurerm_user_assigned_identity.deploy.principal_id
}

# The app layer assigns AcrPull to the apps' identity, and assigning a role is
# itself a privileged act that Contributor does not cover. Scoped to the
# resource group, and narrower than User Access Administrator, which also
# grants reading and writing everything else about access.
#
# This is the one grant to think about before applying: an identity that can
# assign roles in a group can grant itself more inside that group. The
# alternative is `manage_acr_pull = false` in the app layer and that single
# assignment made by hand - set deploy_can_assign_roles = false for it.
resource "azurerm_role_assignment" "deploy_rbac" {
  count                = var.deploy_can_assign_roles ? 1 : 0
  scope                = azurerm_resource_group.main.id
  role_definition_name = "Role Based Access Control Administrator"
  principal_id         = azurerm_user_assigned_identity.deploy.principal_id
}
