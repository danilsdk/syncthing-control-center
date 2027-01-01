# Windows x64 build host only. Nothing is downloaded by the installed app.
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$Output,
    [string]$WebViewPackage,
    [switch]$Lab,
    [switch]$SystemLab,
    [switch]$Preview
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
if (![Environment]::Is64BitOperatingSystem) { throw 'Windows x64 is required' }
$compiler = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
$version = '1.0.4402.50'
$sha256 = 'CE932A5FC2E49A050839434EEC3D31F8FF0B7CB8E2FFCC79CB541B256F4B1F2B'
$target = [IO.Path]::GetFullPath($Output)
if (Test-Path -LiteralPath $target) { throw 'Choose a new build directory' }
$stage = Join-Path ([IO.Path]::GetTempPath()) ('scc-webview-' + [Guid]::NewGuid().ToString('N'))
[void][IO.Directory]::CreateDirectory($stage)
try {
    if (!$WebViewPackage) {
        $WebViewPackage = Join-Path $stage 'webview.nupkg'
        $source = "https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/$version/microsoft.web.webview2.$version.nupkg"
        Invoke-WebRequest -UseBasicParsing -Uri $source -OutFile $WebViewPackage
    }
    if ((Get-FileHash -LiteralPath $WebViewPackage -Algorithm SHA256).Hash -ne $sha256) {
        throw 'Unexpected WebView2 SDK archive'
    }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $archive = [IO.Compression.ZipFile]::OpenRead((Resolve-Path -LiteralPath $WebViewPackage).Path)
    try {
        foreach ($member in @('lib/net462/Microsoft.Web.WebView2.Core.dll',
                'lib/net462/Microsoft.Web.WebView2.WinForms.dll',
                'runtimes/win-x64/native/WebView2Loader.dll')) {
            $file = Join-Path $stage ([IO.Path]::GetFileName($member))
            [IO.Compression.ZipFileExtensions]::ExtractToFile($archive.GetEntry($member), $file)
            $signature = Get-AuthenticodeSignature -LiteralPath $file
            if ($signature.Status -ne 'Valid' -or
                $signature.SignerCertificate.Subject -notmatch '^CN=Microsoft Corporation,') {
                throw 'Untrusted SDK component'
            }
        }
    } finally { $archive.Dispose() }

    $files = @(Get-ChildItem -LiteralPath (Join-Path $PSScriptRoot 'app') -File -Filter '*.cs' |
        Sort-Object Name | ForEach-Object { $_.FullName })
    & (Join-Path $PSScriptRoot 'app\Create-ApplicationIcon.ps1') -Destination "$stage\SCC.ico"
    $flags = @("/win32icon:$stage\SCC.ico",'/nologo','/target:winexe','/platform:x64','/optimize+','/warnaserror+','/utf8output',
        '/codepage:65001','/r:System.Drawing.dll','/r:System.Windows.Forms.dll',
        '/r:System.Security.dll','/r:System.Web.Extensions.dll',
        "/r:$stage\Microsoft.Web.WebView2.Core.dll","/r:$stage\Microsoft.Web.WebView2.WinForms.dll",
        "/win32manifest:$PSScriptRoot\app\app.manifest","/out:$stage\SCC.exe")
    if (($SystemLab -and $Lab) -or ($Preview -and ($Lab -or $SystemLab))) {
        throw 'Choose one build mode'
    }
    if ($Preview) { $flags += '/define:SCC_PREVIEW' }
    if ($SystemLab) {
        $flags += '/define:SCC_LAB;SCC_SYSTEM_TEST'
        $files += (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..\..\tests\integration\desktop\windows\system\Lab.cs')).Path
    }
    if ($Lab) {
        $flags += '/define:SCC_LAB;SCC_WINDOW_TEST'
        $files += (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..\..\tests\integration\desktop\windows\window\Lab.cs')).Path
    }
    & $compiler @flags @files
    if ($LASTEXITCODE -ne 0) { throw 'SCC compilation failed' }
    [void][IO.Directory]::CreateDirectory($target)
    foreach ($artifact in @('SCC.exe','Microsoft.Web.WebView2.Core.dll',
            'Microsoft.Web.WebView2.WinForms.dll','WebView2Loader.dll')) {
        [IO.File]::Copy((Join-Path $stage $artifact),(Join-Path $target $artifact))
    }
    Write-Output (Join-Path $target 'SCC.exe')
} finally {
    $expectedRoot = [IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\')
    if ([IO.Path]::GetDirectoryName([IO.Path]::GetFullPath($stage)) -eq $expectedRoot -and
        [IO.Path]::GetFileName($stage) -match '^scc-webview-[0-9a-f]{32}$') {
        Remove-Item -LiteralPath $stage -Recurse -Force
    }
}
