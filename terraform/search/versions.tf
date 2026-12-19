terraform {
  required_version = ">= 1.9"

  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = "~> 4.0"
    }
  }

  # Local state, and here it is the right choice rather than a compromise:
  # this layer is destroyed and re-applied routinely, so its state is
  # short-lived by design. Nothing else reads it.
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
