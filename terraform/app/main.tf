/**
 * App layer: the deployment itself.
 *
 * Azure Container Registry, a consumption-only Container Apps environment,
 * five Container Apps built from one image, and a Static Web App for the UI.
 * Everything that is torn down after a demo lives here; everything that holds
 * data lives in `platform/`.
 *
 * ## Bringing it up
 *
 * The registry has to exist before an app can reference an image in it, so
 * the first apply is in two steps:
 *
 *   terraform -chdir=terraform/app apply -target=azurerm_container_registry.main
 *   # build and push, or run the deploy workflow
 *   terraform -chdir=terraform/app apply
 *
 * After that a redeploy is only a new tag: `apply -var image_tag=<sha>`.
 *
 * ## What it costs
 *
 * ACR Basic is the only standing charge, $0.1666/day with 10 GB included.
 * A consumption-only environment has no environment fee - the $0.10/hour
 * `Environment Management Hour` meter applies to Dedicated workload profiles,
 * which is why there is no `workload_profile` block here at all. Compute is
 * $0.0864 per vCPU-hour and $0.0108 per GiB-hour while a replica is awake,
 * and the API scales to zero. Static Web Apps Free is free.
 *
 * So an idle stack is about five dollars a month, and destroying this layer
 * takes that to nothing.
 */

data "terraform_remote_state" "platform" {
  backend = "azurerm"

  config = {
    resource_group_name  = var.state_resource_group_name
    storage_account_name = var.state_storage_account_name
    container_name       = "tfstate"
    key                  = "platform.tfstate"
    use_azuread_auth     = true
  }
}

# Optional on purpose. The search layer is the one that can bill by the hour,
# so it may legitimately be destroyed while this layer is up; the API then
# starts without retrieval rather than failing to come up at all.
data "terraform_remote_state" "search" {
  count = var.search_endpoint == "" && var.read_search_state ? 1 : 0

  backend = "azurerm"

  config = {
    resource_group_name  = var.state_resource_group_name
    storage_account_name = var.state_storage_account_name
    container_name       = "tfstate"
    key                  = "search.tfstate"
    use_azuread_auth     = true
  }
}

locals {
  platform = data.terraform_remote_state.platform.outputs

  base      = "${var.project}-${var.environment}-${var.name_suffix}"
  base_flat = "${var.project}${var.environment}${var.name_suffix}"

  # Not `coalesce`: it raises an error when every argument is empty rather than
  # returning "", and "" is the normal outcome here - a destroyed search layer
  # leaves a state blob with no outputs, and `read_search_state = false` leaves
  # no data source to read. Both are supposed to deploy an API that starts
  # without retrieval, not to fail the plan.
  search_endpoint = (
    var.search_endpoint != ""
    ? var.search_endpoint
    : try(one(data.terraform_remote_state.search[*].outputs).search_endpoint, "")
  )

  image = "${azurerm_container_registry.main.login_server}/${var.image_repository}:${var.image_tag}"

  # The UI signs in as its own registration where there is one; the API's id
  # is the fallback for the single-registration setup. The deploy workflow
  # requires the value anyway, so that an unset variable cannot pass for a
  # deliberate choice.
  ui_client_id = (
    var.entra_ui_client_id != "" ? var.entra_ui_client_id : var.entra_client_id
  )

  # Explicit scope, else the conventional one derived from the client id, else
  # blank - a conditional rather than `coalesce`, which errors when every
  # argument is empty instead of returning "". Blank is a legitimate state
  # here: entra_client_id defaults to "" and the UI then reports the missing
  # scope itself. Derived from entra_client_id, not ui_client_id: the scope
  # belongs to the API's registration, which is the one that exposes it.
  ui_api_scope = (
    var.entra_api_scope != ""
    ? var.entra_api_scope
    : var.entra_client_id != "" ? "api://${var.entra_client_id}/access_as_user" : ""
  )

  tags = merge({
    project     = var.project
    environment = var.environment
    managed_by  = "terraform"
    layer       = "app"
  }, var.tags)

  # Settings every app shares. AZURE_CLIENT_ID is the one that is easy to
  # forget and fatal to omit: without it DefaultAzureCredential inside the
  # container has no idea which of the subscription's identities it is, and
  # every keyless call fails with no credential found.
  common_env = {
    APP_ENV         = "prod"
    LOG_LEVEL       = var.log_level
    LOG_FORMAT      = "auto"
    AZURE_CLIENT_ID = local.platform.managed_identity_client_id

    APPLICATIONINSIGHTS_CONNECTION_STRING = local.platform.applicationinsights_connection_string
  }

  # What the API and the worker both need: SQL, Cosmos, Blob, the queue, the
  # models and Search.
  data_plane_env = {
    AZURE_SQL_SERVER   = local.platform.sql_server_fqdn
    AZURE_SQL_DATABASE = local.platform.sql_database_name
    USE_DB_AUTH_MI     = "true"
    AZURE_SQL_MI_ID    = local.platform.managed_identity_client_id

    COSMOS_ENDPOINT = local.platform.cosmos_endpoint
    COSMOS_DATABASE = local.platform.cosmos_database_name

    BLOB_ACCOUNT_URL  = local.platform.blob_account_url
    BLOB_CONTAINER    = local.platform.blob_container
    INGEST_QUEUE_NAME = local.platform.ingest_queue_name

    AZURE_OPENAI_ENDPOINT = local.platform.azure_openai_endpoint
    LLM_CHAT_MODEL        = "azure_openai:${local.platform.chat_deployment_name}"
    LLM_EMBEDDING_MODEL   = "azure_openai:${local.platform.embedding_deployment_name}"

    SEARCH_ENDPOINT = local.search_endpoint

    # OCR. Only the worker calls it, but the API shares this map and an
    # unconfigured endpoint is simply inert, so it is cheaper to set once than
    # to maintain a third map for one variable. The custom-subdomain endpoint
    # is what the platform layer emits, which is the form keyless auth needs.
    #
    # `try`, because reading an output the applied state does not hold is a
    # hard error rather than a null - and this one is new, so until somebody
    # applies the platform layer it is absent. Without the fallback this line
    # alone would fail every plan and every apply of this layer, including the
    # pipeline's, before a single resource was touched. Blank is also the
    # honest value for "the account does not exist yet": the app reads it as
    # "OCR is off" and a photo upload fails its own row, which is exactly what
    # a laptop and docker compose already get.
    DOCUMENT_INTELLIGENCE_ENDPOINT = try(local.platform.document_intelligence_endpoint, "")

    # Content Safety, read the same way and for the same reason. Both apps use
    # it, unlike OCR: the API screens what a user types, the worker moderates
    # what they upload. Blank reads as "screening is off", which is what a
    # laptop and docker compose already get.
    CONTENT_SAFETY_ENDPOINT = try(local.platform.content_safety_endpoint, "")

    # The queue is the handover between the two, so neither may fall back to
    # the in-process one: an upload accepted by the API has to be visible to
    # the worker in another container.
    INGEST_USE_IN_PROCESS_QUEUE = "false"
  }

  # One image, three servers, three commands. Each gets its own FQDN, so they
  # can all listen on 8000 rather than the 8001-8003 that docker-compose uses.
  mcp_servers = {
    nutrition = {
      module = "mcp_servers.nutrition_server.main"
      env    = {}
    }
    pantry = {
      module = "mcp_servers.pantry_server.main"
      env = {
        COSMOS_ENDPOINT = local.platform.cosmos_endpoint
        COSMOS_DATABASE = local.platform.cosmos_database_name
      }
    }
    grocery = {
      module = "mcp_servers.grocery_server.main"
      env    = {}
    }
  }
}

# --- Registry ---------------------------------------------------------------

resource "azurerm_container_registry" "main" {
  name                = "cr${local.base_flat}"
  resource_group_name = local.platform.resource_group_name
  location            = local.platform.location

  # Basic includes 10 GB, which is more than one Python image needs. Standard
  # buys 100 GB and geo-replication, neither of which applies here.
  sku = "Basic"

  # Keyless. The apps pull as the managed identity through AcrPull below, and
  # the deploy workflow logs in with its OIDC federated credential, so there
  # is no admin password to leak or rotate.
  admin_enabled = false

  tags = local.tags
}

resource "azurerm_role_assignment" "acr_pull" {
  # The only role assignment in this layer: the others live in `platform/`,
  # where the identity does, so a teardown here does not take them with it.
  # This one has to be here because the registry is.
  #
  # It is also the one thing here that makes the deploy workflow's principal
  # need `Role Based Access Control Administrator` on top of `Contributor` -
  # creating role assignments is how privilege escalation is done, so handing
  # CI that power to save one assignment is a poor trade. If you would rather
  # not, set `manage_acr_pull = false`, and grant it once by hand instead:
  #
  #   az role assignment create --assignee <managed_identity_principal_id> \
  #     --role AcrPull --scope <registry id>
  #
  # Note that on this subscription `az role assignment create` fails with
  # MissingSubscription whatever the arguments; use `az rest` against
  # Microsoft.Authorization/roleAssignments. The registry is destroyed and
  # recreated with this layer, so a hand-granted assignment has to be redone
  # on each bring-up - which is the argument for leaving this at true while
  # you are applying from a laptop.
  count = var.manage_acr_pull ? 1 : 0

  scope                = azurerm_container_registry.main.id
  role_definition_name = "AcrPull"
  principal_id         = local.platform.managed_identity_principal_id
}

# --- Environment --------------------------------------------------------------

resource "azurerm_container_app_environment" "main" {
  name                = "cae-${local.base}"
  resource_group_name = local.platform.resource_group_name
  location            = local.platform.location

  # Consumption only. Declaring a workload_profile block - even the
  # "Consumption" one - puts the environment on the Dedicated plan and starts
  # the $0.10/hour environment fee, which is the single largest avoidable
  # cost in this whole project.

  log_analytics_workspace_id = local.platform.log_analytics_workspace_id

  tags = local.tags
}

# --- MCP tool servers -----------------------------------------------------------

resource "azurerm_container_app" "mcp" {
  for_each = local.mcp_servers

  name                         = "ca-mcp-${each.key}-${var.environment}"
  container_app_environment_id = azurerm_container_app_environment.main.id
  resource_group_name          = local.platform.resource_group_name
  revision_mode                = "Single"
  tags                         = local.tags

  identity {
    type         = "UserAssigned"
    identity_ids = [local.platform.managed_identity_id]
  }

  registry {
    server   = azurerm_container_registry.main.login_server
    identity = local.platform.managed_identity_id
  }

  secret {
    name  = "mcp-internal-token"
    value = var.mcp_internal_token
  }

  ingress {
    # Never external. The internal token is a shared secret, not a per-user
    # credential, so a tool server on the open internet would let anyone who
    # learned it read any user's pantry.
    external_enabled = false
    target_port      = 8000
    transport        = "http"

    traffic_weight {
      latest_revision = true
      percentage      = 100
    }
  }

  template {
    min_replicas = 0
    max_replicas = 1

    container {
      name   = "mcp-${each.key}"
      image  = local.image
      cpu    = 0.25
      memory = "0.5Gi"

      command = ["python", "-m", each.value.module]

      dynamic "env" {
        for_each = merge(local.common_env, each.value.env)

        content {
          name  = env.key
          value = env.value
        }
      }

      # No probes here, unlike the API: these servers expose `@mcp.tool()`
      # and nothing else, so there is no HTTP path to ask, and a TCP check is
      # exactly what Container Apps does by default anyway. Repeating the
      # default as a block would only look like it was configured.
      #
      # FastMCP binds 127.0.0.1:8000 unless told otherwise, and reads these
      # two from the environment. Without the host override the container
      # listens on loopback only, the ingress probe never succeeds, and the
      # revision sits unhealthy with nothing in the logs to explain it.
      env {
        name  = "FASTMCP_HOST"
        value = "0.0.0.0"
      }

      env {
        name  = "FASTMCP_PORT"
        value = "8000"
      }

      env {
        name        = "MCP_INTERNAL_TOKEN"
        secret_name = "mcp-internal-token"
      }
    }
  }

  depends_on = [azurerm_role_assignment.acr_pull]
}

# --- The API -----------------------------------------------------------------

resource "azurerm_container_app" "api" {
  name                         = "ca-api-${var.environment}"
  container_app_environment_id = azurerm_container_app_environment.main.id
  resource_group_name          = local.platform.resource_group_name
  revision_mode                = "Single"
  tags                         = local.tags

  identity {
    type         = "UserAssigned"
    identity_ids = [local.platform.managed_identity_id]
  }

  registry {
    server   = azurerm_container_registry.main.login_server
    identity = local.platform.managed_identity_id
  }

  secret {
    name  = "mcp-internal-token"
    value = var.mcp_internal_token
  }

  ingress {
    external_enabled = true
    target_port      = 8000
    transport        = "auto"

    traffic_weight {
      latest_revision = true
      percentage      = 100
    }
  }

  template {
    min_replicas = var.api_min_replicas
    max_replicas = var.api_max_replicas

    container {
      name   = "api"
      image  = local.image
      cpu    = 0.5
      memory = "1Gi"

      command = ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]

      dynamic "env" {
        for_each = merge(
          local.common_env,
          local.data_plane_env,
          {
            ENTRA_TENANT_ID = var.entra_tenant_id
            ENTRA_CLIENT_ID = var.entra_client_id

            # The UI's own origin, so the browser can call this API at all.
            #
            # jsonencode, not a bare URL: `cors_origins` is `list[str]`, and
            # pydantic-settings parses a complex type out of the environment as
            # JSON. A bare string is not a one-element list, it is a parse
            # error - raised while Settings is being built, which `main.py`
            # does at process entry, so the API would crashloop before serving
            # anything rather than merely ignoring the value.
            CORS_ORIGINS = jsonencode(["https://${azurerm_static_web_app.ui.default_host_name}"])

            # Internal FQDNs: these resolve only inside the environment.
            MCP_NUTRITION_URL = "https://${azurerm_container_app.mcp["nutrition"].ingress[0].fqdn}/mcp"
            MCP_PANTRY_URL    = "https://${azurerm_container_app.mcp["pantry"].ingress[0].fqdn}/mcp"
            MCP_GROCERY_URL   = "https://${azurerm_container_app.mcp["grocery"].ingress[0].fqdn}/mcp"

            # Rate limiting, on only here: this is the one app with an
            # internet-facing ingress and the only one that sees a user token.
            #
            # The counters are per process, and `api_max_replicas` is 2, so a
            # caller unlucky enough to be load-balanced across both replicas
            # gets up to twice the allowance. That is the accepted trade - a
            # shared counter means Redis or Cosmos on the request path, for a
            # demo API whose actual protection is that every route needs an
            # Entra token. The numbers are set with the 2x in mind: the point
            # is to cap what one signed-in user can spend on LLM calls and OCR
            # pages, not to meter traffic precisely.
            RATE_LIMIT_ENABLED                  = "true"
            RATE_LIMIT_DEFAULT_REQUESTS         = "120"
            RATE_LIMIT_DEFAULT_WINDOW_SECONDS   = "60"
            RATE_LIMIT_EXPENSIVE_REQUESTS       = "10"
            RATE_LIMIT_EXPENSIVE_WINDOW_SECONDS = "300"
          },
        )

        content {
          name  = env.key
          value = env.value
        }
      }

      env {
        name        = "MCP_INTERNAL_TOKEN"
        secret_name = "mcp-internal-token"
      }

      # Without any probe Container Apps falls back to a TCP check, which only
      # proves the port is bound - and uvicorn binds it before the lifespan has
      # built the SQL engine and the Azure clients. `/health/live` and
      # `/health/ready` exist for exactly this; the Dockerfile's HEALTHCHECK is
      # a Docker directive that Container Apps ignores.
      #
      # Which endpoint goes where is the part that matters. `/health/ready`
      # returns 503 when SQL is unreachable, and this database is serverless
      # and auto-pauses - so on liveness it would restart the container every
      # time the database went to sleep, turning a slow first request into a
      # crash loop. Liveness therefore asks `/health/live`, which touches no
      # dependency, and only readiness asks `/health/ready`.
      startup_probe {
        transport = "HTTP"
        port      = 8000
        path      = "/health/live"

        # 12 x 5s: a cold start pulling a 250 MB image has time to finish
        # before liveness starts counting failures.
        interval_seconds        = 5
        timeout                 = 3
        failure_count_threshold = 12
      }

      liveness_probe {
        transport = "HTTP"
        port      = 8000
        path      = "/health/live"

        interval_seconds        = 30
        timeout                 = 3
        failure_count_threshold = 3
      }

      readiness_probe {
        transport = "HTTP"
        port      = 8000
        path      = "/health/ready"

        # 12 x 10s of grace, because the first request to a paused serverless
        # database is what resumes it, and that takes up to a minute. Failing
        # readiness only holds traffic back; it does not restart anything.
        interval_seconds        = 10
        timeout                 = 5
        failure_count_threshold = 12
        success_count_threshold = 1
      }
    }
  }

  depends_on = [azurerm_role_assignment.acr_pull]
}

# --- The ingestion worker ------------------------------------------------------

resource "azurerm_container_app" "worker" {
  name                         = "ca-worker-${var.environment}"
  container_app_environment_id = azurerm_container_app_environment.main.id
  resource_group_name          = local.platform.resource_group_name
  revision_mode                = "Single"
  tags                         = local.tags

  identity {
    type         = "UserAssigned"
    identity_ids = [local.platform.managed_identity_id]
  }

  registry {
    server   = azurerm_container_registry.main.login_server
    identity = local.platform.managed_identity_id
  }

  # No ingress block at all: nothing calls the worker, it polls the queue.
  # No probes either, for the same reason - it serves no port, so every probe
  # transport has nothing to connect to. A wedged worker shows up as a queue
  # that stops draining, which is a metric rather than a probe.

  template {
    # One replica, always, while the stack is up. Scaling this to zero wants a
    # KEDA azure-queue rule, and a queue scaler authenticates with a
    # connection string or its own workload identity - the first is a key this
    # project does not keep and the second is more machinery than a stack that
    # exists for the length of a demo can justify. At 0.25 vCPU this is about
    # $0.027 an hour; the honest fix is to destroy the layer afterwards, which
    # is what it is built for.
    min_replicas = 1
    max_replicas = 1

    container {
      name   = "worker"
      image  = local.image
      cpu    = 0.25
      memory = "0.5Gi"

      command = ["python", "-m", "rags.worker"]

      dynamic "env" {
        for_each = merge(local.common_env, local.data_plane_env)

        content {
          name  = env.key
          value = env.value
        }
      }
    }
  }

  depends_on = [azurerm_role_assignment.acr_pull]
}

# --- The UI --------------------------------------------------------------------

resource "azurerm_static_web_app" "ui" {
  name                = "swa-${local.base}"
  resource_group_name = local.platform.resource_group_name

  # Static Web Apps is not available in every region; West Europe is one of
  # the handful it is, and the platform layer already lives there.
  location = local.platform.location

  sku_tier = "Free"
  sku_size = "Free"

  tags = local.tags
}
