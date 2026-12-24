output "resource_group_name" {
  description = "Common resource group containing all Drift Detector Azure resources."
  value       = azurerm_resource_group.app.name
}

output "app_url" {
  description = "Public HTTPS URL of the Drift Detector dashboard."
  value       = "https://${azurerm_container_app.app.ingress[0].fqdn}"
}

output "app_identity_principal_id" {
  description = "System-assigned managed identity principal ID of the Container App."
  value       = azurerm_container_app.app.identity[0].principal_id
}

output "cosmos_endpoint" {
  description = "Cosmos DB NoSQL account endpoint."
  value       = azurerm_cosmosdb_account.app.endpoint
}

output "event_grid_system_topic_id" {
  description = "Resource ID of the subscription Event Grid system topic inside rg-driftwatch."
  value       = azurerm_eventgrid_system_topic.app.id
}
