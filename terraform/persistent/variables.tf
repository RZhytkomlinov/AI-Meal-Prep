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
    ../ephemeral/terraform.tfvars. Deliberately a variable rather than a
    `random_string`: the ephemeral layer's state is thrown away on every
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
  default = {
    name     = "gpt-4o-mini"
    version  = "2024-07-18"
    capacity = 30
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
