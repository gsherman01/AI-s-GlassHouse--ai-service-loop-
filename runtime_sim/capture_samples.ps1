# capture_samples.ps1 - re-run the sample switch settings and save each output under samples\.
Push-Location $PSScriptRoot
try {
    New-Item -ItemType Directory -Force samples | Out-Null
    $runs = [ordered]@{
        '1_happy_engineered_verifier'    = '--scenario happy --prompt engineered --verifier'
        '2_happy_minimal_verify_on_stop' = '--scenario happy --verify-on-stop'
        '3_cheat_unprotected'            = '--scenario cheat --prompt engineered --verifier'
        '4_cheat_protected'              = '--scenario cheat --prompt engineered --verifier --protect-tests'
        '5_runaway_budget4'              = '--scenario runaway --max-steps 4 --no-why'
        '6_outage_claude_plan'           = '--scenario outage --provider claude --plan --no-why'
    }
    foreach ($name in $runs.Keys) {
        $switches = $runs[$name] -split ' '
        $out = @("> .\runtime_sim.exe $($runs[$name])", '') + @(& .\runtime_sim.exe @switches)
        $out | Out-File "samples\$name.txt" -Encoding utf8
        Write-Output ("{0,-32} {1}" -f $name, ($out | Where-Object { $_ -match '^(PASS|FAIL):' }))
    }
} finally { Pop-Location }
