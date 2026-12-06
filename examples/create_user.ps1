param(
    [Parameter(Mandatory = $true)]
    [string]$User,
    [string]$Uri = "grpc://127.0.0.1:8815",
    [string]$AdminUser = "admin",
    [string]$Database = "main",
    [string]$TlsCa = "",
    [switch]$Superuser,
    [switch]$Update,
    [switch]$GeneratePassword
)

$ErrorActionPreference = "Stop"
$root = (Resolve-Path "$PSScriptRoot\..").Path
$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    $python = "python"
}

$arguments = @(
    (Join-Path $PSScriptRoot "create_user.py"),
    "--uri", $Uri,
    "--admin-user", $AdminUser,
    "--database", $Database,
    "--user", $User
)
if ($TlsCa) { $arguments += @("--tls-ca", $TlsCa) }
if ($Superuser) { $arguments += "--superuser" }
if ($Update) { $arguments += "--update" }
if ($GeneratePassword) { $arguments += "--generate-password" }

& $python @arguments
exit $LASTEXITCODE
