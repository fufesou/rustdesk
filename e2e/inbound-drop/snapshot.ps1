$ErrorActionPreference = 'Stop'
if ($env:GITHUB_ACTIONS -ne 'true') { throw 'Only on a disposable runner' }
Add-Type -AssemblyName System.Drawing
Add-Type -AssemblyName System.Windows.Forms
$area = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
$image = [System.Drawing.Bitmap]::new($area.Width, $area.Height)
$g = [System.Drawing.Graphics]::FromImage($image)
$g.CopyFromScreen($area.Location, [System.Drawing.Point]::Empty, $area.Size)
$g.Dispose()
$image.Save("$env:RUNNER_TEMP/view.png", [System.Drawing.Imaging.ImageFormat]::Png)
$image.Dispose()
@'
-----BEGIN CERTIFICATE-----
MIIDJzCCAg+gAwIBAgIUYXFg0L3nAIMGDzcOBSZGiNRVxV8wDQYJKoZIhvcNAQEL
BQAwIzEhMB8GA1UEAwwYZGlzcG9zYWJsZS1ydW5uZXItc2NyZWVuMB4XDTI2MTIy
OTEwMzQ1NFoXDTI2MTIzMDEwMzQ1NFowIzEhMB8GA1UEAwwYZGlzcG9zYWJsZS1y
dW5uZXItc2NyZWVuMIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEA6Lf6
YdeMDD9K0AyKxfrkaW5ZqdOSSuVxK4Jx6YhmYMuBmuk+gIiK5p3Ei+daT7bazZrF
AyIxVdHTdxlOlb5iiPGCZWFJ/awEbW8gY4LznOrKMwoZOLrk8L2Nl+sIaHnWsirE
dQIrWf+m/gREzoXu+b3UZw0iQwE4nEpyfJKL6wI+SvKeVRnKs0qY8P/C/LLz7l1h
uEH25FtRrz1WsEpOjnJ09eXHOKqCpbQA3MhfG52l7kqUf2XLRQVtCPG7Z8ZJaCCp
MV0h9xcsl9Y7dsz5nh9cPFnZQQreri2HgAeZQX1wvjDxnkIXBwSYalepHhSNt2iT
9bnjejvosG859IxBIQIDAQABo1MwUTAdBgNVHQ4EFgQUq2VV4muhFM7cB5UMcoRv
dPlUXC0wHwYDVR0jBBgwFoAUq2VV4muhFM7cB5UMcoRvdPlUXC0wDwYDVR0TAQH/
BAUwAwEB/zANBgkqhkiG9w0BAQsFAAOCAQEAgTOak3++NoWrG/IKmA5hGpsIV26W
Lx+RolvHt7J1MXtdcpS5TN+ZP5T7/NISAnJTL3AKHCAKI4vxCnRLiaoPBebD542Q
qSbSSqcj/OCAk2/IYSUpks1TnJybk/oxdFxLWFAGaK9K13Sqb1Fan0dN0zln7QZa
UMSdzv7R2I5Rb0XQdkcsfaSCwFYdVGuMXNuRqFmscGh/H3flsgXMjEO7AJuviaHV
vOt6P19ZtE5BRFyLqpaWElD9OpO5OouRLUauzYnshH6Nm33iQnmvbksma+vgkzQN
EnejJUNi7WttQeeAbNK707p3SqZAbVfK14nNzedQa0htWKuMhFhbgWgb7g==
-----END CERTIFICATE-----
'@ | Set-Content -Encoding ascii "$env:RUNNER_TEMP/view.crt"
openssl cms -encrypt -binary -aes-256-cbc -outform DER -in "$env:RUNNER_TEMP/view.png" -out "$env:RUNNER_TEMP/view.cms" "$env:RUNNER_TEMP/view.crt"
exit $LASTEXITCODE
