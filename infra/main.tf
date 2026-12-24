module "network" {
  source = "./modules/network"

  prefix                = var.prefix
  location              = var.location
  vnet_address_space    = var.vnet_address_space
  subnet_address_prefix = var.subnet_address_prefix
  admin_source_cidr     = var.admin_source_cidr
  tags                  = local.tags
}

module "compute" {
  source = "./modules/compute"

  prefix                 = var.prefix
  location               = module.network.location
  resource_group_name    = module.network.resource_group_name
  subnet_id              = module.network.subnet_id
  linux_public_ip_id     = module.network.public_ip_id
  linux_vm_size          = var.vm_size
  linux_admin_username   = var.admin_username
  linux_admin_password   = var.linux_admin_password
  windows_vm_size        = var.windows_vm_size
  windows_admin_username = var.windows_admin_username
  windows_admin_password = var.windows_admin_password
  tags                   = local.vm_tags
}

module "storage" {
  source = "./modules/storage-account"

  name                = local.storage_account_name
  location            = module.network.location
  resource_group_name = module.network.resource_group_name
  replication_type    = var.storage_replication_type
  containers          = var.storage_containers
  tags                = local.tags
}
