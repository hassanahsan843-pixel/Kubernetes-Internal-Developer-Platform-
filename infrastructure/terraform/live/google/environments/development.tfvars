# As cheap as it can be. Machines may vanish at any time, and everything can be deleted.
environment = "development"
zones       = ["europe-west3-a"]
pools = {
  system   = { machine = "e2-standard-2", min = 1, max = 2, spot = true }
  services = { machine = "e2-standard-2", min = 0, max = 2, spot = true }
}
database    = { tier = "db-f1-micro", standby = false }
backup_days = 7
protected   = false
