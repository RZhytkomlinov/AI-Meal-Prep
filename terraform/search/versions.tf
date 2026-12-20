terraform {
  required_version = ">= 1.9"

  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = "~> 4.0"
    }
  }

  # Remote state, in the platform layer's `tfstate` container. This layer is
  # destroyed and re-applied routinely, so its state is short-lived by design
  # and local state was defensible for a while - but a blob is just as
  # disposable, the app layer reads this state, and two layers on a remote
  # backend plus one local is a configuration nobody can keep straight.
  #
  # `resource_group_name` and `storage_account_name` come from
  # `-backend-config=../backend.hcl`; see backend.hcl.example.
  backend "azurerm" {
    container_name   = "tfstate"
    key              = "search.tfstate"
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
  features {}
}
