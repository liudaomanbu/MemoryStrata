#requires -Version 7.2
[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidatePattern('^[0-9a-f]{40}$')][string]$Commit,
    [Parameter(Mandatory)][ValidatePattern('^[0-9a-f]{40}$')][string]$Tree,
    [string]$WorkDir
)
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
$Repository='liudaomanbu/MemoryStrata'
$Asset='MemoryStrataDesktop-win.zip'

function Get-FullLocal([string]$Path) {
    if ($Path -notmatch '^[A-Za-z]:[\\/]' -or $Path.Substring(2).Contains(':')) {
        throw 'Use an explicit absolute local Windows path.'
    }
    foreach($part in ($Path.Substring(3) -split '[\\/]')){
        if ($part -and $part -notin '.','..' -and $part -match '[. ]$|[~]'){
            throw 'Ambiguous Windows path component is not supported.'
        }
    }
    # Normalize trailing separators before creating sibling paths.
    $full=[IO.Path]::GetFullPath($Path)
    $root=[IO.Path]::GetPathRoot($full)
    if ($full -ieq $root){throw 'A drive root is not a preview path.'}
    $full=$full.TrimEnd([char]92,[char]47)
    foreach($component in $full.Substring($root.Length).Split([char]92)){
        if ($component -match '[. ]$|[~]' -or $component -match '^(CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9])(?:\.|$)'){
            throw 'Ambiguous Windows path component is not supported.'
        }
    }
    if ([IO.Path]::GetPathRoot($full) -ieq $full){throw 'A drive root is not an installation, ledger, or staging path.'}
    $parent=$full
    while ($parent){
        if ((Test-Path -LiteralPath $parent) -and ((Get-Item -Force -LiteralPath $parent).Attributes -band [IO.FileAttributes]::ReparsePoint)){
            throw 'Reparse-point ancestor is not supported for trusted installation paths.'
        }
        $parent=[IO.Path]::GetDirectoryName($parent.TrimEnd('\'))
    }
    return $full
}
function Assert-SameHash([string]$Path,[string]$Expected) {
    if ((Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash -ine $Expected) { throw 'SHA-256 mismatch. Nothing was executed.' }
}
function Expand-VerifiedDesktop([string]$Zip,[string]$Destination) {
    # The outer archive pin is checked independently of the manifest it contains.
    Assert-SameHash $Zip $PackageSha256
    if (Test-Path -LiteralPath $Destination) {throw 'Package staging must be a new directory.'}
    $reader=[IO.Compression.ZipFile]::OpenRead($Zip)
    try {
        $names=[Collections.Generic.Dictionary[string,object]]::new([StringComparer]::OrdinalIgnoreCase)
        [long]$total=0
        foreach($entry in $reader.Entries){
            if ($entry.FullName -ceq 'MemoryStrataDesktop/' -and $entry.Length -eq 0){continue}
            $match=[regex]::Match($entry.FullName,'^MemoryStrataDesktop/([\p{L}\p{N}_][\p{L}\p{N}._-]{0,119})$')
            if (!$match.Success){throw 'Unexpected ZIP member layout.'}
            $n=$match.Groups[1].Value
            $type=($entry.ExternalAttributes -shr 16) -band 0xF000
            if ($n.EndsWith('.') -or $n -match '^(CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9])(?:\.|$)' -or
            ($entry.ExternalAttributes -band 0x400) -ne 0 -or $type -notin (0,0x8000) -or $names.ContainsKey($n)){
                throw 'Unsafe or duplicate ZIP member.'
            }
            $names.Add($n,$entry)
            $total += $entry.Length
            if ($total -gt 134217728 -or $names.Count -gt 64){throw 'ZIP package exceeds staging bounds.'}
        }
        if (!$names.ContainsKey('manifest.json') -or $names['manifest.json'].Length -gt 65536){throw 'Missing or oversized manifest.'}
        $stream=$names['manifest.json'].Open()
        try {
            $inputReader=[IO.StreamReader]::new($stream)
            try {$manifest=$inputReader.ReadToEnd() | ConvertFrom-Json -AsHashtable}
            finally {$inputReader.Dispose()}
        } finally {$stream.Dispose()}
        if ($manifest['format'] -cne 'memorystrata-desktop-local-baseline-1' -or $manifest['files'] -isnot [Collections.IDictionary] -or $names.Count -ne $manifest['files'].Count+1){throw 'Unexpected Desktop manifest.'}
        foreach($required in 'setup.py','run.py','memorystrata.pyz'){
            if (!$manifest['files'].Contains($required)){throw 'Missing required Desktop member.'}
        }
        foreach($n in $manifest['files'].Keys){
            if (!$names.ContainsKey($n) -or $names[$n].Name -cne $n -or $n -ieq 'manifest.json' -or $manifest['files'][$n] -cnotmatch '^[0-9a-f]{64}$'){
                throw 'Manifest and ZIP members disagree.'
            }
        }
        [void][IO.Directory]::CreateDirectory($Destination)
        foreach($n in $names.Keys){
            $output=Join-Path $Destination $n
            [IO.Compression.ZipFileExtensions]::ExtractToFile($names[$n],$output,$false)
            if ($n -ine 'manifest.json'){Assert-SameHash $output $manifest['files'][$n]}
        }
    } finally {$reader.Dispose()}
    return (Join-Path $Destination 'setup.py')
}
function Invoke-WithCleanGitEnvironment([scriptblock]$Run) {
    $old=@{}
    # These variables can redirect even a Git invocation with an explicit -C.
    $clear=@('GIT_DIR','GIT_WORK_TREE','GIT_COMMON_DIR','GIT_INDEX_FILE',
        'GIT_OBJECT_DIRECTORY','GIT_ALTERNATE_OBJECT_DIRECTORIES','GIT_QUARANTINE_PATH',
        'GIT_NAMESPACE','GIT_SHALLOW_FILE','GIT_GRAFT_FILE','GIT_REPLACE_REF_BASE',
        'GIT_TEMPLATE_DIR',
        'GIT_CONFIG','GIT_CONFIG_SYSTEM','GIT_CONFIG_COUNT','GIT_CONFIG_PARAMETERS')
    $clear+=@(Get-ChildItem Env: | Where-Object Name -match '^GIT_CONFIG_(KEY|VALUE)_\d+$' | ForEach-Object Name)
    foreach($name in ($clear+@('GIT_CONFIG_NOSYSTEM','GIT_CONFIG_GLOBAL','GIT_TERMINAL_PROMPT'))){
        $old[$name]=[Environment]::GetEnvironmentVariable($name)
    }
    try {
        foreach($name in $clear){if (Test-Path -LiteralPath "Env:$name"){Remove-Item -LiteralPath "Env:$name"}}
        $env:GIT_CONFIG_NOSYSTEM='1'; $env:GIT_CONFIG_GLOBAL='NUL'; $env:GIT_TERMINAL_PROMPT='0'
        & $Run
    } finally {
        foreach($name in $old.Keys){if ($null -ne $old[$name]){[Environment]::SetEnvironmentVariable($name,$old[$name])} elseif (Test-Path -LiteralPath "Env:$name"){Remove-Item -LiteralPath "Env:$name"}}
    }
}
function Invoke-SourceGit([string[]]$ArgList) {
        $nativeOptions=@('-C',$SourceDir,'-c','core.autocrlf=false','-c','core.askPass=','-c','credential.helper=','-c','http.lowSpeedLimit=1','-c','http.lowSpeedTime=15')
        & $Git @nativeOptions @ArgList
        if ($LASTEXITCODE -ne 0){throw 'Pinned public Git source command failed; no program was selected.'}
}
function Get-PinnedSource {
    if (!$Tree){throw 'Source mode also requires the published full Git tree SHA.'}
    [void][IO.Directory]::CreateDirectory($SourceDir)
    Invoke-SourceGit @('init','--quiet')
    Invoke-SourceGit @('fetch','--quiet','--depth=1',"https://github.com/$Repository.git",$Commit)
    if ((Invoke-SourceGit @('rev-parse','FETCH_HEAD')) -cne $Commit -or
        (Invoke-SourceGit @('rev-parse','FETCH_HEAD^{tree}')) -cne $Tree){throw 'Public download is not the pinned commit/tree.'}
    Invoke-SourceGit @('checkout','--quiet','--detach',$Commit)
    if ((Invoke-SourceGit @('rev-parse','HEAD^{tree}')) -cne $Tree -or (Invoke-SourceGit @('status','--porcelain'))){throw 'Expected a clean checkout of the pinned tree.'}
}
function Invoke-Setup([string]$Verb,[string[]]$Options) {
    & $Python '-I' '-B' $Setup $Verb @Options
    if ($LASTEXITCODE -ne 0) { throw "Desktop step '$Verb' failed. Stopped; no rollback or permission change was attempted." }
}
if (!$IsWindows) {throw 'This local Desktop preview requires Windows.'}
if (!$WorkDir) {
    if (!$env:LOCALAPPDATA){throw 'Specify an absolute, unused WorkDir.'}
    $WorkDir=Join-Path $env:LOCALAPPDATA ('MemoryStrata-GitHub-Preview-'+[guid]::NewGuid().ToString('N'))
}
$WorkDir=Get-FullLocal $WorkDir
$ProgramPath=Get-FullLocal ($WorkDir+'-program')
$LedgerHome=Get-FullLocal ($WorkDir+'-ledger')
$previewPaths=@($WorkDir,$ProgramPath,$LedgerHome)
for ($i=0; $i -lt $previewPaths.Count; $i++){
    for ($j=$i+1; $j -lt $previewPaths.Count; $j++){
        $a=$previewPaths[$i]; $b=$previewPaths[$j]
        $comparison=[StringComparison]::OrdinalIgnoreCase
        if ($a.Equals($b,$comparison) -or $a.StartsWith($b+[char]92,$comparison) -or $b.StartsWith($a+[char]92,$comparison)){
            throw 'Staging, program and ledger paths must be distinct and non-nested.'
        }
    }
}
foreach ($path in $previewPaths){
    if (Test-Path -LiteralPath $path){throw 'All three preview paths must be unused; no existing program or ledger may be replaced.'}
}
$Python=(Get-Command python -CommandType Application | Select-Object -First 1).Source
$Git=(Get-Command git -CommandType Application | Select-Object -First 1).Source
& $Python -I -B -c 'import sys; raise SystemExit(sys.version_info < (3,11))'
if ($LASTEXITCODE){throw 'Python 3.11+ is required.'}
$gitText=& $Git --version
if ($LASTEXITCODE -or $gitText -notmatch '^git version (\d+)\.(\d+)'){throw 'Git 2.28+ is required.'}
if ([version]::new([int]$Matches[1],[int]$Matches[2]) -lt [version]'2.28'){throw 'Git 2.28+ is required.'}

Invoke-WithCleanGitEnvironment {
$SourceDir=Join-Path $WorkDir 'checkout'
Get-PinnedSource
$builder=Join-Path $SourceDir 'tools/build_desktop_windows.py'
if (!(Test-Path -LiteralPath $builder -PathType Leaf)){throw 'The pinned commit has no Windows Desktop source builder.'}
$bundle=Join-Path $WorkDir $Asset
$pythonBootstrap='import pathlib, runpy, sys; builder = pathlib.Path(sys.argv[1]); sys.path.insert(0, str(builder.parent)); sys.argv = sys.argv[1:]; runpy.run_path(str(builder), run_name="__main__")'
& $Python -I -B -c $pythonBootstrap $builder $bundle | Out-Host
if ($LASTEXITCODE -or !(Test-Path -LiteralPath $bundle -PathType Leaf)){throw 'Pinned Desktop source build failed.'}
# This is the local build digest, not a remotely published checksum.
$PackageSha256=(Get-FileHash -LiteralPath $bundle -Algorithm SHA256).Hash.ToLowerInvariant()
$Setup=Expand-VerifiedDesktop $bundle (Join-Path $WorkDir 'verified-source')
Invoke-Setup install @('--program',$ProgramPath) | Out-Host
Invoke-Setup init-local @('--program',$ProgramPath,'--home',$LedgerHome) | Out-Host
$status=Invoke-Setup status @('--program',$ProgramPath,'--home',$LedgerHome) | ConvertFrom-Json
if ($status.local_active -isnot [bool] -or $status.local_active -or
    $status.outbound_enabled -isnot [bool] -or $status.outbound_enabled){
    throw 'New preview did not report a paused local ledger with outbound disabled.'
}
[pscustomobject]@{product='Desktop-source-preview';commit=$Commit;tree=$Tree;sha256=$PackageSha256;program=$ProgramPath;ledger=$LedgerHome;setup=$Setup;local_active=$status.local_active;outbound_enabled=$status.outbound_enabled} | ConvertTo-Json -Compress
}
