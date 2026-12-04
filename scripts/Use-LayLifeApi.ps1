# Dot-source in the terminal that starts the local API.
if ($MyInvocation.InvocationName -ne '.') {
    throw 'Run . .\scripts\Use-LayLifeApi.ps1 in the current PowerShell session.'
}

& {
    $ErrorActionPreference = 'Stop'
    $path = Join-Path $env:LOCALAPPDATA 'LayLife\nutrition\laylife_nutrition_api.credential.xml'
    $credential = Import-Clixml -LiteralPath $path
    if ($credential -isnot [PSCredential] -or $credential.UserName -ne 'laylife_nutrition_api') {
        throw 'Expected LayLife API reader credential.'
    }
    $password = [Uri]::EscapeDataString($credential.GetNetworkCredential().Password)
    $env:API_DATABASE_URL = 'postgresql://' + $credential.UserName + ':' + $password +
        '@127.0.0.1:55439/laylife_nutrition'
}
