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

function New-TemplateFiles($Payload) {
    $root = Join-Path $env:RUNNER_TEMP 'template'
    $null = New-Item -Path $root -ItemType Directory
    Get-ChildItem -LiteralPath $Payload | Where-Object Name -ne 'RustDesk.exe' |
        Copy-Item -Destination $root -Recurse
    Copy-Item -LiteralPath "$Payload/RustDesk.exe" -Destination "$root/RDAPPNAM.exe"
    $assets = "$root/data/flutter_assets/assets"
    if (!(Test-Path -LiteralPath $assets)) { $null = New-Item -Path $assets -ItemType Directory }
    foreach ($file in "$root/custom.txt","$assets/icon.ico","$assets/icon.png","$assets/logo.png","$assets/logo_light.png","$assets/logo_dark.png") {
        if (!(Test-Path -LiteralPath $file)) { Set-Content -LiteralPath $file -Value 'placeholder' -NoNewline }
    }
    return $root
}

function Test-TemplatePackage($File) {
    $installer = New-Object -ComObject WindowsInstaller.Installer
    $database = $installer.OpenDatabase($File, 0)
    $view = $database.OpenView('SELECT `Target` FROM `Wix4CloseApplication`')
    $view.Execute()
    $row = $view.Fetch()
    if (!$row -or $view.Fetch()) { throw 'Expected one template close target' }
    $record = $installer.CreateRecord(0)
    $record.StringData(0) = $row.StringData(1)
    $view.Close()
    $ignoreComputerState = 1
    $session = $installer.OpenPackage($File, $ignoreComputerState)
    $secure = $session.Property('SecureCustomProperties').Split(';') -ccontains 'MSIRESTARTMANAGERCONTROL'
    Write-Result "MSIRESTARTMANAGERCONTROL listed in SecureCustomProperties: $secure"
    if ($session.FormatRecord($record) -cne 'RDAPPNAM.exe') { throw 'Wrong initial template name' }
    # Isolate the public template contract. Do not modify the MSI file or invoke the external patcher.
    $session.Property('ProductName') = 'DeskQA42'
    if ($session.FormatRecord($record) -cne 'DeskQA42.exe') { throw 'Target stayed fixed after changing ProductName' }
    Write-Result "PASS $env:ARCH $env:ImageOS $env:ImageVersion Windows Installer resolved the branded close target"
}

function New-TestPackage {
    $payload = Get-ApplicationPayload
    $platform = @{ x86_64 = 'x64'; aarch64 = 'ARM64' }[$env:ARCH]
    $sha = git -C app rev-parse HEAD
    if ($sha -ne $env:MSI_SOURCE) { throw 'Unexpected MSI source revision' }
    Write-Result "Building $env:VARIANT $sha $platform with official 1.4.9 payload"
    Push-Location app/res/msi
    try {
        if ($env:SCENARIO -eq 'template') {
            $template = New-TemplateFiles $payload
            python preprocess.py --arp --template --revision-version 0 -d $template --app-name RDAPPNAM
        } else {
            python preprocess.py --arp -d $payload
        }
        nuget restore msi.sln
        msbuild msi.sln -p:Configuration=Release -p:Platform=$platform /p:TargetVersion=Windows10
        $packages = @(Get-ChildItem -Path 'Package/bin/*/Release/en-us/Package.msi')
        if ($packages.Count -ne 1) { throw 'Expected one native MSI' }
        $file = $packages[0].FullName
        if ($env:SCENARIO -ne 'template') {
            $product = Read-Product $file
            if (([version]$product.ProductVersion).ToString(3) -ne '1.4.9') { throw 'Wrong MSI target version' }
        }
        $hash = (Get-FileHash -LiteralPath $file).Hash
        Write-Result "Test package SHA-256 $hash"
        Copy-Item -LiteralPath $file -Destination (Join-Path $env:RUNNER_TEMP 'test.msi')
    } finally {
        Pop-Location
    }
}
