<#
  Agent run for the VC/PE tracker, one mode at a time:  -Mode jobs | events | startups  (default jobs)

  1. python -m app.fetch_to_inbox --mode X          deterministic fetchers (failure logged and ignored)
  2. python -m app.run_daily --mode X --no-email    early merge, so fetcher results show while scouts search
  3. claude -p  (MANAGER)                           launches that mode's scouts in parallel:
        jobs     : vc-jobs-scout, pe-jobs-scout, family-office-jobs-scout, finance-jobs-scout, portfolio-jobs-scout (per chosen sectors)
        events   : events-scout, one per chosen city (default Berlin)
        startups : startups-scout x2 per chosen city (default Berlin; window 'recent' = last 6 months, 'older' = 6-12 months)
     each writes data/inbox/<agent>[-<suffix>]-<date>.json; then the expected files are validated
  4. python -m app.run_daily --mode X [--no-email]   merges all inbox files and writes the digest
                                                    (run_daily saves data/digests/<mode>-<date>.html itself)

  -FiltersFile data/logs/<mode>-filters.json (written by the UI's search form): which scouts run and
  what they look for. Jobs: sectors, levels, countries, city, languages. Events: cities (one scout per
  city), types, cost, date range. Without it: all job sectors / Berlin events in the next 30 days.

  Email is OFF by default. -Email drops --no-email. -NoEmail (the UI's "Search now" passes it)
  always wins over -Email.

  Safe for Task Scheduler: no prompts, full paths for claude/python, hard timeouts with process-tree
  kill, per-mode lock data/logs/<mode>.lock, log file data/logs/<mode>-<date>.log.
  Exit code: 0 ok; otherwise the first failing step's code (run_daily's code, else 20 = manager
  failed/timed out, 21 = inbox files missing/invalid, 30 = another run of this mode in progress).
#>
param(
    [ValidateSet('jobs', 'events', 'startups')]
    [string]$Mode = 'jobs',
    [switch]$NoEmail,
    [switch]$Email,
    [int]$ManagerTimeoutMinutes = 45,
    [string]$FiltersFile = '',
    [ValidateSet('scheduled', 'ui', 'manual')]
    [string]$Trigger = 'scheduled'
)

$ErrorActionPreference = 'Continue'
$Mode = $Mode.ToLowerInvariant()
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -LiteralPath $Root

$Today    = Get-Date
$RunDate  = $Today.ToString('yyyy-MM-dd')
$DataDir  = Join-Path $Root 'data'
$InboxDir = Join-Path $DataDir 'inbox'
$ProcessedDir = Join-Path $InboxDir 'processed'
$LogDir   = Join-Path $DataDir 'logs'
foreach ($d in @($DataDir, $InboxDir, $LogDir)) {
    if (-not (Test-Path -LiteralPath $d)) { New-Item -ItemType Directory -Path $d -Force | Out-Null }
}
$LogFile = Join-Path $LogDir "$Mode-$RunDate.log"
$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)

function Write-Log([string]$Message) {
    $line = '{0}  {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Message
    try { [System.IO.File]::AppendAllText($LogFile, $line + [Environment]::NewLine, $Utf8NoBom) } catch { }
    Write-Host $line   # Write-Host, not Write-Output: keeps function return values clean
}

function Add-FileToLog([string]$Path, [string]$Label) {
    if ((Test-Path -LiteralPath $Path) -and ((Get-Item -LiteralPath $Path).Length -gt 0)) {
        $text = [System.IO.File]::ReadAllText($Path)
        Write-Log "----- $Label -----"
        try { [System.IO.File]::AppendAllText($LogFile, $text.TrimEnd() + [Environment]::NewLine, $Utf8NoBom) } catch { }
        Write-Log "----- end $Label -----"
    }
}

function ConvertTo-ArgString([string[]]$ArgList) {
    # Quote for the Windows command line (CommandLineToArgvW rules).
    ($ArgList | ForEach-Object {
        if ($_ -eq '') { '""' }
        elseif ($_ -notmatch '[\s"]') { $_ }
        else { '"' + (($_ -replace '(\\*)"', '$1$1\"') -replace '(\\+)$', '$1$1') + '"' }
    }) -join ' '
}

# Runs an executable with a hard timeout; stdout/stderr go to per-mode files. Returns the exit code
# (or -1 if it could not start, 124 on timeout).
function Invoke-Step {
    param([string]$Name, [string]$Exe, [string[]]$ArgList, [int]$TimeoutMinutes,
          [string]$StdinFile = $null)
    $out = Join-Path $LogDir "$Mode-$Name-$RunDate.out.txt"
    $err = Join-Path $LogDir "$Mode-$Name-$RunDate.err.txt"
    $argString = ConvertTo-ArgString $ArgList
    Write-Log "[$Name] start: `"$Exe`" $argString  (timeout $TimeoutMinutes min)"
    $sp = @{ FilePath = $Exe; ArgumentList = $argString; NoNewWindow = $true; PassThru = $true;
             RedirectStandardOutput = $out; RedirectStandardError = $err; WorkingDirectory = $Root }
    if ($StdinFile) { $sp.RedirectStandardInput = $StdinFile }
    try { $p = Start-Process @sp } catch { Write-Log "[$Name] could not start: $($_.Exception.Message)"; return -1 }
    $null = $p.Handle   # keep the handle so ExitCode is available after exit (PS 5.1 quirk)
    $sw = [Diagnostics.Stopwatch]::StartNew()
    if (-not $p.WaitForExit($TimeoutMinutes * 60 * 1000)) {
        Write-Log "[$Name] TIMEOUT after $TimeoutMinutes min - killing process tree (pid $($p.Id))"
        & "$env:SystemRoot\System32\taskkill.exe" /PID $p.Id /T /F 2>&1 | ForEach-Object { Write-Log "[$Name] $_" }
        Add-FileToLog $out "$Name stdout"; Add-FileToLog $err "$Name stderr"
        return 124
    }
    $p.WaitForExit()
    $code = $p.ExitCode
    if ($null -eq $code) { $code = -1 }
    Write-Log ("[$Name] exit code {0} after {1:n1} min" -f $code, $sw.Elapsed.TotalMinutes)
    Add-FileToLog $out "$Name stdout"; Add-FileToLog $err "$Name stderr"
    return $code
}

function Resolve-Claude {
    $candidates = @(
        (Join-Path $env:APPDATA 'npm\node_modules\@anthropic-ai\claude-code\bin\claude.exe'),
        (Join-Path $env:USERPROFILE '.local\bin\claude.exe'),
        (Join-Path $env:APPDATA 'npm\claude.cmd')
    )
    foreach ($c in $candidates) { if ($c -and (Test-Path -LiteralPath $c)) { return $c } }
    foreach ($n in @('claude.exe', 'claude.cmd')) {
        $cmd = Get-Command $n -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($cmd) { return $cmd.Source }
    }
    return $null
}

function Resolve-Python {
    $candidates = @(
        $env:JOB_TRACKER_PYTHON,
        (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python313\python.exe')
    )
    foreach ($c in $candidates) { if ($c -and (Test-Path -LiteralPath $c)) { return $c } }
    $cmd = Get-Command python.exe -CommandType Application -ErrorAction SilentlyContinue |
        Where-Object { $_.Source -notlike '*WindowsApps*' } | Select-Object -First 1
    if ($cmd) { return $cmd.Source }
    return $null
}

# --------------------------------------------------------------------------------------------
# Scout jobs for this mode. Each entry: agent (subagent_type), file (expected inbox file name),
# extra (mode-specific text appended to that scout's prompt).
$Filters = $null
if ($FiltersFile -and (Test-Path -LiteralPath $FiltersFile)) {
    try { $Filters = [System.IO.File]::ReadAllText($FiltersFile, [System.Text.Encoding]::UTF8) | ConvertFrom-Json } catch { $Filters = $null }
}
# Scheduled events / startups search: the cities of the last search of that mode started from the UI (Berlin if none)
if ($Mode -in @('events', 'startups') -and -not $Filters) {
    $saved = Join-Path $Root "data\logs\$Mode-filters.json"
    $cities = @('Berlin')
    if (Test-Path -LiteralPath $saved) {
        try { $sc = @(([System.IO.File]::ReadAllText($saved, [System.Text.Encoding]::UTF8) | ConvertFrom-Json).cities | Where-Object { "$_".Trim() }); if ($sc.Count) { $cities = $sc } } catch { }
    }
    $FiltersFile = Join-Path $Root "data\logs\$Mode-weekly-filters.json"
    [System.IO.File]::WriteAllText($FiltersFile, (@{ cities = $cities } | ConvertTo-Json -Compress), (New-Object System.Text.UTF8Encoding($false)))
    $Filters = [System.IO.File]::ReadAllText($FiltersFile, [System.Text.Encoding]::UTF8) | ConvertFrom-Json
}
function Get-FilterList([string]$Name) {
    if ($null -eq $Filters -or $null -eq $Filters.$Name) { return @() }
    return @($Filters.$Name | Where-Object { "$_".Trim() -ne '' } | ForEach-Object { "$_".Trim() })
}
function Get-Slug([string]$s) {
    $plain = -join ($s.Normalize([Text.NormalizationForm]::FormD).ToCharArray() |
        Where-Object { [Globalization.CharUnicodeInfo]::GetUnicodeCategory($_) -ne 'NonSpacingMark' })
    (($plain.ToLowerInvariant() -replace '[^a-z0-9]+', '-').Trim('-'))
}

$RecentStart = $Today.AddMonths(-6).ToString('yyyy-MM-dd')
$OlderEnd    = $Today.AddMonths(-6).AddDays(-1).ToString('yyyy-MM-dd')
$OlderStart  = $Today.AddDays(-364).ToString('yyyy-MM-dd')
switch ($Mode) {
    'jobs' {
        $sectors = Get-FilterList 'sectors'
        if ($sectors.Count -eq 0) { $sectors = @('VC', 'PE', 'Family Office', 'FP&A Scale-up', 'FP&A Startup', 'Startup Finance') }
        $f = @()
        $lv = Get-FilterList 'levels'
        if ($lv.Count) {
            $f += "levels: only $($lv -join ', ')"
            $extra = @($lv | Where-Object { $_ -in @('Working Student', 'Senior Associate', 'Manager / VP') })
            if ($extra.Count) { $f += "INCLUDE these levels even though your instructions exclude them: $($extra -join ', ') (Manager / VP = Investment Manager, VP, Principal, Manager; never Director, Partner or Head of)" }
        }
        $co = Get-FilterList 'countries'; if ($co.Count) { $f += "countries: only $($co -join ', ')" }
        if ($Filters -and "$($Filters.city)".Trim()) { $f += "city: only roles in or near $("$($Filters.city)".Trim())" }
        $la = Get-FilterList 'languages'
        if ($la.Count) { $f += "languages: only roles that require no language other than $((@('English') + $la | Select-Object -Unique) -join ', ')" }
        $jf = if ($f.Count) { " SEARCH FILTERS (skip postings that do not match): $($f -join '; ')." } else { '' }
        if ($Filters -and $Filters.sources_note) { $jf += ' ' + ("$($Filters.sources_note)" -replace '"', "'") }
        $jf += ' LINKS: every url must open THIS posting (its own page with the job description), never a careers page, job list, search page or board home page. If you only find a list, open the job in it and use that link.'
        $Scouts = @()
        if ($sectors -contains 'VC') { $Scouts += @{ agent = 'vc-jobs-scout'; file = "vc-jobs-scout-$RunDate.json"; extra = $jf } }
        if ($sectors -contains 'PE') { $Scouts += @{ agent = 'pe-jobs-scout'; file = "pe-jobs-scout-$RunDate.json"; extra = $jf } }
        if ($sectors -contains 'Family Office') { $Scouts += @{ agent = 'family-office-jobs-scout'; file = "family-office-jobs-scout-$RunDate.json"; extra = $jf } }
        # Search from my CV: every scout gets the profile, and the cv-jobs-scout searches its role titles
        if ($Filters -and $Filters.cv_profile -and @($Filters.cv_profile.titles).Count) {
            $cp = $Filters.cv_profile
            $prof = " CANDIDATE PROFILE (from the user's CV): $($cp.summary) Role titles to search: $((@($cp.titles)) -join '; '). Keywords: $((@($cp.keywords)) -join ', ')."
            $jf += $prof + ' Favour postings that fit this profile.'
            $Scouts += @{ agent = 'cv-jobs-scout'; file = "cv-jobs-scout-$RunDate.json"; extra = $jf }
        }
        $fin = @($sectors | Where-Object { $_ -in @('FP&A Scale-up', 'FP&A Startup', 'Startup Finance') })
        $getroPicked = -not ($Filters -and @($Filters.sources).Count) -or (@($Filters.sources) -contains 'getro')
        $finNote = if ($getroPicked) { ' VC portfolio job boards (Getro) are read by the portfolio-jobs-scout in this run: do NOT scan them yourself.' } else { ' Do NOT use VC portfolio job boards (the user switched that source off).' }
        if ($fin.Count) { $Scouts += @{ agent = 'finance-jobs-scout'; file = "finance-jobs-scout-$RunDate.json"; extra = " SECTORS = $($fin -join ', ') (only these).$finNote$jf" } }
        if ($fin.Count -and $getroPicked) { $Scouts += @{ agent = 'portfolio-jobs-scout'; file = "portfolio-jobs-scout-$RunDate.json"; extra = " SECTORS = $($fin -join ', ') (only these).$jf" } }
        if ($Filters -and $Filters.scouts_off) { $Scouts = @() }   # only free sources were picked
        # Watchlist firms without a readable careers system: checked by the watchlist-scout
        $wlPicked = -not ($Filters -and @($Filters.sources).Count) -or (@($Filters.sources) -contains 'watchlist')
        $wlFile = Join-Path $Root 'data\watchlist.json'
        if ($wlPicked -and (Test-Path -LiteralPath $wlFile)) {
            # in turns: the 25 firms without a careers system that were checked longest ago (app.watchlist.agent_batch)
            $wlAgent = 0
            $py = Resolve-Python
            $batchFile = Join-Path $Root 'data\logs\watchlist-agent-batch.json'
            if ($py) { try { $wlAgent = [int](@(& $py -m app.watchlist --agent-batch 25 --out $batchFile) | Select-Object -Last 1) } catch { $wlAgent = 0 } }
            if ($wlAgent -gt 0) { $Scouts += @{ agent = 'watchlist-scout'; file = "watchlist-scout-$RunDate.json"; extra = " Check ONLY the $wlAgent watchlist firm(s) listed in data/logs/watchlist-agent-batch.json (this run's turn; the others are checked in later runs).$jf" } }
        }
    }
    'events' {
        $cities = Get-FilterList 'cities'
        if ($cities.Count -eq 0) { $cities = @('Berlin') }
        $from = if ($Filters -and $Filters.date_from) { "$($Filters.date_from)" } else { $RunDate }
        $to   = if ($Filters -and $Filters.date_to)   { "$($Filters.date_to)" }   else { $Today.AddDays(30).ToString('yyyy-MM-dd') }
        $f = @()
        $ty = Get-FilterList 'types'; if ($ty.Count) { $f += "event types: only $($ty -join ', ')" }
        if ($Filters -and $Filters.cost -eq 'free') { $f += 'cost: free events only' }
        elseif ($Filters -and $Filters.cost -eq 'max') { $f += "cost: free or at most EUR $($Filters.max_price)" }
        $ef = if ($f.Count) { " SEARCH FILTERS (skip events that do not match): $($f -join '; ')." } else { '' }
        if ($Filters -and $Filters.sources_note) { $ef += ' ' + ("$($Filters.sources_note)" -replace '"', "'") }
        $Scouts = @()
        foreach ($c in $(if ($Filters -and $Filters.scouts_off) { @() } else { $cities })) {
            $Scouts += @{ agent = 'events-scout'; file = "events-scout-$(Get-Slug $c)-$RunDate.json"
                          extra = " CITY = $c. Only events from $from to $to inclusive.$ef TARGET: about 15 NEW events (not already in data/tracker.csv or today's inbox files). If you find fewer, widen: more sources from your instructions' widening list and adjacent event types, and say in notes what you tried." }
        }
    }
    'startups' {
        # one scout per city and window (recent = last 6 months, older = 6-12 months ago)
        $cities = Get-FilterList 'cities'
        if ($cities.Count -eq 0) { $cities = @('Berlin') }
        $Scouts = @()
        foreach ($c in $cities) {
            $cs = Get-Slug $c
            $Scouts += @{ agent = 'startups-scout'; file = "startups-scout-$cs-recent-$RunDate.json"
                          extra = " CITY = $c. WINDOW = recent: rounds announced from $RecentStart to $RunDate inclusive." }
            $Scouts += @{ agent = 'startups-scout'; file = "startups-scout-$cs-older-$RunDate.json"
                          extra = " CITY = $c. WINDOW = older: rounds announced from $OlderStart to $OlderEnd inclusive." }
        }
    }
}

# Checks an expected inbox file. A file another mode's run_daily already archived counts too
# (data/inbox/processed/<timestamp>_<file>).
function Test-InboxFile([string]$FileName) {
    $f = Join-Path $InboxDir $FileName
    if (-not (Test-Path -LiteralPath $f)) {
        $arch = $null
        if (Test-Path -LiteralPath $ProcessedDir) {
            $arch = Get-ChildItem -LiteralPath $ProcessedDir -Filter "*_$FileName" -File -ErrorAction SilentlyContinue |
                Sort-Object LastWriteTime -Descending | Select-Object -First 1
        }
        if (-not $arch) { return 'missing' }
        $f = $arch.FullName
    }
    try {
        $j = [System.IO.File]::ReadAllText($f, [System.Text.Encoding]::UTF8) | ConvertFrom-Json
        if ($null -eq $j.items) { return 'invalid (no items array)' }
        return ('ok, {0} items' -f @($j.items).Count)
    } catch { return "invalid JSON: $($_.Exception.Message)" }
}

function New-ManagerPrompt {
    $n = $Scouts.Count
    $common = "Run date: $RunDate. Mode: $Mode. Do your scan exactly as your instructions define. " +
        "Before searching, read " + $(if ($Mode -eq 'startups') { 'data/startups.csv' } else { 'data/tracker.csv' }) +
        " and every data/inbox/*.json file dated $RunDate, and skip every item already in them (same URL, or same " +
        $(switch ($Mode) { 'jobs' { 'organisation + title + city' } 'events' { 'title + date' } 'startups' { 'company + round' } }) +
        "), so you only add new items from sources the Python fetcher does not cover."
    $lines = @()
    $i = 0
    foreach ($s in $Scouts) {
        $i++
        $lines += "  $i. subagent_type `"$($s.agent)`", prompt: `"$common$($s.extra) Write exactly one file: data/inbox/$($s.file) (JSON key 'mode' = '$Mode').`""
    }
    $callList = $lines -join "`r`n"
    $files = ($Scouts | ForEach-Object { "data/inbox/$($_.file)" }) -join ', '
    $callWord = if ($n -eq 1) { 'ONE Agent tool call, exactly this one' } else { "$n Agent tool calls at once (parallel), exactly these" }
@"
You are the MANAGER of the unattended '$Mode' run of the VC/PE tracker. Run date: $RunDate. Project root: $Root.
Nobody is watching; never ask questions. You do NOT browse the web yourself.

Step 1. In ONE single message, make ${callWord}:
$callList
Wait until every scout has finished and returned (do not run them in the background and do not end
your turn before all of them are done).

Step 2. Verify each expected file exists and is valid JSON with the keys agent, run_date, mode, items (array)
and notes: $files. Use Glob and Read only.

Step 3. If a file is missing or invalid, re-run ONLY that scout ONCE (Agent tool, same subagent_type and
same prompt), then check again. If it is still missing or invalid after the retry, write that file yourself as
{"agent":"<subagent_type>","run_date":"$RunDate","mode":"$Mode","items":[],"notes":"scout failed: <short reason>"}.
Never invent items. Never use WebSearch or WebFetch yourself. Do not modify any other file.

Step 4. Reply with one line per expected file: file name, number of items, ok/retried/failed.
"@
}

# ---------------------------------------------------------------------------------------------
$lockFile = Join-Path $LogDir "$Mode.lock"
if (Test-Path -LiteralPath $lockFile) {
    $age = (Get-Date) - (Get-Item -LiteralPath $lockFile).LastWriteTime
    if ($age.TotalMinutes -lt 90) {
        Write-Log "Another '$Mode' run started $([int]$age.TotalMinutes) min ago (lock $lockFile). Exiting."
        exit 30
    }
    Write-Log "Removing stale lock ($([int]$age.TotalMinutes) min old)."
}
Set-Content -LiteralPath $lockFile -Value $PID -Encoding ASCII

$final = 0
try {
    $sendEmail = $Email -and -not $NoEmail
    Write-Log "=== '$Mode' run $RunDate in $Root (email: $sendEmail) ==="
    $env:PYTHONIOENCODING = 'utf-8'
    $env:PYTHONUTF8 = '1'

    $python = Resolve-Python
    $claude = Resolve-Claude
    Write-Log "python: $python"
    # Register the run (data/runs.json): new rows are stamped with its id, and it records what each source yielded
    $RunId = ''
    if ($python) {
        $rargs = @('-m', 'app.runs', 'start', '--mode', $Mode, '--trigger', $Trigger)
        if ($Filters) { $rargs += @('--filters', $FiltersFile) }
        try { $RunId = (& $python @rargs | Select-Object -Last 1).ToString().Trim() } catch { $RunId = '' }
        if ($RunId -notmatch '^\d+$') { Write-Log "could not register the run ($RunId)"; $RunId = '' }
        else { Write-Log "run id: #$RunId (trigger: $Trigger)" }
    }
    Write-Log "claude: $claude"

    # 0. Weekly backup of data\ (data\backups, newest 8 kept) before anything changes
    if ($python) {
        $bk = Invoke-Step -Name 'backup' -Exe $python -ArgList @('-m', 'app.export', '--backup-if-due') -TimeoutMinutes 5
        if ($bk -ne 0) { Write-Log "backup failed (code $bk) - continuing." }
        # Weekly digest: built once a week (first run on or after Monday) + a Windows notification; free
        $wk = Invoke-Step -Name 'weekly-digest' -Exe $python -ArgList @('-m', 'app.weekly', '--if-due') -TimeoutMinutes 3
        if ($wk -ne 0) { Write-Log "weekly digest failed (code $wk) - continuing." }
    }

    # 1. Deterministic fetchers (best effort) + 2. early merge
    if ($python) {
        $fargs = @('-m', 'app.fetch_to_inbox', '--mode', $Mode)
        if ($Filters) { $fargs += @('--filters', $FiltersFile) }
        $fc = Invoke-Step -Name 'fetch_to_inbox' -Exe $python -ArgList $fargs -TimeoutMinutes 15
        if ($fc -ne 0) { Write-Log "fetch_to_inbox failed (code $fc) - continuing." }
        $emArgs = @('-m', 'app.run_daily', '--mode', $Mode, '--no-email')
        if ($RunId) { $emArgs += @('--run-id', $RunId) }
        $em = Invoke-Step -Name 'early-merge' -Exe $python -ArgList $emArgs -TimeoutMinutes 5
        if ($em -ne 0) { Write-Log "early merge failed (code $em) - continuing." }
    } else { Write-Log 'Python not found - skipping fetch_to_inbox and early merge.' }

    # 3. Claude manager -> this mode's scouts in parallel
    $managerCode = 0
    if (@($Scouts).Count -eq 0) {
        Write-Log 'No scouts match the search filters - skipping the agent run.'
    } elseif (-not $claude) {
        Write-Log 'ERROR: claude CLI not found - skipping the agent run.'
        $managerCode = 20
    } else {
        $prompt = New-ManagerPrompt
        $promptFile = Join-Path $LogDir "manager-prompt-$Mode-$RunDate.txt"
        [System.IO.File]::WriteAllText($promptFile, $prompt, $Utf8NoBom)

        # Foreground subagents, so the -p session waits for all scouts before it exits.
        $env:CLAUDE_CODE_DISABLE_BACKGROUND_TASKS = '1'
        $claudeArgs = @(
            '-p',
            '--permission-mode', 'dontAsk',
            '--allowedTools', 'Agent,WebSearch,WebFetch,Read,Glob,Grep,Edit(/data/inbox/**)',
            '--output-format', 'text'
        )
        $managerCode = Invoke-Step -Name 'claude-manager' -Exe $claude -ArgList $claudeArgs `
            -TimeoutMinutes $ManagerTimeoutMinutes -StdinFile $promptFile
        if ($managerCode -ne 0) {
            Write-Log "Manager step failed (claude exit code $managerCode; 124 = timeout)."
            $managerCode = 20
        }
    }

    # Independent check of the expected inbox files
    $bad = 0
    foreach ($s in $Scouts) {
        $st = Test-InboxFile $s.file
        Write-Log "inbox $($s.file): $st"
        if ($st -notlike 'ok*') { $bad++ }
    }

    # 4. Merge into the tracker (+ digest, written by run_daily to data/digests/<mode>-<date>.html)
    $runCode = 0
    if ($python) {
        $rdArgs = @('-m', 'app.run_daily', '--mode', $Mode)
        if (-not $sendEmail) { $rdArgs += '--no-email' }
        if ($RunId) { $rdArgs += @('--run-id', $RunId) }
        $runCode = Invoke-Step -Name 'run_daily' -Exe $python -ArgList $rdArgs -TimeoutMinutes 15
        # 5. Jobs: score the new jobs against the default master CV (skipped when no CV is uploaded)
        if ($Mode -eq 'jobs' -and $RunId -and $runCode -eq 0) {
            $lf = Invoke-Step -Name 'link-fixer' -Exe $python -ArgList @('-m', 'app.joblinks', '--run-id', $RunId) -TimeoutMinutes 25
            if ($lf -ne 0) { Write-Log "link fixing failed (code $lf) - some links may point to job boards." }
            # 6. Free check of EVERY job not already closed (public job APIs + pages): closed ones are tagged and
            #    hidden by default, never deleted. Before fit scoring, so no money is spent on closed postings.
            $pc = Invoke-Step -Name 'posting-check' -Exe $python -ArgList @('-m', 'app.postings', '--active') -TimeoutMinutes 15
            if ($pc -ne 0) { Write-Log "posting check failed (code $pc) - closed tags not updated." }
            $fs = Invoke-Step -Name 'fit-score' -Exe $python -ArgList @('-m', 'app.fitscore', '--run-id', $RunId) -TimeoutMinutes 25
            if ($fs -ne 0) { Write-Log "fit scoring failed (code $fs) - jobs are saved, scores missing." }
            # 7. Windows notification for new strong matches (fit 85+ or a watchlist firm; settings on the Today tab)
            $al = Invoke-Step -Name 'alerts' -Exe $python -ArgList @('-m', 'app.alerts', '--run-id', $RunId) -TimeoutMinutes 3
            if ($al -ne 0) { Write-Log "alerts failed (code $al)." }
            # 8a. Funds that just raised (free RSS): new funds are added to the watchlist before the auto-fill
            $fu = Invoke-Step -Name 'funds' -Exe $python -ArgList @('-m', 'app.funds') -TimeoutMinutes 10
            if ($fu -ne 0) { Write-Log "fund news failed (code $fu)." }
            # 8. Free watchlist auto-fill: tracked jobs' firms, recent rounds, firm pages (only firms with a readable careers system)
            $wf = Invoke-Step -Name 'watchlist-fill' -Exe $python -ArgList @('-m', 'app.watchfill') -TimeoutMinutes 10
            if ($wf -ne 0) { Write-Log "watchlist auto-fill failed (code $wf)." }
        }
    } else {
        Write-Log 'ERROR: Python not found - cannot run app.run_daily.'
        $runCode = 9009
    }

    if ($runCode -ne 0) { $final = $runCode }
    elseif ($managerCode -ne 0) { $final = $managerCode }
    elseif ($bad -gt 0) { $final = 21 }
} catch {
    Write-Log "UNEXPECTED ERROR: $($_.Exception.Message)"
    $final = 1
} finally {
    if ($RunId -and $python) { & $python -m app.runs finish --id $RunId --code $final | Out-Null }
    Remove-Item -LiteralPath $lockFile -Force -ErrorAction SilentlyContinue
    Write-Log "=== Done ($Mode), exit code $final ==="
}
exit $final
