# Native Windows ARM dependency preparation for the disposable CI runner.
# cryptography's pinned release has no Windows ARM wheel, so it is built from
# source against ARM OpenSSL. Never substitute x64 Python or OpenSSL libraries.
$ErrorActionPreference = 'Stop'
if (-not $env:GITHUB_ENV) { throw 'This helper is for the owned GitHub Actions build runner.' }

function Export-BuildVariable([string] $Name, [string] $Value) {
    [Environment]::SetEnvironmentVariable($Name, $Value, 'Process')
    "$Name=$Value" | Out-File -FilePath $env:GITHUB_ENV -Encoding utf8 -Append
}

$vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
$dumpbin = & $vswhere -latest -products '*' -find 'VC\Tools\MSVC\**\bin\Hostarm64\arm64\dumpbin.exe' |
    Select-Object -First 1
if (-not $dumpbin) { throw 'The native ARM64 MSVC toolchain is required.' }
$visualStudio = (& $vswhere -latest -products '*' -property installationPath | Select-Object -First 1)
$devcmd = Join-Path $visualStudio 'Common7\Tools\VsDevCmd.bat'
$nativeEnvironment = & cmd.exe /d /s /c "`"$devcmd`" -no_logo -arch=arm64 -host_arch=arm64 >nul && set"
if ($LASTEXITCODE -ne 0) { throw 'Could not activate the native ARM64 MSVC environment.' }
$buildVariables = @('PATH', 'INCLUDE', 'LIB', 'LIBPATH', 'VSINSTALLDIR', 'VCINSTALLDIR',
    'VCToolsInstallDir', 'VCToolsVersion', 'WindowsSdkDir', 'WindowsSDKVersion',
    'UniversalCRTSdkDir', 'UCRTVersion', 'WindowsSDKLibVersion', 'VSCMD_ARG_TGT_ARCH',
    'VSCMD_ARG_HOST_ARCH', 'DevEnvDir', 'ExtensionSdkDir')
foreach ($line in $nativeEnvironment) {
    $separator = $line.IndexOf('=')
    if ($separator -gt 0) {
        $name = $line.Substring(0, $separator)
        if ($name -in $buildVariables) { Export-BuildVariable $name $line.Substring($separator + 1) }
    }
}
# primp's pinned cmake crate predates the runner's Visual Studio version.
# Ninja uses the native compiler environment without guessing a VS generator.
Export-BuildVariable CMAKE_GENERATOR 'Ninja'
Export-BuildVariable CMAKE_TOOLCHAIN_FILE (Join-Path $PSScriptRoot 'arm64-msvc.cmake')
# Cargo's default nested sdist paths exceed CMake's Windows object-path budget.
Export-BuildVariable CARGO_TARGET_DIR (Join-Path $env:RUNNER_TEMP 'reach-arm64-cargo')
$clang = Join-Path $env:ProgramFiles 'LLVM\bin'
if (Test-Path (Join-Path $clang 'libclang.dll')) { Export-BuildVariable LIBCLANG_PATH $clang }
function Assert-Arm64Archive([string] $Path) {
    $headers = (& $dumpbin /headers $Path 2>&1) -join "`n"
    if ($LASTEXITCODE -ne 0 -or $headers -notmatch 'AA64 machine' -or $headers -match '(8664|14C) machine') {
        throw "OpenSSL archive is not verified ARM64 code: $Path"
    }
}

$rustHost = (& rustc -vV | Select-String '^host:').ToString()
if ($LASTEXITCODE -ne 0) { throw 'Native Rust is required on the Windows ARM runner.' }
if ($rustHost -notmatch 'aarch64-pc-windows-msvc') {
    & rustup toolchain install stable-aarch64-pc-windows-msvc --profile minimal
    if ($LASTEXITCODE -ne 0) { throw 'Could not prepare native ARM Rust.' }
    Export-BuildVariable RUSTUP_TOOLCHAIN 'stable-aarch64-pc-windows-msvc'
}
Export-BuildVariable CARGO_BUILD_TARGET 'aarch64-pc-windows-msvc'

$openssl = Join-Path $env:ProgramFiles 'OpenSSL'
$crypto = $null
if (Test-Path (Join-Path $openssl 'include\openssl\ssl.h')) {
    # The full ARM installer includes static libraries in its ARM64/MD tree.
    # Explicit *_static names avoid mistaking an import library for static code.
    $crypto = Get-ChildItem $openssl -Recurse -File -Filter 'libcrypto_static.lib' |
        Where-Object { $_.DirectoryName -match '\\arm64\\MD$' -and
            (Test-Path (Join-Path $_.DirectoryName 'libssl_static.lib')) } |
        Select-Object -First 1
}
if ($crypto) {
    Assert-Arm64Archive $crypto.FullName
    Assert-Arm64Archive (Join-Path $crypto.DirectoryName 'libssl_static.lib')
    Export-BuildVariable OPENSSL_DIR $openssl
    Export-BuildVariable OPENSSL_INCLUDE_DIR (Join-Path $openssl 'include')
    Export-BuildVariable OPENSSL_LIB_DIR $crypto.DirectoryName
    Export-BuildVariable OPENSSL_LIBS 'libssl_static:libcrypto_static'
    Write-Host 'Using installed ARM64 OpenSSL static MD libraries.'
} else {
    $vcpkgRoot = $env:VCPKG_INSTALLATION_ROOT
    if (-not $vcpkgRoot) { $vcpkgRoot = 'C:\vcpkg' }
    $vcpkg = Join-Path $vcpkgRoot 'vcpkg.exe'
    if (-not (Test-Path $vcpkg)) { throw 'Native ARM OpenSSL static libraries and vcpkg are unavailable.' }
    & $vcpkg install openssl:arm64-windows-static-md
    if ($LASTEXITCODE -ne 0) { throw 'Native ARM64 OpenSSL source build failed.' }
    $openssl = Join-Path $vcpkgRoot 'installed\arm64-windows-static-md'
    foreach ($required in @('include\openssl\ssl.h', 'lib\libssl.lib', 'lib\libcrypto.lib')) {
        if (-not (Test-Path (Join-Path $openssl $required))) { throw "Missing ARM OpenSSL file: $required" }
    }
    Assert-Arm64Archive (Join-Path $openssl 'lib\libcrypto.lib')
    Assert-Arm64Archive (Join-Path $openssl 'lib\libssl.lib')
    Export-BuildVariable OPENSSL_DIR $openssl
    Export-BuildVariable OPENSSL_INCLUDE_DIR (Join-Path $openssl 'include')
    Export-BuildVariable OPENSSL_LIB_DIR (Join-Path $openssl 'lib')
    Export-BuildVariable OPENSSL_LIBS 'libssl:libcrypto'
    Write-Host 'Built ARM64 OpenSSL static libraries with the dynamic MSVC runtime.'
}
Export-BuildVariable OPENSSL_STATIC '1'
