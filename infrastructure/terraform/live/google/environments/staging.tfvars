# The machines of production, but only in one zone.
environment = "staging"
zones       = ["europe-west3-a"]
pools = {
  system   = { machine = "e2-standard-4", min = 1, max = 2 }
  services = { machine = "e2-standard-4", min = 1, max = 3, spot = true }
}
database    = { tier = "db-custom-1-3840", standby = false }
backup_days = 14
protected   = false
