[CmdletBinding()]
param([string]$ModelRoot, [string]$AudioRoot, [string]$OutputRoot,
      [ValidateNotNullOrEmpty()][ValidateRange(1,19)][int[]]$Cases=(1..19),
      [switch]$ShowFailedTranscripts,
      [ValidateSet('audio19','followup','legacy')][string]$Suite='audio19',
      [ValidateSet('1','2','3','4','5','6','7','8','9','10','01','02','03','04','04_small','04_fast','04_noise','05','06','07','08','09','010','11','12','13','14','15_silence')][string[]]$LegacyCases)
$ErrorActionPreference = 'Stop'
# PowerShell parses an unquoted 09 argument as integer 9 before binding.
# Normalize only known numeric IDs; preserve the original 010 filename.
if ($LegacyCases) { $LegacyCases = @($LegacyCases | ForEach-Object {
    if ($_ -match '^[1-9]$') { '{0:D2}' -f [int]$_ }
    elseif ($_ -eq '10') { '010' }
    else { $_ }
}) }
if (@($Cases | Select-Object -Unique).Count -ne $Cases.Count) { throw 'Duplicate case IDs.' }
if ($LegacyCases -and ($Suite -ne 'legacy' -or @($LegacyCases | Select-Object -Unique).Count -ne $LegacyCases.Count)) { throw 'LegacyCases requires suite legacy and unique IDs.' }
$sourceRoot = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
if (-not $ModelRoot) {
    $candidates = @((Join-Path $sourceRoot 'models/stt'), (Join-Path $sourceRoot '../../../models/stt'))
    $ModelRoot = $candidates | Where-Object { Test-Path -LiteralPath (Join-Path $_ 'small/model.bin') } | Select-Object -First 1
}
if (-not $AudioRoot) {
    $audioFolder = if ($Suite -eq 'legacy') { 'legacy-audio' } else { 'user-audio' }
    $candidates = @((Join-Path $sourceRoot (Join-Path '..' $audioFolder)), (Join-Path $sourceRoot (Join-Path 'output/cooking-context-20261208' $audioFolder)))
    $AudioRoot = $candidates | Where-Object { Test-Path -LiteralPath (Join-Path $_ $(if ($Suite -eq 'legacy') { '01.m4a' } else { 'A13.m4a' })) } | Select-Object -First 1
}
if (-not $ModelRoot -or -not $AudioRoot) { throw 'Model/audio paths not found. Pass -ModelRoot and -AudioRoot.' }
$ModelRoot = (Resolve-Path -LiteralPath $ModelRoot).Path
$AudioRoot = (Resolve-Path -LiteralPath $AudioRoot).Path
$requiredFiles = if ($Suite -eq 'followup') { @('A13.m4a','A13_followup.m4a') }
elseif ($Suite -eq 'legacy' -and $LegacyCases) { $LegacyCases | ForEach-Object { $_ + '.m4a' } }
elseif ($Suite -eq 'legacy') { @('01','02','03','04','04_small','04_fast','04_noise','05','06','07','08','09','010','11','12','13','14','15_silence') | ForEach-Object { $_ + '.m4a' } }
else { $Cases | ForEach-Object { 'A{0:D2}.m4a' -f $_ } }
foreach ($name in $requiredFiles) {
    if (-not (Test-Path -LiteralPath (Join-Path $AudioRoot $name))) { throw "Missing recording: $name" }
}
if (-not $OutputRoot) { $OutputRoot = Join-Path (Split-Path $AudioRoot -Parent) 'offline-container-results' }
$OutputRoot = Join-Path $OutputRoot ('run-' + [guid]::NewGuid().ToString('N').Substring(0,12))
New-Item -ItemType Directory -Force -Path $OutputRoot | Out-Null
$OutputRoot = (Resolve-Path -LiteralPath $OutputRoot).Path
foreach ($path in @($sourceRoot,$ModelRoot,$AudioRoot,$OutputRoot)) {
    if ($path.Contains(',')) { throw 'Comma in bind-mount path is not supported.' }
}
$docker = (Get-Command docker -ErrorAction Stop).Source
$contextValue = & $docker context show
if ($LASTEXITCODE -ne 0) { throw 'Docker context unavailable.' }
$contextName = ($contextValue -join '').Trim()
$context = @((& $docker context inspect $contextName | ConvertFrom-Json))[0]
$endpoint = $context.Endpoints.docker.Host
if ($endpoint -notmatch '^(npipe|unix)://') { throw 'Only a local Docker engine is permitted; remote/offload context refused.' }
$engineValue = & $docker --context $contextName info --format '{{.OSType}}'
$engineExit = $LASTEXITCODE
$engineType = ($engineValue -join '').Trim()
if ($engineExit -ne 0 -or $engineType -ne 'linux') { throw 'Start Docker Desktop using Linux containers, then run this script in ordinary PowerShell.' }
# Build context contains checker code and dependency names only. No audio,
# model, credentials or project source is uploaded during dependency download.
$image = 'kini-offline-audio-check:20261208'
& $docker --context $contextName build -t $image $PSScriptRoot
if ($LASTEXITCODE -ne 0) { throw 'Dependency image build failed; no audio check ran.' }
$container = 'kini-audio-offline-' + [guid]::NewGuid().ToString('N').Substring(0,12)
$createArgs = @('--context',$contextName,'create','--name',$container,
    '--network','none','--log-driver','none','--read-only','--cap-drop','ALL','--security-opt','no-new-privileges',
    '--env',('KINI_AUDIO_SUITE=' + $Suite),
    '--env',('KINI_LEGACY_CASES=' + ($LegacyCases -join ',')),
    '--env',('KINI_AUDIO_CASES=' + ($Cases -join ',')),
    '--env',('KINI_AUDIO_SHOW_FAILED_TRANSCRIPTS=' + [int]$ShowFailedTranscripts.IsPresent),
    '--pids-limit','256','--memory','3g','--cpus','2','--tmpfs','/tmp:rw,nosuid,nodev,size=128m',
    '--mount',"type=bind,src=$sourceRoot,dst=/src,readonly",
    '--mount',"type=bind,src=$ModelRoot,dst=/models,readonly",
    '--mount',"type=bind,src=$AudioRoot,dst=/audio,readonly",
    '--mount',"type=bind,src=$OutputRoot,dst=/results",$image)
& $docker @createArgs | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'Isolated container creation failed.' }
try {
    $info = @((& $docker --context $contextName inspect $container | ConvertFrom-Json))[0]
    if ($LASTEXITCODE -ne 0 -or $info.HostConfig.NetworkMode -ne 'none' -or $info.HostConfig.LogConfig.Type -ne 'none' -or -not $info.HostConfig.ReadonlyRootfs) {
        throw 'Isolation inspection failed. Container will not be started.'
    }
    $info.HostConfig | Select-Object NetworkMode,LogConfig,ReadonlyRootfs,CapDrop,SecurityOpt,PidsLimit,Memory |
        ConvertTo-Json -Depth 4 | Set-Content -LiteralPath (Join-Path $OutputRoot 'docker-isolation.json') -Encoding UTF8
    & $docker --context $contextName start --attach $container
    $status = @((& $docker --context $contextName inspect $container | ConvertFrom-Json))[0].State
    $status | Select-Object Status,ExitCode,OOMKilled,Error |
        ConvertTo-Json | Set-Content -LiteralPath (Join-Path $OutputRoot 'container-state.json') -Encoding UTF8
    if ($status.ExitCode -ne 0) { throw "Checker exit $($status.ExitCode). Read partial results in $OutputRoot; do not treat as all passed." }
    $summaryFile = Join-Path $OutputRoot 'summary.json'
    if (-not (Test-Path -LiteralPath $summaryFile)) { throw 'Missing summary; no complete test result.' }
    $summary = Get-Content -LiteralPath $summaryFile -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($summary.total -ne @($requiredFiles).Count) { throw 'Incomplete recording set; do not treat as all passed.' }
    Write-Host "Results: $OutputRoot"
} finally {
    & $docker --context $contextName rm --force $container | Out-Null
}
