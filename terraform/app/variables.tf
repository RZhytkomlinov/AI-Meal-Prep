variable "subscription_id" {
  description = "Azure subscription id."
  type        = string
}

variable "project" {
  description = "Short project slug; must match the platform layer's."
  type        = string
  default     = "aib2b"
}

variable "environment" {
  description = "Environment slug; must match the platform layer's."
  type        = string
  default     = "dev"
}

variable "name_suffix" {
  description = <<-EOT
    Globally-unique suffix. The same value must appear in every layer's
    tfvars: it is a variable rather than a `random_string` because this
    layer's state is discarded on teardown, and a regenerated suffix would
    change the registry name and orphan the pushed images.
  EOT
  type        = string
}

variable "image_tag" {
  description = <<-EOT
    Tag to deploy. The GitHub Actions deploy job passes the commit SHA, so a
    revision is traceable to a commit; `latest` is the local default.
  EOT
  type        = string
  default     = "latest"
}

variable "image_repository" {
  description = "Repository inside the registry. One image serves all five apps."
  type        = string
  default     = "mealplanner"
}

variable "entra_tenant_id" {
  description = "Entra tenant for token validation. Blank leaves the API unable to authenticate anyone."
  type        = string
  default     = ""
}

variable "entra_client_id" {
  description = "App registration's client id, the API's expected audience."
  type        = string
  default     = ""
}

variable "search_endpoint" {
  description = <<-EOT
    Overrides the endpoint read from the search layer's state. Needed only
    when that layer has been destroyed - the API then starts without
    retrieval rather than failing to come up.
  EOT
  type        = string
  default     = ""
}

variable "mcp_internal_token" {
  description = <<-EOT
    Shared secret the API presents to its own MCP servers. An input rather
    than a generated value for two reasons: the deploy workflow already has a
    secret store to take it from, and adding the `random` provider would mean
    a second provider to download - which on this network is its own kind of
    outage (see CLAUDE.md on IPv6).

    Generate one with `openssl rand -hex 24` and keep it in
    `terraform.tfvars`, which is gitignored. Changing it rolls every app's
    revision, which is how it is rotated.
  EOT
  type        = string
  sensitive   = true

  validation {
    condition     = length(var.mcp_internal_token) >= 32
    error_message = "Use at least 32 characters; this is compared with hmac.compare_digest, not hashed."
  }
}

variable "api_min_replicas" {
  description = <<-EOT
    0 means the API scales to zero and costs nothing while idle, at the price
    of a cold start on the first request. That trade is the reason this
    project ships a recorded demo rather than a live URL.
  EOT
  type        = number
  default     = 0
}

variable "api_max_replicas" {
  description = "Upper bound. One is enough for a demo and caps the bill."
  type        = number
  default     = 2
}

variable "log_level" {
  description = "Python log level for every app."
  type        = string
  default     = "INFO"
}

variable "tags" {
  description = "Extra tags, merged over the defaults."
  type        = map(string)
  default     = {}
}
