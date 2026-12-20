terraform {
  required_version = ">= 1.9"

  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = "~> 4.0"
    }
  }

  # Local state, like the other two layers. The `tfstate` container the
  # platform layer creates is ready whenever a remote backend is worth it:
  #
  #   backend "azurerm" {
  #     resource_group_name  = "<rg>"
  #     storage_account_name = "<storage account>"
  #     container_name       = "tfstate"
  #     key                  = "app.tfstate"
  #   }
  #
  # and run `terraform init -migrate-state`.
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
