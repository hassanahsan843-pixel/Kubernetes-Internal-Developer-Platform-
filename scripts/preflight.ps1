# Read-only checks to run before starting the platform. Exits 1 if any check fails.
param([int]$MinDockerFreeMiB = 3000, [switch]$ClusterRunning)
$ErrorActionPreference = 'Stop'
$script:failed = 0
function Write-Check([bool]$Ok, [string]$Name, [string]$Detail) {
    if ($Ok) { Write-Host "PASS  $Name  $Detail" }
    else { Write-Host "FAIL  $Name  $Detail"; $script:failed++ }
}

# Run each tool instead of only locating it: Windows Application Control can block
# an installed program. Helm and Cosign have container versions in Taskfile.yml.
$containerFallback = 'helm', 'cosign', 'terraform'
foreach ($tool in 'docker', 'kubectl', 'kind', 'helm', 'terraform', 'trivy', 'cosign', 'git', 'gh', 'uv', 'node', 'k6') {
    # winget registers cosign under its release file name.
    $names = @($tool)
    if ($tool -eq 'cosign') { $names += 'cosign-windows-amd64' }
    $cmd = Get-Command $names -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    $versionArgs = @('--version')
    if ($tool -eq 'kubectl') { $versionArgs = 'version', '--client' }
    if ($containerFallback -contains $tool) { $versionArgs = @('version') }
    $runs = $false
    $detail = 'not found on PATH'
    if ($cmd) {
        try { $null = & $cmd.Source @versionArgs; $runs = ($LASTEXITCODE -eq 0); $detail = 'runs' }
        catch { $detail = 'blocked by Windows' }
    }
    if (-not $runs -and $containerFallback -contains $tool) { $runs = $true; $detail += "; use 'task $tool -- <args>'" }
    Write-Check $runs "tool:$tool" $detail
}

$server = docker version --format '{{.Server.Version}}'
$dockerUp = ($LASTEXITCODE -eq 0)
Write-Check $dockerUp 'docker engine' "$server"

if ($dockerUp) {
    # Read from inside the Docker VM, using the node image the cluster needs anyway.
    $image = (Select-String -Path "$PSScriptRoot/../infrastructure/terraform/live/cluster/main.tf" -Pattern 'kindest/node[^\s"]+').Matches[0].Value
    $lines = docker run --rm --network none --entrypoint cat $image /proc/meminfo /proc/sys/fs/inotify/max_user_instances
    $free = 0
    if ("$lines" -match 'MemAvailable:\s+(\d+)') { $free = [int]([int64]$Matches[1] / 1024) }
    Write-Check ($free -ge $MinDockerFreeMiB) 'docker memory' "$free MiB available, $MinDockerFreeMiB MiB required"

    $watch = [int]($lines | Select-Object -Last 1)
    Write-Check ($watch -ge 512) 'inotify instances' "$watch"
}

if (-not $ClusterRunning) {
    $ports = 28080, 28443, 28000, 28173, 26443, 25432, 26379, 28180
    $used = @(Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | Where-Object { $ports -contains $_.LocalPort } | Select-Object -ExpandProperty LocalPort -Unique)
    Write-Check ($used.Count -eq 0) 'ports free' "in use: $($used -join ', ')"

    $blocked = @()
    foreach ($row in (netsh interface ipv4 show excludedportrange protocol=tcp)) {
        if ($row -match '^\s*(\d+)\s+(\d+)') {
            $lo = [int]$Matches[1]; $hi = [int]$Matches[2]
            $blocked += $ports | Where-Object { $_ -ge $lo -and $_ -le $hi }
        }
    }
    Write-Check ($blocked.Count -eq 0) 'ports not reserved by Windows' "reserved: $($blocked -join ', ')"
}

$drive = (Get-Item $PSScriptRoot).PSDrive
$gb = [math]::Round($drive.Free / 1GB)
Write-Check ($gb -ge 30) 'disk' "$gb GB free, 30 GB required"

if ($script:failed) { Write-Host "$script:failed check(s) failed"; exit 1 }
Write-Host 'All checks passed'
