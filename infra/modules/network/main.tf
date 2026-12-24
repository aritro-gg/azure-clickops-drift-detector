locals {
  nsg_rules = [
    {
      name                       = "allow-admin-ssh"
      priority                   = 100
      direction                  = "Inbound"
      access                     = "Allow"
      protocol                   = "Tcp"
      destination_port_range     = "22"
      source_address_prefix      = var.admin_source_cidr
      destination_address_prefix = "*"
    },
    {
      name                       = "deny-vnet-https-inbound"
      priority                   = 200
      direction                  = "Inbound"
      access                     = "Deny"
      protocol                   = "Tcp"
      destination_port_range     = "443"
      source_address_prefix      = "VirtualNetwork"
      destination_address_prefix = var.subnet_address_prefix
    },
    {
      name                       = "allow-test-https-outbound"
      priority                   = 200
      direction                  = "Outbound"
      access                     = "Allow"
      protocol                   = "Tcp"
      source_port_range          = "*"
      destination_port_range     = "443"
      source_address_prefix      = "*"
      destination_address_prefix = "Internet"
    }
  ]
}

module "resource_group" {
  source = "../resource-group"

  name     = "${var.prefix}-rg"
  location = var.location
  tags     = var.tags
}

module "vnet" {
  source = "../vnet"

  name                = "${var.prefix}-vnet"
  location            = module.resource_group.location
  resource_group_name = module.resource_group.name
  address_space       = var.vnet_address_space
  tags                = var.tags
}

module "nsg" {
  source = "../nsg"

  name                = "${var.prefix}-nsg-app"
  location            = module.resource_group.location
  resource_group_name = module.resource_group.name
  rules               = local.nsg_rules
  tags                = var.tags
}

module "subnet" {
  source = "../subnet"

  name                 = "${var.prefix}-subnet-app"
  resource_group_name  = module.resource_group.name
  virtual_network_name = module.vnet.name
  address_prefixes     = [var.subnet_address_prefix]
  associate_nsg        = true
  nsg_id               = module.nsg.id
}

module "public_ip" {
  source = "../public-ip"

  name                = "${var.prefix}-pip-linux"
  location            = module.resource_group.location
  resource_group_name = module.resource_group.name
  tags                = var.tags
}
