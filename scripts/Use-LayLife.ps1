# Dot-source once the SSH tunnel is listening on 127.0.0.1:55439.
# Reads the two DPAPI PSCredential XML files and sets process env vars.
# Does not prompt, connect, or print credentials.
#
#   . .\scripts\Use-LayLife.ps1

if ($MyInvocation.InvocationName -ne '.') {
    throw 'Dot-source this script so the URLs stay in the current session: . .\scripts\Use-LayLife.ps1'
}

function __LayLife_SetDatabaseUrls {
    $ErrorActionPreference = 'Stop'

    if ([string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
        throw 'LOCALAPPDATA is not set.'
    }

    $credentialDir = Join-Path -Path $env:LOCALAPPDATA -ChildPath 'LayLife\nutrition'
    $targets = @(
        @{
            Name     = 'DATABASE_URL'
            FileName = 'laylife_nutrition.credential.xml'
            Database = 'laylife_nutrition'
        }
        @{
            Name     = 'TEST_DATABASE_URL'
            FileName = 'laylife_nutrition_test.credential.xml'
            Database = 'laylife_nutrition_test'
        }
    )

    $updates = @{}
    foreach ($target in $targets) {
        $path = Join-Path -Path $credentialDir -ChildPath $target.FileName
        if (-not (Test-Path -LiteralPath $path)) {
            throw "Missing credential file: $path"
        }

        $credential = Import-Clixml -LiteralPath $path
        if ($credential -isnot [System.Management.Automation.PSCredential]) {
            throw "Credential file is not a PSCredential: $path"
        }
        if ([string]::IsNullOrEmpty($credential.UserName)) {
            throw "Credential file has no username: $path"
        }

        $user = [Uri]::EscapeDataString($credential.UserName)
        $password = [Uri]::EscapeDataString($credential.GetNetworkCredential().Password)
        $updates[$target.Name] = 'postgresql://' + $user + ':' + $password + '@127.0.0.1:55439/' + $target.Database

        $password = $null
        $user = $null
        $credential = $null
    }

    foreach ($name in @($updates.Keys)) {
        Set-Item -Path "Env:$name" -Value $updates[$name]
    }
}

try {
    __LayLife_SetDatabaseUrls
    Write-Host 'Set DATABASE_URL and TEST_DATABASE_URL.'
}
finally {
    Remove-Item -LiteralPath 'Function:\__LayLife_SetDatabaseUrls' -ErrorAction SilentlyContinue
}
