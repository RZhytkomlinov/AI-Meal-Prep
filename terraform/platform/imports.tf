/**
 * Resources adopted rather than created.
 *
 * Three of these are adopted because re-creating them would cost money or
 * break:
 *
 *   * azurerm_resource_group.main   - the name rg-aib2bsaas is already
 *     referenced by everything, including resources outside this layer.
 *   * azurerm_mssql_server/database - the database carries the Azure SQL
 *     free offer (useFreeLimit, freeLimitExhaustionBehavior=AutoPause).
 *     azurerm 4.x has no argument for it: `azurerm_mssql_database` exposes
 *     nothing matching free|limit. A rebuilt database therefore starts
 *     billing, so this one is adopted and its free offer left untouched.
 *   * azurerm_cognitive_account.openai and its deployments - Cognitive
 *     Services soft-deletes on destroy and reserves the name for ~48h, and
 *     re-creating the account re-rolls the abuse guardrail (error
 *     715-123420) that already refused gpt-4.1-mini on this subscription.
 *     gpt-4o took three attempts to place; do not give that up.
 *
 * Everything else in this layer is created normally.
 *
 * Remove a block once `terraform state list` shows the resource, or leave
 * it: import blocks are idempotent and a second apply is a no-op.
 */

locals {
  sub_id   = "/subscriptions/${var.subscription_id}"
  rg_id    = "${local.sub_id}/resourceGroups/${local.rg_name}"
  oai_id   = "${local.rg_id}/providers/Microsoft.CognitiveServices/accounts/${local.openai_name}"
  mssql_id = "${local.rg_id}/providers/Microsoft.Sql/servers/${local.sql_server_name}"
}

import {
  to = azurerm_resource_group.main
  id = local.rg_id
}

import {
  to = azurerm_mssql_server.main
  id = local.mssql_id
}

import {
  to = azurerm_mssql_database.main
  id = "${local.mssql_id}/databases/${var.sql_database_name}"
}

import {
  to = azurerm_cognitive_account.openai
  id = local.oai_id
}

import {
  to = azurerm_cognitive_deployment.chat
  id = "${local.oai_id}/deployments/${var.chat_model.name}"
}

import {
  to = azurerm_cognitive_deployment.embedding
  id = "${local.oai_id}/deployments/${var.embedding_model.name}"
}

# Granted by hand before this layer existed; adopting it keeps the apply from
# failing with RoleAssignmentExists.
import {
  to = azurerm_role_assignment.openai
  id = "${local.oai_id}/providers/Microsoft.Authorization/roleAssignments/87b15c54-cade-45b1-923b-7dd675e11062"
}

import {
  to = azurerm_user_assigned_identity.sql[0]
  id = "${local.rg_id}/providers/Microsoft.ManagedIdentity/userAssignedIdentities/${var.managed_identity_name}"
}
