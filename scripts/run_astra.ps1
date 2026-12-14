param(
    [string] $ScoringStart = '2026-12-12T00:00:00Z',
    [string] $ScoringGrants,
    [ValidateRange(1, 1000)] [int] $ResearchLimit = 110,
    [ValidateRange(1, 65)] [int] $DailyNoteLimit = 10
)

$ErrorActionPreference = 'Stop'
$writerRoot = Split-Path -Parent $PSScriptRoot
$writerState = Join-Path $env:LOCALAPPDATA 'WSDM-Track1'
New-Item -ItemType Directory -Path $writerState -Force | Out-Null
if (-not $ScoringGrants) {
    $ScoringGrants = Join-Path $writerState 'astra-scoring-grants.json'
}
$writerPython = Join-Path $writerRoot '.venv/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $writerPython)) {
    throw 'Install the writer dependencies with uv sync before starting scoring.'
}

$savedOpenAIKey = $env:OPENAI_API_KEY
$savedBackend = $env:NOTE_WRITER_BACKEND
$savedTestMode = $env:TEST_MODE
$savedPythonEncoding = $env:PYTHONUTF8
$savedPath = $env:PATH
$secureKey = $null
Push-Location -LiteralPath $writerRoot
try {
    if (-not $env:OPENAI_API_KEY) {
        $keyFile = Join-Path $writerState 'astra-api-key.dpapi'
        if (-not (Test-Path -LiteralPath $keyFile)) {
            throw 'Supply OPENAI_API_KEY in your local environment or store the credential with Windows user encryption.'
        }
        $secureKey = Get-Content -Raw -LiteralPath $keyFile | ConvertTo-SecureString
        $env:OPENAI_API_KEY = [Net.NetworkCredential]::new('', $secureKey).Password
    }
    $env:NOTE_WRITER_BACKEND = 'openai-verified'
    $env:TEST_MODE = 'false'
    $env:PYTHONUTF8 = '1'
    $env:PATH = (Split-Path -Parent $writerPython) + [IO.Path]::PathSeparator + $savedPath
    $liveLog = Join-Path $writerState 'scoring-live.log'
    & $writerPython -u src/main.py --continuous --num-posts 100 --poll-seconds 60 `
        --max-live-research $ResearchLimit --live-notes-per-day $DailyNoteLimit `
        --live-resume-after-unconfirmed --scoring-start $ScoringStart --scoring-grants $ScoringGrants |
        Tee-Object -FilePath $liveLog -Append
    $writerExitCode = $LASTEXITCODE
} finally {
    if ($secureKey) { $secureKey.Dispose() }
    $env:OPENAI_API_KEY = $savedOpenAIKey
    $env:NOTE_WRITER_BACKEND = $savedBackend
    $env:TEST_MODE = $savedTestMode
    $env:PYTHONUTF8 = $savedPythonEncoding
    $env:PATH = $savedPath
    Pop-Location
}
exit $writerExitCode
