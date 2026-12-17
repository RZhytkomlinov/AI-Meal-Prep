terraform {
  required_version = ">= 1.9"

  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = "~> 4.0"
    }
  }

  # Local state on purpose, for now. A remote backend wants a storage account
  # to live in, and that account is created by this very layer, so a remote
  # backend here is a chicken-and-egg problem on a fresh subscription. This
  # layer creates a `tfstate` container (see main.tf); once it exists, add:
  #
  #   backend "azurerm" {
  #     resource_group_name  = "<rg>"
  #     storage_account_name = "<storage account>"
  #     container_name       = "tfstate"
  #     key                  = "persistent.tfstate"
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

  features {
    cognitive_account {
      # Cognitive Services accounts are soft-deleted on destroy and the name
      # stays reserved, so a later apply under the same name fails with
      # "already exists" until the deleted account is purged. Purging on
      # destroy keeps the name reusable. This layer is not meant to be
      # destroyed often, but when it is, this is the difference between a
      # clean re-apply and a manual `az cognitiveservices account purge`.
      purge_soft_delete_on_destroy = true
    }
  }
}
