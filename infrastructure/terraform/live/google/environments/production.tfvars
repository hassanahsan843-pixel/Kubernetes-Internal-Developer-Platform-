# The loss of a zone interrupts nothing. The numbers of machines are for each zone.
environment = "production"
zones       = ["europe-west3-a", "europe-west3-b", "europe-west3-c"]
pools = {
  system   = { machine = "e2-standard-4", min = 1, max = 2 }
  services = { machine = "e2-standard-4", min = 1, max = 4 }
}
database    = { tier = "db-custom-2-7680", standby = true }
backup_days = 35
protected   = true
