output "resource_group_name" {
  value = module.resource_group.name
}

output "location" {
  value = module.resource_group.location
}

output "vnet_id" {
  value = module.vnet.id
}

output "subnet_id" {
  value = module.subnet.id
}

output "nsg_id" {
  value = module.nsg.id
}

output "public_ip_id" {
  value = module.public_ip.id
}

output "public_ip_address" {
  value = module.public_ip.ip_address
}
