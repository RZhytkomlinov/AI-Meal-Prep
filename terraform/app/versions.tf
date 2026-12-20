terraform {
  required_version = ">= 1.9"

  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = "~> 4.0"
    }
  }

  # Remote state, in the platform layer's `tfstate` container - and for this
  # layer it is a requirement rather than hygiene: the deploy workflow runs
  # `terraform apply` from GitHub Actions, which cannot read a state file on
  # somebody's laptop.
  #
  # `resource_group_name` and `storage_account_name` come from
  # `-backend-config=../backend.hcl`; see backend.hcl.example.
  backend "azurerm" {
    container_name   = "tfstate"
    key              = "app.tfstate"
    use_azuread_auth = true
  }
}

provider "azurerm" {
  # Terraform otherwise tries to register ~30 resource providers on every
  # plan, almost none of which this project uses (Logic Apps, HDInsight,
  # PowerBI, Kusto...). On a subscription where that is unnecessary it is
  # slow, and on a flaky connection it fails the plan outright. Every
  # provider this layer needs is already registered; check with
  #   az provider show -n Microsoft.<name> --query registrationState
  resource_provider_registrations = "none"

  subscription_id = var.subscription_id

  # No feature overrides: this layer holds no soft-deleting resource types.
  features {}
}
