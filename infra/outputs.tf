output "resource_group_name" {
  value = module.network.resource_group_name
}

output "vnet_id" {
  value = module.network.vnet_id
}

output "subnet_id" {
  value = module.network.subnet_id
}

output "nsg_id" {
  value = module.network.nsg_id
}

output "linux_vm_name" {
  value = module.compute.linux_vm_name
}

output "linux_vm_private_ip" {
  value = module.compute.linux_vm_private_ip
}

output "linux_vm_public_ip" {
  value = module.network.public_ip_address
}

output "windows_vm_name" {
  value = module.compute.windows_vm_name
}

output "windows_vm_private_ip" {
  value = module.compute.windows_vm_private_ip
}

output "storage_account_name" {
  value = module.storage.name
}

output "storage_account_primary_blob_endpoint" {
  value = module.storage.primary_blob_endpoint
}
