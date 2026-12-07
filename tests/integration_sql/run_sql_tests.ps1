# Build a fresh MDTPDB image, start it and run the SQL regression suite.
#
# Usage:
#   powershell -ExecutionPolicy Bypass -File tests\integration_sql\run_sql_tests.ps1
#   $env:IMAGE="mdtpdb:local"; $env:SKIP_BUILD="1"; ...
#   $env:KEEP="1"  # keep the container for debugging
param(
    [string]$Image = $(if ($env:IMAGE) { $env:IMAGE } else { "mdtpdb:sql-regression" }),
    [int]$PgPort = $(if ($env:PG_PORT) { [int]$env:PG_PORT } else { 55460 }),
    [int]$FlightPort = $(if ($env:FLIGHT_PORT) { [int]$env:FLIGHT_PORT } else { 58840 }),
    [int]$MetricsPort = $(if ($env:METRICS_PORT) { [int]$env:METRICS_PORT } else { 9092 }),
    [string]$AdminInitial = $(if ($env:MDTPDB_TEST_ADMIN_INITIAL_PASSWORD) { $env:MDTPDB_TEST_ADMIN_INITIAL_PASSWORD } else { "secret" }),
    [string]$AdminPassword = $(if ($env:MDTPDB_TEST_ADMIN_PASSWORD) { $env:MDTPDB_TEST_ADMIN_PASSWORD } else { "secret123" }),
    [string]$SkipBuild = $(if ($env:SKIP_BUILD) { $env:SKIP_BUILD } else { "0" }),
    [string]$Keep = $(if ($env:KEEP) { $env:KEEP } else { "0" })
)

$ErrorActionPreference = "Stop"
$root = (Resolve-Path "$PSScriptRoot\..\..").Path
$container = "mdtpdb-sql-regression"

try {
    if (!(Get-Command docker -ErrorAction SilentlyContinue)) {
        throw "docker is required"
    }
    if ($SkipBuild -ne "1") {
        Write-Host "==> Building $Image"
        docker build -t $Image $root
        if ($LASTEXITCODE -ne 0) { throw "docker build failed" }
    }

    docker rm -f $container 2>$null | Out-Null
    Write-Host "==> Starting $Image on PostgreSQL port $PgPort"
    docker run -d --name $container `
        --shm-size=1g `
        -p "${PgPort}:5432" `
        -p "${FlightPort}:8815" `
        -p "${MetricsPort}:9090" `
        -e MDTPDB_USER=admin `
        -e MDTPDB_PASSWORD="$AdminInitial" `
        -e MDTPDB_SUPERUSER=1 `
        $Image | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "docker run failed" }

    Write-Host "==> Waiting for the server"
    $ready = $false
    for ($i = 0; $i -lt 60; $i++) {
        docker exec $container python -c "import socket; socket.create_connection(('127.0.0.1', 5432), 1)" 2>$null | Out-Null
        if ($LASTEXITCODE -eq 0) { $ready = $true; break }
        Start-Sleep -Seconds 1
    }
    if (-not $ready) {
        docker logs $container
        throw "server did not start"
    }

    $env:MDTPDB_TEST_RUN = "1"
    $env:MDTPDB_TEST_HOST = "127.0.0.1"
    $env:MDTPDB_TEST_PORT = "$PgPort"
    $env:MDTPDB_TEST_ADMIN_INITIAL_PASSWORD = $AdminInitial
    $env:MDTPDB_TEST_ADMIN_PASSWORD = $AdminPassword
    Write-Host "==> Running SQL regression suite"
    python -m pytest "$root\tests\integration_sql" -m integration -q
    if ($LASTEXITCODE -ne 0) { throw "SQL regression tests failed" }
}
finally {
    if ($Keep -eq "1") {
        Write-Host "KEEP=1: container $container left running"
    }
    else {
        docker rm -f $container 2>$null | Out-Null
    }
}
