variable "subscription_id" {
  type        = string
  description = "Same subscription as the platform layer."
}

variable "name_suffix" {
  type        = string
  description = <<-EOT
    Must match the platform layer's name_suffix exactly. The search service
    name is derived from it, and a stable name means a stable
    https://<name>.search.windows.net - so SEARCH_ENDPOINT in api/.env
    survives a destroy and re-apply untouched.
  EOT

  validation {
    condition     = can(regex("^[a-z0-9]{4,6}$", var.name_suffix))
    error_message = "Lowercase letters and digits, 4-6 characters."
  }
}

variable "search_sku" {
  type        = string
  default     = "free"
  description = <<-EOT
    free:  no hourly charge, 3 indexes, 50 MB, one per subscription, and no
           semantic ranker. Vector search works. Enough for the 23-recipe
           evaluation corpus, and the reason this layer may cost nothing at
           all - but 50 MB is a real ceiling.
    basic: hourly charge, and the lowest tier that can enable the semantic
           ranker. Use it when you want SEARCH_USE_SEMANTIC_RANKER=true, and
           destroy this layer when you are done for the day.
  EOT

  validation {
    condition     = contains(["free", "basic", "standard"], var.search_sku)
    error_message = "One of free, basic, standard."
  }
}

variable "semantic_search_sku" {
  type        = string
  default     = null
  description = <<-EOT
    null, "free" or "standard". Must be null when search_sku is "free", which
    the provider enforces. The retriever leaves semantic reranking off by
    default and falls back automatically if the service refuses it, so this is
    opt-in on both sides: set it here AND set SEARCH_USE_SEMANTIC_RANKER=true.
  EOT
}

variable "local_authentication_enabled" {
  type        = bool
  default     = false
  description = <<-EOT
    false disables admin-key auth, leaving RBAC only, which is what the app
    expects: SEARCH_KEY stays blank and DefaultAzureCredential is used.

    Flip to true if a free-tier service rejects the setting, then put the
    admin key in SEARCH_KEY. Keeping keys off is worth some effort - a key
    in .env is a key that can leak, and the index is what enforces allergen
    filtering.
  EOT
}

variable "tags" {
  type        = map(string)
  default     = {}
  description = "Extra tags, merged over the defaults."
}

variable "state_resource_group_name" {
  type        = string
  description = <<-EOT
    Resource group holding the state storage account - the same values the
    backend itself gets from backend.hcl. They are repeated as variables
    because a `terraform_remote_state` data source can interpolate and a
    backend block cannot; this layer reads the platform layer's state to
    learn its naming and managed identity.
  EOT
}

variable "state_storage_account_name" {
  type        = string
  description = "Storage account holding the tfstate container."
}
