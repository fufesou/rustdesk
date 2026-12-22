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

function Assert-NoWindowActions($File) {
    $installer = New-Object -ComObject WindowsInstaller.Installer
    $database = $installer.OpenDatabase($File, 0)
    foreach ($query in 'SELECT `Name` FROM `_Tables`', 'SELECT `Action` FROM `CustomAction`', 'SELECT `Action` FROM `InstallExecuteSequence`') {
        $view = $database.OpenView($query)
        $view.Execute()
        while ($row = $view.Fetch()) {
            if ($row.StringData(1) -match '^Wix4(CloseApplication|CheckRebootRequired)') {
                throw "Unexpected MSI table or action $($row.StringData(1))"
            }
        }
        $view.Close()
    }
    Write-Result 'Verified that the MSI contains no WiX close table, close action or reboot check'
}

function Test-TemplatePackage($File) {
    $installer = New-Object -ComObject WindowsInstaller.Installer
    $ignoreComputerState = 1
    $session = $installer.OpenPackage($File, $ignoreComputerState)
    $secure = $session.Property('SecureCustomProperties').Split(';') -ccontains 'MSIRESTARTMANAGERCONTROL'
    Write-Result "MSIRESTARTMANAGERCONTROL listed in SecureCustomProperties: $secure"
    if (!$secure -or $session.Property('ProductName') -cne 'RDAPPNAM') { throw 'Template name or secure policy mismatch' }
    Write-Result "PASS $env:ARCH $env:ImageOS $env:ImageVersion branded MSI needs no extra close table"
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
        if ($env:VARIANT -notin 'marker-previous','transfer-before','lock-before') { Assert-NoWindowActions $file }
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
