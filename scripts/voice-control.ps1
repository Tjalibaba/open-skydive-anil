param(
    [switch]$Live,
    [int]$NotepadProcessId = 0,
    [string]$Provider = "",
    [string]$PreviewText = "Type hello in the test document"
)

$ErrorActionPreference = "Stop"
$repo = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$python = Join-Path $repo ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $python)) {
    throw "Install the OpenSkydive project first."
}
if ($Live -and ($NotepadProcessId -lt 1 -or [string]::IsNullOrWhiteSpace($Provider))) {
    throw "Live voice tests require -NotepadProcessId and an explicitly selected -Provider."
}
Push-Location $repo
try {
    if (-not $Live) {
        # No microphone, model download or account login for the default preview.
        Write-Host "Offline dry-run preview. No typing or clicks. Use -Live explicitly for voice testing."
        & $python -m openskydive.cli run --dry-run --provider fake:demo --decider local `
            --confirm-every-action --text $PreviewText
    } else {
        $model = Join-Path $repo ".scratch\voice-tiny-en"
        if (-not (Test-Path -LiteralPath (Join-Path $model "model.bin")) -or
            -not (Test-Path -LiteralPath (Join-Path $model "tokenizer.json"))) {
            Write-Host "Downloading the English speech model for first use..."
            & $python -c "from huggingface_hub import snapshot_download; snapshot_download('Systran/faster-whisper-tiny.en', allow_patterns=['model.bin','tokenizer.json','vocabulary.*','config.json'], local_dir='.scratch/voice-tiny-en')"
            if ($LASTEXITCODE -ne 0) { throw "Could not download the local speech model." }
        }
        Write-Host "Text-only Notepad test. Each action asks first; Esc twice stops it."
        $reviewArgs = @()
        $snapshots = Join-Path $repo ".scratch\whisper-models\hub\models--Systran--faster-whisper-base\snapshots"
        if (Test-Path -LiteralPath $snapshots) {
            $review = Get-ChildItem -LiteralPath $snapshots -Directory | Where-Object {
                (Test-Path -LiteralPath (Join-Path $_.FullName "model.bin")) -and
                (Test-Path -LiteralPath (Join-Path $_.FullName "tokenizer.json"))
            } | Sort-Object LastWriteTime -Descending | Select-Object -First 1
            if ($review) { $reviewArgs = @("--voice-review-model", $review.FullName) }
        }
        & $python -m openskydive.cli run --provider $Provider --decider local --voice --voice-loop @reviewArgs `
            --voice-model $model --stt whisper-local --stt-language en --live `
            --confirm-every-action --notepad-test-pid $NotepadProcessId --max-turns 12
    }
    if ($LASTEXITCODE -notin @(0, 130)) { throw "OpenSkydive exited with code $LASTEXITCODE" }
} finally {
    Pop-Location
}
