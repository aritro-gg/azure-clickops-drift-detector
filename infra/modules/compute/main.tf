module "linux_vm" {
  source = "../linux-vm"

  name                = "${var.prefix}-linux"
  location            = var.location
  resource_group_name = var.resource_group_name
  subnet_id           = var.subnet_id
  public_ip_id        = var.linux_public_ip_id
  size                = var.linux_vm_size
  admin_username      = var.linux_admin_username
  admin_password      = var.linux_admin_password
  os_disk_size_gb     = 30
  tags                = var.tags
}

module "windows_vm" {
  source = "../windows-vm"

  name                = "${var.prefix}-win"
  location            = var.location
  resource_group_name = var.resource_group_name
  subnet_id           = var.subnet_id
  size                = var.windows_vm_size
  admin_username      = var.windows_admin_username
  admin_password      = var.windows_admin_password
  os_disk_size_gb     = 128
  tags                = var.tags
}
