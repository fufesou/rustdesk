. "$PSScriptRoot/install.ps1"

function Get-ApplicationPayload {
    $source = Join-Path $env:RUNNER_TEMP '1.4.9.msi'
    $destination = Join-Path $env:RUNNER_TEMP 'application'
    $options = "/a ""$source"" /qn /norestart TARGETDIR=""$destination"""
    $extract = Start-Process msiexec.exe -ArgumentList $options -WindowStyle Hidden -Wait -PassThru
    if ($extract.ExitCode -ne 0) { throw "Administrative extraction exit $($extract.ExitCode)" }
    $apps = @(Get-ChildItem -LiteralPath $destination -Recurse -File -Filter 'RustDesk.exe')
    if ($apps.Count -ne 1) { throw 'Expected one official RustDesk executable' }
    if ((Get-AuthenticodeSignature -LiteralPath $apps[0].FullName).Status -ne 'Valid') {
        throw 'Invalid extracted executable signature'
    }
    return $apps[0].DirectoryName
}

function New-TestPackage {
    $payload = Get-ApplicationPayload
    $platform = @{ x86_64 = 'x64'; aarch64 = 'ARM64' }[$env:ARCH]
    $sha = git -C app rev-parse HEAD
    if ($sha -ne $env:MSI_SOURCE) { throw 'Unexpected MSI source revision' }
    Write-Result "Building $env:VARIANT $sha $platform with official 1.4.9 payload"
    Push-Location app/res/msi
    try {
        if ($env:VARIANT -in 'window-only','end-only') {
            $disable = if ($env:VARIANT -eq 'window-only') { 'EndSessionMessage="yes"' } else { 'CloseMessage="yes"' }
            $content = Get-Content -LiteralPath 'Package/Package.wxs' -Raw
            if (!$content.Contains($disable)) { throw 'Missing expected CloseApplication option' }
            Set-Content -LiteralPath 'Package/Package.wxs' -Value $content.Replace($disable, '')
            Write-Result "Diagnostic build omitting $disable"
        }
        if ($env:VARIANT -eq 'service-table') {
            $path = 'Package/Components/RustDesk.wxs'
            $content = Get-Content -LiteralPath $path -Raw
            $marker = '<File Id="App.exe"'
            if (!$content.Contains($marker)) { throw 'Missing application component' }
            $control = '<ServiceControl Id="StopProduct" Name="$(var.Product)" Stop="install" Wait="yes" />'
            Set-Content -LiteralPath $path -Value $content.Replace($marker, $control + $marker)
            Write-Result 'Diagnostic build declaring a service stop in the ServiceControl table'
        }
        python preprocess.py --arp -d $payload
        nuget restore msi.sln
        msbuild msi.sln -p:Configuration=Release -p:Platform=$platform /p:TargetVersion=Windows10
        $packages = @(Get-ChildItem -Path 'Package/bin/*/Release/en-us/Package.msi')
        if ($packages.Count -ne 1) { throw 'Expected one native MSI' }
        $file = $packages[0].FullName
        $product = Read-Product $file
        if (([version]$product.ProductVersion).ToString(3) -ne '1.4.9') { throw 'Wrong MSI target version' }
        $hash = (Get-FileHash -LiteralPath $file).Hash
        Write-Result "Test package $($product.ProductVersion) SHA-256 $hash"
        Copy-Item -LiteralPath $file -Destination (Join-Path $env:RUNNER_TEMP 'test.msi')
    } finally {
        Pop-Location
    }
}
