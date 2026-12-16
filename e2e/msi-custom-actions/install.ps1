. "$PSScriptRoot/packages.ps1"

function Get-ProductInfo($Package) {
    $installer = New-Object -ComObject WindowsInstaller.Installer
    $db = $installer.OpenDatabase($Package, 0)
    $code = Get-MsiValue $db 'SELECT `Value` FROM `Property` WHERE `Property` = ''ProductCode'''
    $app = Get-MsiValue $db 'SELECT `Value` FROM `Property` WHERE `Property` = ''ProductName'''
    $version = Get-MsiValue $db 'SELECT `Value` FROM `Property` WHERE `Property` = ''ProductVersion'''
    if ($app -isnot [string] -or $app -notmatch '^[A-Za-z0-9][A-Za-z0-9 -]*$') { throw 'Unexpected product name' }
    return @{
        File = $Package
        Name = $app
        Code = $code
        Version = $version
        Exe = Join-Path $env:ProgramFiles "$app\$app.exe"
    }
}

function Set-LoopbackServer($App) {
    # Keep the service and the signed-in runner off public rendezvous servers.
    $localService = Join-Path $env:windir 'ServiceProfiles\LocalService\AppData\Roaming'
    foreach ($profileDir in $env:APPDATA, $localService) {
        $config = Join-Path $profileDir "$App\config"
        $null = New-Item -ItemType Directory -Path $config -Force
        $path = Join-Path $config ($App + '2.toml')
        Set-Content -LiteralPath $path -Value "[options]$([Environment]::NewLine)custom-rendezvous-server = '127.0.0.1'"
    }
}

function Invoke-Installer($Product, $Operation) {
    $switch = @{ install = '/i'; repair = '/fa'; uninstall = '/x' }[$Operation]
    $log = Join-Path $env:RUNNER_TEMP "$Operation-$($Product.Code).log"
    $options = "$switch ""$($Product.File)"" /qn /norestart LAUNCH_TRAY_APP=0 /L*v ""$log"""
    if ($env:SCENARIO -eq 'outgoing') { $options += ' CC_CONNECTION_TYPE=outgoing' }
    $process = Start-Process msiexec.exe -ArgumentList $options -WindowStyle Hidden -Wait -PassThru
    Write-Observation "$Operation $($Product.Version) exit $($process.ExitCode)"
    if ($process.ExitCode -ne 0) { throw "msiexec $Operation failed ($($process.ExitCode))" }
}

function Assert-ServiceState($Product, $Expected) {
    $deadline = [DateTime]::UtcNow.AddSeconds(30)
    do {
        $service = Get-CimInstance Win32_Service | Where-Object Name -eq $Product.Name
        if (!$Expected -and !$service) {
            Write-Observation 'PASS service absent'
            return
        }
        if ($Expected -and $service.State -eq 'Running') {
            if ($service.PathName -ne """$($Product.Exe)"" --service" -or $service.StartMode -ne 'Auto') {
                throw 'Unexpected service image path, arguments or start mode'
            }
            Write-Observation 'PASS automatic service running from the installed EXE with --service'
            return
        }
        Start-Sleep -Seconds 1
    } while ([DateTime]::UtcNow -lt $deadline)
    throw "Expected service running=$Expected, observed state '$($service.State)'"
}

function Assert-ProductState($Product, $Installed) {
    $entries = @(Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*' |
        Where-Object DisplayName -eq $Product.Name)
    if ($entries.Count -ne [int]$Installed) { throw "Unexpected registration count $($entries.Count)" }
    if ($Installed -and $entries[0].PSChildName -ne $Product.Code) { throw 'Wrong installed product code' }
    if ((Test-Path -LiteralPath $Product.Exe -PathType Leaf) -ne $Installed) { throw 'Unexpected installed EXE state' }
    $requiresService = $Installed -and $env:SCENARIO -ne 'outgoing'
    Assert-ServiceState $Product $requiresService
    Write-Observation "PASS product registration and file state installed=$Installed"
}

function Get-SignerRelation($Outer, $Certificate, $Vendor) {
    if ($Vendor) { return 'vendor' }
    if (!$Certificate) { return 'no certificate' }
    if ($Certificate.Thumbprint -eq $Outer.Thumbprint) { return 'same certificate' }
    if ($Certificate.Subject -eq $Outer.Subject) { return 'same publisher, different certificate' }
    return 'review publisher'
}

function Test-InstalledSigners($Product, $Library) {
    $outer = (Get-AuthenticodeSignature -LiteralPath $Product.File).SignerCertificate
    $root = Split-Path -Parent $Product.Exe
    $files = @(Get-ChildItem -LiteralPath $root -File -Recurse | Where-Object { $_.Extension -in '.exe','.dll' })
    if (!(Test-Path -LiteralPath "$root/librustdesk.dll")) { throw 'Missing RustDesk runtime' }
    $files += Get-Item -LiteralPath $Library
    foreach ($file in $files) {
        $sig = Get-AuthenticodeSignature -LiteralPath $file.FullName
        $cert = $sig.SignerCertificate
        $vendor = $file.FullName -match '\\(RustDeskPrinterDriver|usbmmidd_v2)\\'
        $kind = Get-SignerRelation $outer $cert $vendor
        $publisher = if ($cert) { $cert.GetNameInfo('SimpleName', $false) }
        Write-Observation "$($file.Name) $($sig.Status) $kind $publisher $($cert.Thumbprint)"
        $vendorDll = $vendor -and $file.Extension -eq '.dll'
        $expected = if ($env:SCENARIO -eq 'reference' -and $file.FullName -eq $Library) { 'NotSigned' } else { 'Valid' }
        if (!$vendorDll -and $sig.Status -ne $expected) {
            throw "Invalid signature on $($file.Name)"
        }
    }
}

function Get-ControlState {
    $os = Get-CimInstance Win32_OperatingSystem
    $policy = 'HKLM:\SYSTEM\CurrentControlSet\Control\CI\Policy'
    $state = if (Test-Path $policy) { (Get-Item $policy).GetValue('VerifiedAndReputablePolicyState') }
    Write-Observation "$($os.Caption) build $($os.BuildNumber) SAC policy state '$state'"
    return $os.ProductType -eq 1 -and [int]$os.BuildNumber -ge 22000 -and $state -eq 1
}

function Read-ControlEvents($Since, $Product, $Library) {
    $filter = @{
        LogName = 'Microsoft-Windows-CodeIntegrity/Operational'
        StartTime = $Since
        Id = 3077,3033,3089
    }
    try {
        $events = @(Get-WinEvent -FilterHashtable $filter)
    } catch {
        if ($_.FullyQualifiedErrorId -notlike 'NoMatchingEventsFound*') { throw }
        $events = @()
    }
    $dllHash = (Get-FileHash -LiteralPath $Library).Hash
    $folder = [regex]::Escape((Split-Path -Parent $Product.Exe))
    $blocks = 0
    foreach ($event in $events | Where-Object { $_.Id -in 3077,3033 }) {
        $xml = $event.ToXml()
        $temporary = $xml -match 'msiexec\.exe' -and $xml -match '\\Installer\\MSI[^\\<>]+\.tmp'
        if (!$temporary -and $xml -notmatch $folder -and $xml -notmatch $dllHash) { continue }
        $match = $xml -match $dllHash
        $signatures = @($events | Where-Object { $_.Id -eq 3089 -and $event.ActivityId -and $_.ActivityId -eq $event.ActivityId })
        Write-Observation "CI event $($event.Id), service DLL hash match=$match, linked 3089 count=$($signatures.Count)"
        if ($event.Id -eq 3077) { $blocks++ }
    }
    Write-Observation "Related Code Integrity 3077 events $blocks"
    if ($blocks) { throw 'Installation encountered a Code Integrity block' }
}

function Test-InstallScenario($Package, $Library) {
    $product = Get-ProductInfo $Package
    $enforced = Get-ControlState
    if (!$enforced) { Write-Observation 'NOT COVERED Windows 11 Smart App Control enforcement' }
    Assert-ProductState $product $false
    Set-LoopbackServer $product.Name
    $previous = Get-UpgradeVersion
    if ($previous) {
        $old = Get-ProductInfo (Join-Path $env:RUNNER_TEMP "official-$previous.msi")
        if ($old.Name -ne $product.Name -or $old.Code -eq $product.Code) { throw 'Invalid upgrade pair' }
        if ($env:SCENARIO -eq 'same-version' -and ([version]$product.Version).ToString(3) -ne $previous) {
            throw 'Expected the same major, minor and build version'
        }
        Invoke-Installer $old install
        Assert-ProductState $old $true
    }
    $start = Get-Date
    try {
        Invoke-Installer $product install
        Assert-ProductState $product $true
        Test-InstalledSigners $product $Library
        if ($env:SCENARIO -eq 'lifecycle') {
            Invoke-Installer $product repair
            Assert-ProductState $product $true
            Invoke-Installer $product uninstall
            Assert-ProductState $product $false
            Set-LoopbackServer $product.Name
            Invoke-Installer $product install
            Assert-ProductState $product $true
        }
        Invoke-Installer $product uninstall
        Assert-ProductState $product $false
    } finally {
        Read-ControlEvents $start $product $Library
    }
    if ($enforced) { Write-Observation "PASS Windows 11 SAC enforcement on $env:ARCH" }
    Write-Observation "PASS $env:SCENARIO"
}
