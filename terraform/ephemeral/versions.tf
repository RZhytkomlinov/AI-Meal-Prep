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
  subscription_id = var.subscription_id
  features {}
}
