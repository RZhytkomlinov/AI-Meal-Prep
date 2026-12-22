variable "subscription_id" {
  type        = string
  description = "Target subscription. `az account show --query id -o tsv`."
}

variable "project" {
  type        = string
  default     = "mealplan"
  description = <<-EOT
    Short name used to build every resource name. Keep it under 9 characters:
    a storage account name is capped at 24 and is built from
    project + environment + name_suffix.
  EOT

  validation {
    condition     = can(regex("^[a-z][a-z0-9]{2,8}$", var.project))
    error_message = "Lowercase letters and digits, 3-9 characters, starting with a letter."
  }
}

variable "environment" {
  type        = string
  default     = "dev"
  description = "Environment segment of every resource name."

  validation {
    condition     = can(regex("^[a-z0-9]{2,5}$", var.environment))
    error_message = "Lowercase letters and digits, 2-5 characters."
  }
}

variable "name_suffix" {
  type        = string
  description = <<-EOT
    Globally-unique suffix. Storage, Cosmos, Search and Cognitive Services
    names are unique across all of Azure, so they need one.

    Pick 4-6 lowercase characters ONCE and keep them, here and in
    ../search/terraform.tfvars. Deliberately a variable rather than a
    `random_string`: the search layer's state is thrown away on every
    teardown, and a generated suffix would come back different, changing
    SEARCH_ENDPOINT and every piece of config that points at it.
  EOT

  validation {
    condition     = can(regex("^[a-z0-9]{4,6}$", var.name_suffix))
    error_message = "Lowercase letters and digits, 4-6 characters."
  }
}

variable "location" {
  type        = string
  default     = "polandcentral"
  description = "Region for everything except the model deployments."
}

variable "openai_location" {
  type        = string
  default     = "swedencentral"
  description = <<-EOT
    Region for the Azure OpenAI account. Separate from `location` because
    model availability is per-region and the nearest region often does not
    carry the model you want. Check before changing:
    `az cognitiveservices account list-models` for an existing account, or the
    model-availability table in the Azure OpenAI docs.
  EOT
}

variable "developer_principal_id" {
  type        = string
  description = <<-EOT
    Object id of the identity that runs the app locally and the ingestion
    worker, i.e. you: `az ad signed-in-user show --query id -o tsv`.

    Everything here is keyless, so without the data-plane role assignments
    this grants, `az login` gets you a token that every service rejects.
    Control-plane roles such as Owner do NOT imply data access.
  EOT
}

variable "sql_admin_login" {
  type        = string
  description = "UPN or group name for the SQL server's Entra administrator."
}

variable "sql_admin_object_id" {
  type        = string
  description = "Object id matching sql_admin_login (a user or a group)."
}

variable "chat_model" {
  type = object({
    name     = string
    version  = string
    capacity = number
  })
  # NOT gpt-4o-mini: Azure stopped accepting new deployments of it on
  # 2026-03-31, and the cheaper gpt-4.1-mini/-nano are unusable here (an
  # abuse guardrail rejects the former, the latter has 0 quota). gpt-4o is
  # the cheapest model that deploys AND still accepts a `temperature`
  # argument, which every chat call in api/agent and api/rags passes.
  default = {
    name     = "gpt-4o"
    version  = "2024-11-20"
    capacity = 50
  }
  description = <<-EOT
    Chat deployment. The deployment is named after the model, so
    LLM_CHAT_MODEL=azure_openai:<name> resolves without further mapping.
    `capacity` is thousands of tokens per minute.
  EOT
}

variable "embedding_model" {
  type = object({
    name     = string
    version  = string
    capacity = number
  })
  default = {
    name     = "text-embedding-3-small"
    version  = "1"
    capacity = 30
  }
  description = <<-EOT
    Embedding deployment, which must be separate from the chat one. Its
    dimensions must match LLM_EMBEDDING_DIMENSIONS and the index's
    vector_search_dimensions: text-embedding-3-small is 1536.
  EOT
}

variable "document_intelligence_sku" {
  description = <<-EOT
    SKU for the Document Intelligence account that OCRs photos and scanned
    PDFs. F0 is free and is what this project runs on: roughly 500 pages a
    month, but with two limits the code has to know about - it returns only
    the first TWO pages of any request and refuses a file over 4 MB.
    `DOCUMENT_INTELLIGENCE_MAX_PAGES` and `_MAX_BYTES` carry those, so moving
    to S0 means raising both; leaving them at F0's values on S0 merely refuses
    work the service would have done.

    One F0 account per region per subscription. S0 is $1.50 per 1,000 pages
    for prebuilt-read, and either way an account with no calls bills nothing.
  EOT
  type        = string
  default     = "F0"

  validation {
    condition     = contains(["F0", "S0"], var.document_intelligence_sku)
    error_message = "document_intelligence_sku must be F0 (free) or S0."
  }
}

variable "content_safety_sku" {
  description = <<-EOT
    SKU for the Content Safety account: moderation on user input, and Prompt
    Shields on retrieved recipe text. F0 is free and is what this project runs
    on - 5,000 text records a month and 1,000 a minute, a record being 1,000
    characters. `CONTENT_SAFETY_MAX_DOCUMENTS` and `_MIN_DOCUMENT_CHARS` exist
    to keep one retrieval from spending a record per chunk against that
    allowance.

    One F0 account per region per subscription. S0 is $0.75 per 1,000 records
    for moderation and $0.75 per 1,000 for Prompt Shields.
  EOT
  type        = string
  default     = "F0"

  validation {
    condition     = contains(["F0", "S0"], var.content_safety_sku)
    error_message = "content_safety_sku must be F0 (free) or S0."
  }
}

variable "developer_ip_address" {
  type        = string
  default     = ""
  description = <<-EOT
    Your public IP, for a SQL firewall rule. Without it the database is
    unreachable from your machine and `alembic upgrade head` cannot run.
    Blank creates no rule. Find it with `curl -s https://api.ipify.org`.
  EOT
}

variable "sql_min_capacity" {
  type        = number
  default     = 0.5
  description = "Minimum vCores while the serverless database is awake."
}

variable "sql_auto_pause_minutes" {
  type        = number
  default     = 60
  description = <<-EOT
    Idle minutes before the serverless database pauses and stops billing
    compute. 60 is the lowest the General Purpose serverless tier accepts;
    -1 disables auto-pause.
  EOT
}

variable "tags" {
  type        = map(string)
  default     = {}
  description = "Extra tags, merged over the defaults."
}


# --- Adopting resources that already exist ---------------------------------
#
# These default to "", meaning "build the name from project/environment/
# name_suffix as usual". Setting one lets Terraform adopt a resource that was
# created by hand, via the matching import block in imports.tf. Three
# resources here are adopted rather than rebuilt:
#
#   * the resource group, because its name is already in use everywhere;
#   * the Azure OpenAI account, because Cognitive Services soft-deletes on
#     destroy and because re-creating it re-rolls the abuse guardrail that
#     already refused gpt-4.1-mini on this subscription;
#   * the SQL server and database, because the Azure SQL free offer cannot be
#     expressed in azurerm 4.x at all - there is no `use_free_limit`
#     argument - so a rebuilt database would start billing.

variable "resource_group_name" {
  type        = string
  default     = ""
  description = "Existing resource group to adopt. Blank builds rg-<base>."
}

variable "openai_account_name" {
  type        = string
  default     = ""
  description = "Existing Azure OpenAI account to adopt. Blank builds oai-<base>."
}

variable "sql_server_name" {
  type        = string
  default     = ""
  description = "Existing SQL server to adopt. Blank builds sql-<base>."
}

variable "sql_database_name" {
  type        = string
  default     = "mealplanner"
  description = "SQL database name. Must match the adopted database when importing."
}

variable "sql_azuread_only" {
  type        = bool
  default     = true
  description = <<-EOT
    Entra-only authentication on the SQL server. True is the right end state,
    but set it false when first importing a server that still has a SQL
    login, so the import plan is clean and the switch is a deliberate step.
  EOT
}

variable "managed_identity_name" {
  type        = string
  default     = ""
  description = <<-EOT
    User-assigned managed identity for the API's SQL connection, surfaced as
    AZURE_SQL_MI_ID. Blank creates none. It is useless until it is attached
    to compute AND given a contained user in the database:
      CREATE USER [<name>] FROM EXTERNAL PROVIDER;
      ALTER ROLE db_datareader ADD MEMBER [<name>];
  EOT
}

# --- Cosmos cost model -----------------------------------------------------

variable "cosmos_free_tier" {
  type        = bool
  default     = true
  description = <<-EOT
    Cosmos free tier: the first 1000 RU/s and 25 GB are free, forever. One
    account per subscription, and it can only be set at creation - an
    existing account cannot be switched. Incompatible with serverless, which
    is why cosmos_serverless must be false to use it.
  EOT
}

variable "cosmos_serverless" {
  type        = bool
  default     = false
  description = <<-EOT
    Serverless billing (per request, nothing idle). Cheap, but it cannot be
    combined with the free tier, and the free tier is cheaper still at this
    volume: 1000 RU/s covers the whole project for nothing.
  EOT
}

variable "cosmos_throughput" {
  type        = number
  default     = 1000
  description = <<-EOT
    Shared RU/s at the database level, used only when cosmos_serverless is
    false. Keep at or below 1000 to stay inside the free-tier allowance.
  EOT
}

variable "cosmos_database_name" {
  type        = string
  default     = "mealplanner"
  description = "Cosmos SQL database name; becomes COSMOS_DATABASE."
}

variable "sql_backup_redundancy" {
  type        = string
  default     = "Local"
  description = <<-EOT
    Backup storage redundancy. "Local" is free-offer friendly; Terraform's
    own default, "Geo", bills for geo-redundant backup storage. Valid:
    Local, Zone, Geo, GeoZone.
  EOT

  validation {
    condition     = contains(["Local", "Zone", "Geo", "GeoZone"], var.sql_backup_redundancy)
    error_message = "Must be one of Local, Zone, Geo, GeoZone."
  }
}

variable "github_repository" {
  description = <<-EOT
    The repository allowed to authenticate as the deploy identity, as
    "owner/name". It is the entire security boundary of the federated
    credential - any workflow on this repository's main branch can assume the
    identity, and no other repository can - so it is deliberately a required
    value with no default to typo past.
  EOT
  type        = string

  validation {
    condition     = can(regex("^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", var.github_repository))
    error_message = "Must be owner/name, e.g. octocat/hello-world - no URL, no trailing .git."
  }
}

variable "deploy_can_assign_roles" {
  description = <<-EOT
    Whether the deploy identity may assign roles within the resource group.
    True lets the app layer create the apps' AcrPull assignment itself; false
    is the tighter grant and requires `manage_acr_pull = false` there, plus
    that one assignment made by hand.
  EOT
  type        = bool
  default     = true
}

variable "github_subject_prefix" {
  description = <<-EOT
    The exact subject prefix GitHub puts in its OIDC tokens for this
    repository. Leave blank for the legacy `repo:<owner>/<name>` form; set it
    where the repository has immutable subject claims enabled, which is the
    default for new repositories and makes the subject carry numeric ids:
    `repo:<owner>@<owner_id>/<name>@<repo_id>`.

    Do not assemble it by hand - read it from the repository itself:

      gh api repos/<owner>/<name>/actions/oidc/customization/sub \
        --jq .sub_claim_prefix

    Getting this wrong fails at run time, not at apply time, with
    AADSTS700213 naming the subject that was actually presented - which is
    the quickest way to the right value if you are already stuck.
  EOT
  type        = string
  default     = ""

  # A prefix holds exactly one colon, the one after "repo". Checking only
  # `startswith("repo:")` would admit the mistake the message warns about:
  # the whole subject out of an AADSTS700213 error passes that test, and the
  # credential then ends up with `:ref:refs/heads/main` on it twice - which
  # fails with the same error as before, so it reads as "the fix did not
  # work" rather than "it was applied twice".
  validation {
    condition = var.github_subject_prefix == "" || (
      startswith(var.github_subject_prefix, "repo:")
      && length(split(":", var.github_subject_prefix)) == 2
    )
    error_message = "Must be exactly the prefix, e.g. \"repo:owner@123/name@456\" - no :ref:..., :environment:... or :pull_request segment on the end."
  }
}
