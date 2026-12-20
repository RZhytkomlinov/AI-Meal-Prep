terraform {
  required_version = ">= 1.9"

  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = "~> 4.0"
    }
  }

  # Remote state, in the `tfstate` container this layer creates (main.tf).
  #
  # The chicken-and-egg this replaces was real but one-time: the account that
  # holds the state is created by this very layer, so a fresh subscription
  # starts local and migrates once the account exists. It does now.
  #
  # `resource_group_name` and `storage_account_name` are deliberately absent.
  # Both carry `name_suffix`, which is a per-deployment variable everywhere
  # else in this repo, and a backend block cannot interpolate - so they come
  # from `-backend-config=../backend.hcl` instead. See backend.hcl.example.
  #
  # Keyless, like everything else here: `use_azuread_auth` authenticates the
  # backend with the signed-in principal against `Storage Blob Data
  # Contributor`, which this layer already assigns to `developer_principal_id`.
  # Without it the backend fetches an account key over ARM and writes state
  # with it.
  #
  # One caveat worth knowing before you ever run it: `terraform destroy` on
  # this layer would delete the account its own state lives in, and lose the
  # state mid-destroy. This layer is not meant to be destroyed - three of its
  # resources are adopted and one of them is a free-tier offer that cannot be
  # recreated - but if you must, pull the state local first.
  backend "azurerm" {
    container_name   = "tfstate"
    key              = "platform.tfstate"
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
