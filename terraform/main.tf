locals {
  subscription_scope = "/subscriptions/${var.monitored_subscription_id}"
}

resource "azurerm_resource_group" "app" {
  name     = var.resource_group_name
  location = var.location
  tags     = var.tags
}

resource "azurerm_log_analytics_workspace" "app" {
  name                = "${var.app_name}-logs"
  resource_group_name = azurerm_resource_group.app.name
  location            = azurerm_resource_group.app.location
  sku                 = "PerGB2018"
  retention_in_days   = 30
  tags                = var.tags
}

resource "azurerm_cosmosdb_account" "app" {
  name                = var.cosmos_account_name
  resource_group_name = azurerm_resource_group.app.name
  location            = azurerm_resource_group.app.location
  offer_type          = "Standard"
  kind                = "GlobalDocumentDB"
  free_tier_enabled   = true
  tags                = var.tags

  consistency_policy {
    consistency_level = "Session"
  }

  geo_location {
    location          = azurerm_resource_group.app.location
    failover_priority = 0
    zone_redundant    = false
  }
}

resource "azurerm_cosmosdb_sql_database" "app" {
  name                = "driftwatch"
  resource_group_name = azurerm_resource_group.app.name
  account_name        = azurerm_cosmosdb_account.app.name
  throughput          = 400
}

resource "azurerm_cosmosdb_sql_container" "app" {
  name                = "records"
  resource_group_name = azurerm_resource_group.app.name
  account_name        = azurerm_cosmosdb_account.app.name
  database_name       = azurerm_cosmosdb_sql_database.app.name
  partition_key_paths = ["/partition_key"]
}

resource "azurerm_container_app_environment" "app" {
  name                       = "${var.app_name}-env"
  resource_group_name        = azurerm_resource_group.app.name
  location                   = azurerm_resource_group.app.location
  log_analytics_workspace_id = azurerm_log_analytics_workspace.app.id
  tags                       = var.tags

  workload_profile {
    name                  = "Consumption"
    workload_profile_type = "Consumption"
  }
}

resource "azurerm_container_app" "app" {
  name                         = var.app_name
  resource_group_name          = azurerm_resource_group.app.name
  container_app_environment_id = azurerm_container_app_environment.app.id
  revision_mode                = "Single"
  workload_profile_name        = "Consumption"
  tags                         = var.tags

  identity {
    type = "SystemAssigned"
  }

  secret {
    name  = "entra-api-client-secret"
    value = var.entra_api_client_secret
  }

  secret {
    name  = "baseline-api-key"
    value = var.baseline_api_key
  }

  secret {
    name  = "event-grid-webhook-key"
    value = var.event_grid_webhook_key
  }

  ingress {
    external_enabled = true
    target_port      = 8000
    transport        = "auto"

    traffic_weight {
      percentage      = 100
      latest_revision = true
    }
  }

  template {
    min_replicas = 0
    max_replicas = 1

    container {
      name   = "driftwatch"
      image  = var.container_image
      cpu    = 0.25
      memory = "0.5Gi"

      env {
        name  = "ENTRA_TENANT_ID"
        value = var.entra_tenant_id
      }

      env {
        name  = "ENTRA_SPA_CLIENT_ID"
        value = var.entra_spa_client_id
      }

      env {
        name  = "ENTRA_API_CLIENT_ID"
        value = var.entra_api_client_id
      }

      env {
        name  = "ENTRA_API_SCOPE"
        value = "api://${var.entra_api_client_id}/access_as_user"
      }

      env {
        name        = "ENTRA_API_CLIENT_SECRET"
        secret_name = "entra-api-client-secret"
      }

      env {
        name        = "BASELINE_API_KEY"
        secret_name = "baseline-api-key"
      }

      env {
        name        = "EVENT_GRID_WEBHOOK_KEY"
        secret_name = "event-grid-webhook-key"
      }

      env {
        name  = "AZURE_SUBSCRIPTION_IDS"
        value = var.monitored_subscription_id
      }

      env {
        name  = "COSMOS_ENDPOINT"
        value = azurerm_cosmosdb_account.app.endpoint
      }

      env {
        name  = "COSMOS_DATABASE"
        value = azurerm_cosmosdb_sql_database.app.name
      }

      env {
        name  = "COSMOS_CONTAINER"
        value = azurerm_cosmosdb_sql_container.app.name
      }

      env {
        name  = "IAC_PRINCIPAL_IDS"
        value = var.iac_principal_ids
      }

      env {
        name  = "TFSTATE_STORAGE_ACCOUNT"
        value = var.tfstate_storage_account
      }

      env {
        name  = "TFSTATE_CONTAINER"
        value = var.tfstate_container
      }

      env {
        name  = "TFSTATE_BLOB_NAME"
        value = var.tfstate_blob_name
      }
    }

    http_scale_rule {
      name                = "http-requests"
      concurrent_requests = "10"
    }
  }

  depends_on = [
    azurerm_cosmosdb_sql_container.app,
  ]
}

# Built-in Cosmos DB Data Contributor role for the Container App managed identity
resource "azurerm_cosmosdb_sql_role_assignment" "app_data" {
  resource_group_name = azurerm_resource_group.app.name
  account_name        = azurerm_cosmosdb_account.app.name
  role_definition_id  = "${azurerm_cosmosdb_account.app.id}/sqlRoleDefinitions/00000000-0000-0000-0000-000000000002"
  principal_id        = azurerm_container_app.app.identity[0].principal_id
  scope               = azurerm_cosmosdb_account.app.id
}

# Subscription Reader role so the app can inspect live resource state on Event Grid events
resource "azurerm_role_assignment" "app_reader" {
  scope                = local.subscription_scope
  role_definition_name = "Reader"
  principal_id         = azurerm_container_app.app.identity[0].principal_id
}

# Subscription Event Grid system topic inside the SAME common resource group
resource "azurerm_eventgrid_system_topic" "app" {
  name                   = var.event_grid_system_topic_name
  resource_group_name    = azurerm_resource_group.app.name
  location               = "global"
  source_resource_id     = local.subscription_scope
  topic_type             = "Microsoft.Resources.Subscriptions"
  tags                   = var.tags
}

resource "azurerm_eventgrid_system_topic_event_subscription" "app" {
  name                = var.event_grid_subscription_name
  system_topic        = azurerm_eventgrid_system_topic.app.name
  resource_group_name = azurerm_resource_group.app.name

  event_delivery_schema = "EventGridSchema"
  included_event_types = [
    "Microsoft.Resources.ResourceWriteSuccess",
    "Microsoft.Resources.ResourceDeleteSuccess",
    "Microsoft.Resources.ResourceActionSuccess",
  ]

  webhook_endpoint {
    url = "https://${azurerm_container_app.app.ingress[0].fqdn}/events/event-grid?code=${var.event_grid_webhook_key}"
  }

  retry_policy {
    max_delivery_attempts = 30
    event_time_to_live    = 1440
  }

  depends_on = [
    azurerm_container_app.app,
    azurerm_cosmosdb_sql_role_assignment.app_data,
  ]
}
