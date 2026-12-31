# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

<#
.SYNOPSIS
Run DAX coverage cases against the Analysis Services instance hosted by
Power BI Desktop.

.DESCRIPTION
Power BI evaluates DAX itself.  This script is a manual test harness: it finds
the local msmdsrv.exe started by Power BI Desktop, connects to that local SSAS
instance with the ADOMD assembly shipped with Power BI, and sends EVALUATE
queries.  It does not send DAX to MDTPDB; MDTPDB receives the PostgreSQL SQL
that Power BI generates.

The coverage manifest is JSON.  Model placeholders are replaced before each
query; see testing/powerbi/README.md and dax_coverage.json.

.PARAMETER Manifest
Path to the DAX coverage manifest.  Defaults to dax_coverage.json next to this
script.

.PARAMETER Port
Local SSAS port.  If omitted, the script discovers it from a single running
msmdsrv.exe process.

.PARAMETER DataSource
Explicit ADOMD Data Source (for example localhost:60964).  Useful when the
Power BI instance is not discoverable through Get-NetTCPConnection.

.PARAMETER AdomdPath
Path to Microsoft.PowerBI.AdomdClient.dll.  By default it is taken from the
directory containing msmdsrv.exe.

.PARAMETER TimeoutSeconds
Per-query command timeout.

.PARAMETER ListInstances
List discovered msmdsrv processes/ports and exit.

.PARAMETER ListModel
List model tables from the local SSAS instance and exit.

.PARAMETER ShowResults
Print columns and rows for cases that return data.

.PARAMETER ReportPath
Optional path for a JSON report with every case result.

.EXAMPLE
.\Invoke-PowerBIDaxCoverage.ps1 -ListInstances

.EXAMPLE
.\Invoke-PowerBIDaxCoverage.ps1 -Port 60964

.EXAMPLE
.\Invoke-PowerBIDaxCoverage.ps1 -Port 60964 -ShowResults -ReportPath .\dax-report.json
#>

[CmdletBinding()]
param(
    [string]$Manifest = "",
    [int]$Port = 0,
    [string]$DataSource = "",
    [string]$AdomdPath = "",
    [int]$TimeoutSeconds = 120,
    [switch]$ListInstances,
    [switch]$ListModel,
    [switch]$ShowResults,
    [string]$ReportPath = ""
)

$ErrorActionPreference = "Stop"
if (-not $Manifest) {
    $Manifest = Join-Path $PSScriptRoot "dax_coverage.json"
}

function Get-AssemblyPath {
    param([string]$ExplicitPath)

    if ($ExplicitPath) {
        if (-not (Test-Path -LiteralPath $ExplicitPath)) {
            throw "ADOMD assembly not found: $ExplicitPath"
        }
        return (Resolve-Path -LiteralPath $ExplicitPath).Path
    }

    $server = Get-Process -Name "msmdsrv" -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if (-not $server -or -not $server.Path) {
        throw "No running Power BI Desktop Analysis Services instance found. Open a PBIX in Power BI Desktop first."
    }
    $candidate = Join-Path (Split-Path -Parent $server.Path) "Microsoft.PowerBI.AdomdClient.dll"
    if (-not (Test-Path -LiteralPath $candidate)) {
        throw "Microsoft.PowerBI.AdomdClient.dll was not found next to msmdsrv.exe. Pass -AdomdPath."
    }
    return $candidate
}

function Get-SsasInstances {
    $instances = @()
    foreach ($server in (Get-Process -Name "msmdsrv" -ErrorAction SilentlyContinue)) {
        $connections = @()
        try {
            $connections = Get-NetTCPConnection -OwningProcess $server.Id -State Listen -ErrorAction SilentlyContinue
        }
        catch {
            # Get-NetTCPConnection may be unavailable or restricted; the port
            # can still be passed explicitly with -Port/-DataSource.
        }
        $ports = @($connections | Select-Object -ExpandProperty LocalPort -Unique)
        foreach ($listenPort in $ports) {
            $instances += [pscustomobject]@{
                ProcessId  = $server.Id
                Port       = [int]$listenPort
                Executable = $server.Path
            }
        }
    }
    return @($instances | Sort-Object Port -Unique)
}

function Resolve-DataSource {
    param(
        [int]$RequestedPort,
        [string]$RequestedDataSource,
        [string]$AssemblyPath
    )

    $instances = Get-SsasInstances
    if ($RequestedDataSource) {
        return [pscustomobject]@{
            DataSource = $RequestedDataSource
            Port       = $RequestedPort
            Instances  = $instances
        }
    }

    if ($RequestedPort -gt 0) {
        return [pscustomobject]@{
            DataSource = "localhost:$RequestedPort"
            Port       = $RequestedPort
            Instances  = $instances
        }
    }

    if ($instances.Count -eq 0) {
        throw "No local SSAS listener found. Open a PBIX in Power BI Desktop or pass -Port/-DataSource."
    }
    if ($instances.Count -gt 1) {
        $list = ($instances | ForEach-Object { "port $($_.Port) (pid $($_.ProcessId))" }) -join ", "
        throw "Multiple local SSAS instances found: $list. Pass -Port or -DataSource to choose one."
    }
    return [pscustomobject]@{
        DataSource = "localhost:$($instances[0].Port)"
        Port       = $instances[0].Port
        Instances  = $instances
    }
}

function Invoke-AdomdQuery {
    param(
        [object]$Connection,
        [string]$Dax,
        [int]$Timeout,
        [int]$MaxRows = 20
    )

    $command = $Connection.CreateCommand()
    $command.CommandText = $Dax
    $command.CommandTimeout = $Timeout
    $reader = $command.ExecuteReader()
    $resultSets = @()
    $truncated = $false
    try {
        do {
            $columns = @()
            for ($i = 0; $i -lt $reader.FieldCount; $i++) {
                $columns += $reader.GetName($i)
            }
            $rows = @()
            while ($reader.Read()) {
                if ($rows.Count -ge $MaxRows) {
                    $truncated = $true
                    break
                }
                $row = @()
                for ($i = 0; $i -lt $reader.FieldCount; $i++) {
                    $value = $reader.GetValue($i)
                    if ($value -is [DBNull] -or $null -eq $value) {
                        $row += $null
                    }
                    else {
                        $row += [string]$value
                    }
                }
                $rows += ,$row
            }
            $resultSets += [pscustomobject]@{
                Columns = $columns
                Rows    = $rows
            }
        } while ($reader.NextResult())
    }
    finally {
        $reader.Close()
    }
    return [pscustomobject]@{
        ResultSets = $resultSets
        Truncated  = $truncated
    }
}

function ConvertTo-DaxTableRef {
    param([string]$Name)
    return "'" + ($Name -replace "'", "''") + "'"
}

function Expand-DaxPlaceholders {
    param(
        [string]$Dax,
        [object]$Model
    )

    if (-not $Model) {
        return $Dax
    }

    $fact = ConvertTo-DaxTableRef $Model.fact_table
    $replacements = @{
        "{fact}" = $fact
    }
    foreach ($entry in @(
        @("date", "date_column"),
        @("amount", "amount_column"),
        @("category", "category_column"),
        @("stock", "stock_column")
    )) {
        $column = $Model.PSObject.Properties[$entry[1]]
        if ($column -and $column.Value) {
            $replacements["{$($entry[0])}"] = "$fact[$($column.Value)]"
        }
    }

    foreach ($key in $replacements.Keys) {
        $Dax = $Dax.Replace($key, $replacements[$key])
    }
    return $Dax
}

function New-CoverageResult {
    param(
        [object]$Case,
        [string]$Dax,
        [string]$Status,
        [int]$DurationMs,
        [string]$ErrorMessage = "",
        [object]$QueryResult = $null
    )

    $rowCount = 0
    $columns = @()
    $rows = @()
    $truncated = $false
    if ($QueryResult) {
        $truncated = [bool]$QueryResult.Truncated
        foreach ($resultSet in $QueryResult.ResultSets) {
            $rowCount += @($resultSet.Rows).Count
            if ($columns.Count -eq 0) {
                $columns = @($resultSet.Columns)
                $rows = @($resultSet.Rows)
            }
        }
    }

    return [pscustomobject]@{
        name       = [string]$Case.name
        function   = [string]$Case.function
        category   = [string]$Case.category
        status     = $Status
        duration_ms = $DurationMs
        row_count  = $rowCount
        truncated  = $truncated
        columns    = @($columns)
        rows       = @($rows)
        error      = $ErrorMessage
        dax        = $Dax
    }
}

function Get-ErrorMessage {
    param([object]$Exception)

    $parts = @()
    $current = $Exception
    while ($current) {
        if ($current.Message -and ($parts -notcontains $current.Message)) {
            $parts += $current.Message
        }
        $current = $current.InnerException
    }
    return ($parts -join " / ")
}

# --- Main ---------------------------------------------------------------

$instances = @()
if ($ListInstances) {
    $instances = Get-SsasInstances
    if ($instances.Count -eq 0) {
        Write-Output "No local msmdsrv.exe listeners found."
    }
    else {
        $instances | Format-Table ProcessId, Port, Executable -AutoSize | Out-String | Write-Output
    }
    return
}

$assembly = Get-AssemblyPath -ExplicitPath $AdomdPath
[System.Reflection.Assembly]::LoadFrom($assembly) | Out-Null

$resolved = Resolve-DataSource -RequestedPort $Port -RequestedDataSource $DataSource -AssemblyPath $assembly
$connectionString = $resolved.DataSource
if ($connectionString -notmatch "(?i)(^|;)\s*Data Source\s*=") {
    $connectionString = "Data Source=$connectionString"
}
$connection = New-Object Microsoft.AnalysisServices.AdomdClient.AdomdConnection($connectionString)
$connection.Open()

try {
    if ($ListModel) {
        $modelInfo = Invoke-AdomdQuery -Connection $connection -Dax 'SELECT [Name] FROM $SYSTEM.TMSCHEMA_TABLES' -Timeout $TimeoutSeconds -MaxRows 200
        $tables = @()
        foreach ($resultSet in $modelInfo.ResultSets) {
            foreach ($row in $resultSet.Rows) {
                if (@($row).Count -gt 0) {
                    $tables += [string]$row[0]
                }
            }
        }
        Write-Output "Tables in the current Power BI Desktop model:"
        $tables | Sort-Object | ForEach-Object { Write-Output $_ }
        return
    }

    if (-not (Test-Path -LiteralPath $Manifest)) {
        throw "Manifest not found: $Manifest"
    }
    $manifestData = Get-Content -LiteralPath $Manifest -Raw -Encoding UTF8 | ConvertFrom-Json
    $cases = @($manifestData.cases)
    if ($cases.Count -eq 0) {
        throw "Manifest has no cases: $Manifest"
    }

    $results = @()
    foreach ($case in $cases) {
        $dax = Expand-DaxPlaceholders -Dax ([string]$case.dax) -Model $manifestData.model
        $expect = "success"
        if ($case.PSObject.Properties["expect"] -and $case.expect) {
            $expect = [string]$case.expect
        }
        if ($case.PSObject.Properties["dax"] -eq $null -or -not $case.dax) {
            $results += New-CoverageResult -Case $case -Dax $dax -Status "SKIP" -DurationMs 0 -ErrorMessage "case has no dax query"
            continue
        }

        $sw = [System.Diagnostics.Stopwatch]::StartNew()
        try {
            $queryResult = Invoke-AdomdQuery -Connection $connection -Dax $dax -Timeout $TimeoutSeconds
            $sw.Stop()
            $status = "PASS"
            if ($expect -eq "error") {
                $status = "UNEXPECTED-PASS"
            }
            $results += New-CoverageResult -Case $case -Dax $dax -Status $status -DurationMs ([int]$sw.ElapsedMilliseconds) -QueryResult $queryResult
        }
        catch {
            $sw.Stop()
            $message = Get-ErrorMessage -Exception $_.Exception
            $clientFold = $message -match "Expression\.Error|couldn.t fold"
            $serverFailure = $message -match "DataSource\.Error|PostgreSQL:"
            if ($expect -eq "error") {
                $status = if ($clientFold) { "CLIENT-FOLD" } else { "KNOWN" }
            }
            elseif ($clientFold) {
                $status = "CLIENT-FOLD"
            }
            elseif ($serverFailure) {
                $status = "SERVER-FAIL"
            }
            else {
                $status = "FAIL"
            }
            $results += New-CoverageResult -Case $case -Dax $dax -Status $status -DurationMs ([int]$sw.ElapsedMilliseconds) -ErrorMessage $message
        }
    }

    Write-Output "Power BI DAX coverage"
    Write-Output "ADOMD source: $($resolved.DataSource)"
    Write-Output "Manifest: $Manifest"
    Write-Output ""
    foreach ($result in $results) {
        $line = "{0,-5} {1,-9} {2}" -f $result.status, $result.function, $result.name
        if ($result.error) {
            $line += " :: " + $result.error
        }
        Write-Output $line
        if ($ShowResults -and $result.rows.Count -gt 0) {
            Write-Output ("      columns: " + ($result.columns -join ", "))
            foreach ($row in $result.rows) {
                Write-Output ("      " + ($row -join " | "))
            }
            if ($result.truncated) {
                Write-Output "      (truncated)"
            }
        }
    }

    Write-Output ""
    Write-Output "Summary:"
    $results | Group-Object status | Sort-Object Name | ForEach-Object {
        Write-Output ("  {0}: {1}" -f $_.Name, $_.Count)
    }
    Write-Output "Functions:"
    $results | Group-Object function | Sort-Object Name | ForEach-Object {
        $passed = @($_.Group | Where-Object { $_.status -in @("PASS", "KNOWN") }).Count
        Write-Output ("  {0}: {1}/{2}" -f $_.Name, $passed, $_.Count)
    }

    if ($ReportPath) {
        $summary = [ordered]@{
            generated_at = (Get-Date).ToString("o")
            data_source = $resolved.DataSource
            manifest = $Manifest
            results = $results
        }
        $summary | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $ReportPath -Encoding UTF8
        Write-Output ""
        Write-Output "JSON report: $ReportPath"
    }
}
finally {
    $connection.Close()
}
