# Preserve existing Terraform state addresses without destroying/recreating Azure resources.
moved {
  from = module.resource_group
  to   = module.network.module.resource_group
}

moved {
  from = module.vnet
  to   = module.network.module.vnet
}

moved {
  from = module.nsg
  to   = module.network.module.nsg
}

moved {
  from = module.subnet
  to   = module.network.module.subnet
}

moved {
  from = module.public_ip
  to   = module.network.module.public_ip
}

moved {
  from = module.linux_vm
  to   = module.compute.module.linux_vm
}

moved {
  from = module.windows_vm
  to   = module.compute.module.windows_vm
}

moved {
  from = module.storage_account
  to   = module.storage
}
