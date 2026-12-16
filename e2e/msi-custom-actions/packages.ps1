$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
$evidence = Join-Path $env:RUNNER_TEMP 'msi-evidence'
$null = New-Item -ItemType Directory -Path $evidence -Force

function Write-Observation([string]$Message) {
    Write-Host $Message
    Add-Content -LiteralPath $env:GITHUB_STEP_SUMMARY -Value "- $Message"
    Add-Content -LiteralPath "$evidence/results.md" -Value "- $Message"
}

function Get-VerifiedDownload($Endpoint, $Digest, $Destination) {
    if ($Digest -notmatch '^sha256:[a-f0-9]{64}$') { throw 'No SHA-256 pin for download' }
    $accept = if ($Endpoint.EndsWith('/zip')) { 'application/json' } else { 'application/octet-stream' }
    # PowerShell 7.4 and newer preserve native stdout bytes when redirecting to a file.
    gh api $Endpoint -H "Accept: $accept" > $Destination
    $hash = (Get-FileHash -LiteralPath $Destination -Algorithm SHA256).Hash
    if ("sha256:$hash" -ne $Digest) { throw "Unexpected digest for $Endpoint" }
    Write-Observation "Verified $Endpoint SHA-256 $hash"
}

function Get-UpgradeVersion {
    if ($env:SCENARIO -in 'reference','upgrade') { return '1.5.4' }
    if ($env:SCENARIO -eq 'same-version') { return '1.5.5' }
}

function Get-OfficialPackage($Version) {
    $releases = @{
        '1.5.5' = @{
            x86_64 = @(850526540, 'ce62a2b8a9071c295eb7a8661854005caeca502a27d99fee377ebc5e775efa8b')
            aarch64 = @(850526538, '4c1484e1903835b13b853a111e0ac7d7a60965d2f5a658c5115d8270f18017c8')
        }
        '1.5.4' = @{
            x86_64 = @(835463147, 'ed73b724f3e35adadf5c8ec424a03fee88729b37b7553379719a50f2b99c65fd')
            aarch64 = @(835463163, '284a34cd94820fe75474612745d25032bcc1ce056edc0ef4d8e626a17052d77c')
        }
    }
    $asset, $hash = $releases[$Version][$env:ARCH]
    $path = Join-Path $env:RUNNER_TEMP "official-$Version.msi"
    Get-VerifiedDownload "repos/rustdesk/rustdesk/releases/assets/$asset" "sha256:$hash" $path
    Assert-FileSignature $path Valid
}

function Assert-FileSignature($Path, $Expected) {
    $signature = Get-AuthenticodeSignature -LiteralPath $Path -ErrorAction Stop
    $name = Split-Path -Leaf $Path
    if ($signature.Status -ne $Expected) {
        throw "$name signature $($signature.Status), expected $Expected"
    }
    if ($Expected -eq 'Valid' -and $signature.SignatureType -ne 'Authenticode') {
        throw "$name has no embedded Authenticode signature"
    }
    Write-Observation "$name signature $Expected $($signature.SignerCertificate.Thumbprint)"
}

function Get-MsiValue($Database, $Query) {
    $view = $Database.OpenView($Query)
    [void]$view.Execute()
    $row = $view.Fetch()
    if (!$row) { throw "MSI row missing for $Query" }
    return $row.StringData(1)
}

function Read-ActionLibrary($Package, $Label, $Expected) {
    $installer = New-Object -ComObject WindowsInstaller.Installer
    $db = $installer.OpenDatabase((Resolve-Path -LiteralPath $Package).Path, 0)
    $action = Get-MsiValue $db 'SELECT `Source` FROM `CustomAction` WHERE `Action` = ''CreateStartService'' AND `Target` = ''CreateStartService'''
    if ($action -cne 'Custom_Actions_Dll') {
        throw "$Label has an unexpected service custom action"
    }
    $view = $db.OpenView("SELECT Data FROM Binary WHERE Name = 'Custom_Actions_Dll'")
    [void]$view.Execute()
    $row = $view.Fetch()
    if (!$row) { throw "$Label is missing the service DLL" }
    $bytes = [Text.Encoding]::Latin1.GetBytes($row.ReadStream(1, $row.DataSize(1), 1))
    $machines = @{ x86_64 = 0x8664; aarch64 = 0xaa64 }
    $peOffset = [BitConverter]::ToInt32($bytes, 0x3c)
    $machine = [BitConverter]::ToUInt16($bytes, $peOffset + 4)
    if ($machine -ne $machines[$env:ARCH]) { throw "$Label has the wrong DLL architecture" }
    $path = "$env:RUNNER_TEMP/$Label-CustomActions.dll"
    [IO.File]::WriteAllBytes($path, $bytes)
    Assert-FileSignature $path $Expected
    $hash = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash
    Write-Observation "$Label $env:ARCH service DLL SHA-256 $hash"
    return $hash
}

function New-ControlPayload($Kind) {
    $source = (Resolve-Path -LiteralPath "$env:RUNNER_TEMP/official-1.5.5.msi").Path
    $extract = Join-Path $env:RUNNER_TEMP 'administrative-image'
    $argsMsi = "/a ""$source"" /qn /norestart TARGETDIR=""$extract"""
    $process = Start-Process msiexec.exe -ArgumentList $argsMsi -Wait -PassThru -WindowStyle Hidden
    if ($process.ExitCode -ne 0) { throw "Administrative extraction failed ($($process.ExitCode))" }
    $apps = @(Get-ChildItem -LiteralPath $extract -Recurse -File -Filter 'rustdesk.exe')
    if ($apps.Count -ne 1) { throw 'Expected exactly one RustDesk executable' }
    $payload = $apps[0].DirectoryName
    Assert-FileSignature $apps[0].FullName Valid
    if ($Kind -eq 'template') {
        Rename-Item -LiteralPath $apps[0].FullName -NewName 'RDAPPNAM.exe'
        Set-Content -Path "$payload/custom.txt" -Value 'placeholder' -NoNewline
        foreach ($asset in 'icon.ico','icon.png','logo.png','logo_light.png','logo_dark.png') {
            Set-Content -Path "$payload/data/flutter_assets/assets/$asset" -Value 'placeholder' -NoNewline
        }
    }
    return $payload
}

function Test-UnsignedBaseline($Kind) {
    $payload = New-ControlPayload $Kind
    $platform = @{ x86_64 = 'x64'; aarch64 = 'ARM64' }[$env:ARCH]
    $options = @('--arp', '-d', $payload)
    if ($Kind -eq 'template') { $options += '--template','--revision-version','0','--app-name','RDAPPNAM' }
    Push-Location baseline/res/msi
    try {
        python preprocess.py @options
        nuget restore msi.sln
        msbuild msi.sln -p:Configuration=Release -p:Platform=$platform /p:TargetVersion=Windows10
        $packages = @(Get-ChildItem 'Package/bin/*/Release/en-us/Package.msi')
        if ($packages.Count -ne 1) { throw 'Expected exactly one baseline MSI' }
        $null = Read-ActionLibrary $packages[0].FullName "baseline-$Kind" NotSigned
        Write-Observation "PASS reproduced unsigned $Kind service DLL at $env:BASELINE"
    } finally {
        Pop-Location
    }
}

function Get-PackagePins {
    $pins = @{
        x86_64 = @{
            TemplateId = '17022289663'
            TemplateDigest = 'sha256:fe2f22ec2915020b17fcfb9d2a5a1375b5291f0929202182b1be51ca37159844'
            StockId = '891461600'
            StockDigest = 'sha256:46740e381403f02d73c1c1dc0b85dfb2e4a982cdd2fcccb5e3edb5bbd199637c'
        }
        aarch64 = @{
            TemplateId = '17023762003'
            TemplateDigest = 'sha256:c674449b33deef2dd23db587f495f39667317a7a1eb85d288b171762a8d226a5'
            StockId = '891382068'
            StockDigest = 'sha256:a7c5c7dda2a38c03233d17444391bde789e971fabe55d4b1da4f8248e39600fc'
        }
    }
    if (!$pins.ContainsKey($env:ARCH)) { throw "No signed packages pinned for $env:ARCH" }
    return $pins[$env:ARCH]
}

function Assert-SourceBuild {
    $repo = "repos/$env:GITHUB_REPOSITORY"
    $run = gh api "$repo/actions/runs/$env:BUILD_RUN" | ConvertFrom-Json
    if ($run.head_sha -ne $env:BUILD -or $run.head_branch -ne 'test/sign-msi-custom-actions') {
        throw 'Unexpected producer branch or revision'
    }
    $jobs = gh api "$repo/actions/runs/$env:BUILD_RUN/jobs?per_page=100" | ConvertFrom-Json
    $job = @($jobs.jobs | Where-Object name -like "*/ $env:ARCH-pc-windows-msvc")
    if ($job.Count -ne 1 -or $job[0].conclusion -ne 'success') {
        throw "No successful Windows build for $env:ARCH"
    }
    $completed = @($job[0].steps | Where-Object conclusion -eq 'success' | Select-Object -ExpandProperty name)
    foreach ($step in 'Sign MSI custom actions','Verify embedded MSI custom action signatures','Sign rustdesk self-extracted file','Publish Release') {
        if ($step -notin $completed) { throw "Required producer step did not pass: $step" }
    }
    Write-Observation "Fix $env:FIX, test build $env:BUILD, run $env:BUILD_RUN, job $($job[0].id)"
    if ($env:SCENARIO -ne 'packages') { return }
    $publisher = $jobs.jobs | Where-Object name -like '*/ publish_unsigned'
    if ($publisher.conclusion -eq 'success') {
        Add-Content -LiteralPath $env:GITHUB_OUTPUT -Value 'archive=available'
    } else {
        Write-Observation "BLOCKED deployment archive comparison. Run $env:BUILD_RUN has no successful publish_unsigned job."
    }
}

function Get-FixedPackages($Pins) {
    Assert-SourceBuild
    $repo = "repos/$env:GITHUB_REPOSITORY"
    $artifact = gh api "$repo/actions/artifacts/$($Pins.TemplateId)" | ConvertFrom-Json
    $expected = "rustdesk-unsigned-msi-template-$env:ARCH"
    if ($artifact.workflow_run.id -ne $env:BUILD_RUN -or $artifact.name -ne $expected -or $artifact.expired) {
        throw "Wrong or expired $expected"
    }
    $zip = Join-Path $env:RUNNER_TEMP 'template.zip'
    Get-VerifiedDownload "$repo/actions/artifacts/$($Pins.TemplateId)/zip" $Pins.TemplateDigest $zip
    Expand-Archive -LiteralPath $zip -DestinationPath "$env:RUNNER_TEMP/template"
    $msi = Join-Path $env:RUNNER_TEMP 'stock.msi'
    Get-VerifiedDownload "$repo/releases/assets/$($Pins.StockId)" $Pins.StockDigest $msi
    $previous = Get-UpgradeVersion
    if ($previous) { Get-OfficialPackage $previous }
}

function Test-TemplateArchive($Template) {
    $repo = "repos/$env:GITHUB_REPOSITORY"
    $release = gh api "$repo/releases/tags/test-sign-msi-custom-actions" | ConvertFrom-Json
    $asset = $release.assets | Where-Object name -eq 'rustdesk-1.5.5-unsigned.tar.gz'
    if (!$asset) { throw 'Producer completed but the deployment archive is missing' }
    $archive = Join-Path $env:RUNNER_TEMP 'release.tar.gz'
    Get-VerifiedDownload "$repo/releases/assets/$($asset.id)" $asset.digest $archive
    $member = "msi-template/rustdesk-template-$env:ARCH.msi"
    & "$env:WINDIR\System32\tar.exe" -xzf $archive -C $env:RUNNER_TEMP $member
    $copy = Join-Path $env:RUNNER_TEMP $member
    $hash = (Get-FileHash -LiteralPath $copy).Hash
    if ($hash -ne (Get-FileHash -LiteralPath $Template).Hash) { throw 'Deployment template differs from build artifact' }
    Write-Observation "PASS archived template matches build artifact SHA-256 $hash"
}

function Test-FixedPackages {
    $stock = Join-Path $env:RUNNER_TEMP 'stock.msi'
    $template = Join-Path $env:RUNNER_TEMP "template/rustdesk-template-$env:ARCH.msi"
    Assert-FileSignature $stock Valid
    Assert-FileSignature $template NotSigned
    $stockHash = Read-ActionLibrary $stock fixed Valid
    $templateHash = Read-ActionLibrary $template template Valid
    if ($stockHash -ne $templateHash) { throw 'MSIs embed different service DLLs' }
    Write-Observation 'PASS stock and template contain the same signed native service DLL'
    Write-Observation 'Signer compatibility evidence covers only the certificates in these packages.'
}

function Get-PayloadHashes($Package, $Label) {
    $installer = New-Object -ComObject WindowsInstaller.Installer
    $db = $installer.OpenDatabase($Package, 0)
    $directory = Join-Path $env:RUNNER_TEMP "$Label-payload"
    $null = New-Item -ItemType Directory -Path $directory
    $streams = $db.OpenView('SELECT `Name`, `Data` FROM `_Streams`')
    [void]$streams.Execute()
    while ($stream = $streams.Fetch()) {
        $name = $stream.StringData(1)
        if ($name -notin 'cab1.cab','cab2.cab') { continue }
        $cab = Join-Path $directory $name
        $data = $stream.ReadStream(2, $stream.DataSize(2), 1)
        [IO.File]::WriteAllBytes($cab, [Text.Encoding]::Latin1.GetBytes($data))
        expand.exe $cab '-F:*' $directory | Out-Null
    }
    $files = $db.OpenView('SELECT `File`, `FileName` FROM `File`')
    [void]$files.Execute()
    while ($file = $files.Fetch()) {
        $name = $file.StringData(2).Split('|')[-1]
        if ($name -notmatch '\.(exe|dll)$') { continue }
        $key = $file.StringData(1)
        if ($key -notmatch '^[A-Za-z_][A-Za-z0-9_.]*$') { throw 'Invalid MSI file ID' }
        # The template renames the runner EXE to RDAPPNAM.exe before patching.
        if ($key -eq 'App.exe') { $name = $key }
        $hash = (Get-FileHash -LiteralPath (Join-Path $directory $key)).Hash
        "$name $hash"
    }
}

function Test-TemplatePayload {
    $stock = @(Get-PayloadHashes (Join-Path $env:RUNNER_TEMP 'stock.msi') stock)
    $template = Join-Path $env:RUNNER_TEMP "template/rustdesk-template-$env:ARCH.msi"
    $branded = @(Get-PayloadHashes $template template)
    if (!($stock -match '^App\.exe ') -or !($stock -match '^librustdesk\.dll ')) { throw 'Incomplete MSI payload' }
    if (Compare-Object $stock $branded) { throw 'Stock and template EXE or DLL hashes differ' }
    Write-Observation "PASS all $($stock.Count) packaged EXEs and DLLs match across the stock MSI and template"
}
