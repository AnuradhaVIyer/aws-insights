# scripts/uninstall.ps1
# AWS Insights - guided uninstall (PowerShell).
# Deletes the CloudFormation stack, then (with confirmation) the buckets the stack keeps,
# the Lambda log groups, and the temporary installer user.
# First release: us-east-1 only.

$ErrorActionPreference = 'Continue'
$Region          = 'us-east-1'
$StackName       = 'aws-insights'
$InstallerUser   = 'aws-insights-installer'
$InstallerPolicy = 'AwsInsightsInstallerPolicy'
$LogGroups       = @('/aws/lambda/aws-insights-security-lambda', '/aws/lambda/aws-insights-cost-lambda')
$RepoRoot        = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

$script:TempActive  = $false
$script:TempCreated = $false
$script:Failed      = $false
$script:OrigEnv     = @{}

# ---------- helpers ----------
function AskYesNo($prompt, [bool]$default) {
    $d = if ($default) { 'Y/n' } else { 'y/N' }
    while ($true) {
        $a = Read-Host "$prompt [$d]"
        if ([string]::IsNullOrWhiteSpace($a)) { return $default }
        if ($a -match '^(y|yes)$') { return $true }
        if ($a -match '^(n|no)$')  { return $false }
        Write-Host 'Please answer y or n.'
    }
}

# Returns 'free' (does not exist), 'owned' (exists in this account) or 'taken' (someone else's).
function Test-Bucket($name) {
    $out = aws s3api head-bucket --bucket $name --region $Region 2>&1
    if ($LASTEXITCODE -eq 0) { return 'owned' }
    if ("$out" -match '404|Not Found') { return 'free' }
    return 'taken'
}

# Removes the temporary installer user and policy. Safe to run when they do not exist.
# Must run with your own credentials, not the temporary ones.
function Remove-InstallerIdentity {
    $policyArn = "arn:aws:iam::${AccountId}:policy/$InstallerPolicy"
    $keys = aws iam list-access-keys --user-name $InstallerUser --query 'AccessKeyMetadata[].AccessKeyId' --output text 2>$null
    if ($LASTEXITCODE -eq 0 -and $keys) {
        foreach ($k in ($keys -split '\s+')) {
            if ($k) { aws iam delete-access-key --user-name $InstallerUser --access-key-id $k *> $null }
        }
    }
    aws iam detach-user-policy --user-name $InstallerUser --policy-arn $policyArn *> $null
    aws iam delete-user --user-name $InstallerUser *> $null
    aws iam delete-policy --policy-arn $policyArn *> $null
}

function Enter-TempUser {
    $policyArn = "arn:aws:iam::${AccountId}:policy/$InstallerPolicy"
    Remove-InstallerIdentity   # clear leftovers from an earlier run

    $path = Join-Path $RepoRoot 'shared/iam-policies/installer-policy.json'
    if (-not (Test-Path $path)) { Write-Host "Missing $path" -ForegroundColor Yellow; return $false }
    $text = (Get-Content -Raw $path).Replace('ACCOUNT_ID', $AccountId)
    $tmp  = Join-Path ([IO.Path]::GetTempPath()) 'aws-insights-installer-policy.json'
    [IO.File]::WriteAllText($tmp, $text)

    $script:TempCreated = $true
    $out = aws iam create-policy --policy-name $InstallerPolicy --policy-document "file://$tmp" 2>&1
    Remove-Item $tmp -Force -ErrorAction SilentlyContinue
    if ($LASTEXITCODE -ne 0) { Write-Host "$out" -ForegroundColor Yellow; Remove-InstallerIdentity; $script:TempCreated = $false; return $false }

    $out = aws iam create-user --user-name $InstallerUser 2>&1
    if ($LASTEXITCODE -ne 0) { Write-Host "$out" -ForegroundColor Yellow; Remove-InstallerIdentity; $script:TempCreated = $false; return $false }

    $out = aws iam attach-user-policy --user-name $InstallerUser --policy-arn $policyArn 2>&1
    if ($LASTEXITCODE -ne 0) { Write-Host "$out" -ForegroundColor Yellow; Remove-InstallerIdentity; $script:TempCreated = $false; return $false }

    $keyJson = aws iam create-access-key --user-name $InstallerUser --output json 2>&1
    if ($LASTEXITCODE -ne 0) { Write-Host "$keyJson" -ForegroundColor Yellow; Remove-InstallerIdentity; $script:TempCreated = $false; return $false }
    $key = $keyJson | ConvertFrom-Json

    foreach ($n in 'AWS_ACCESS_KEY_ID','AWS_SECRET_ACCESS_KEY','AWS_SESSION_TOKEN') {
        $script:OrigEnv[$n] = [Environment]::GetEnvironmentVariable($n, 'Process')
    }
    $env:AWS_ACCESS_KEY_ID     = $key.AccessKey.AccessKeyId
    $env:AWS_SECRET_ACCESS_KEY = $key.AccessKey.SecretAccessKey
    Remove-Item Env:\AWS_SESSION_TOKEN -ErrorAction SilentlyContinue
    $script:TempActive = $true

    Write-Host 'Waiting for the new user to become active...'
    $ok = $false
    for ($i = 0; $i -lt 12; $i++) {
        $arn = aws sts get-caller-identity --query Arn --output text 2>$null
        if ($LASTEXITCODE -eq 0 -and "$arn" -like "*user/$InstallerUser") { $ok = $true; break }
        Start-Sleep -Seconds 5
    }
    if (-not $ok) { Exit-TempUser; Remove-InstallerIdentity; $script:TempCreated = $false; return $false }
    Start-Sleep -Seconds 15   # allow the permissions to take effect
    return $true
}

function Exit-TempUser {
    foreach ($n in 'AWS_ACCESS_KEY_ID','AWS_SECRET_ACCESS_KEY','AWS_SESSION_TOKEN') {
        if ($null -ne $script:OrigEnv[$n]) { [Environment]::SetEnvironmentVariable($n, $script:OrigEnv[$n], 'Process') }
        else { Remove-Item "Env:\$n" -ErrorAction SilentlyContinue }
    }
    $script:TempActive = $false
}

# ---------- main ----------
try {

    # 1. Prerequisites
    Write-Host "`n== Checking prerequisites ==" -ForegroundColor Cyan
    aws --version *> $null
    if ($LASTEXITCODE -ne 0) { throw 'AWS CLI v2 not found. Install it from https://aws.amazon.com/cli/ and run again.' }

    $AccountId = (aws sts get-caller-identity --query Account --output text 2>$null)
    if ($LASTEXITCODE -ne 0 -or $AccountId -notmatch '^\d{12}$') { throw 'Not logged in to AWS. Run "aws configure" or "aws sso login" and try again.' }
    Write-Host "AWS account: $AccountId   Region: $Region"

    # 2. Find what was installed
    Write-Host "`n== Looking for the installed stack ==" -ForegroundColor Cyan
        $stackError = aws cloudformation describe-stacks --stack-name $StackName --region $Region 2>&1
    if ($LASTEXITCODE -ne 0 -and "$stackError" -notmatch 'does not exist') { throw "Could not read the stack: $stackError" }
    $StackExists = $false
    $stackParams = @{}
    $json = aws cloudformation describe-stacks --stack-name $StackName --region $Region --query 'Stacks[0].Parameters' --output json 2>$null
    if ($LASTEXITCODE -eq 0 -and $json) {
        $StackExists = $true
        foreach ($p in ($json | ConvertFrom-Json)) { $stackParams[$p.ParameterKey] = $p.ParameterValue }
        Write-Host "Found stack '$StackName'."
    } else {
        Write-Host "Stack '$StackName' was not found." -ForegroundColor Yellow
    }

    $Candidates = @()
    if ($StackExists) {
        $Candidates += @{ Kind = 'dashboard'; Label = 'Dashboard'; Name = $stackParams['DashboardBucketName'] }
        if ($stackParams['EnableCost'] -eq 'true' -and $stackParams['CreateExportBucket'] -eq 'true') {
            $Candidates += @{ Kind = 'export'; Label = 'Export'; Name = $stackParams['ExportBucketName'] }
        } elseif ($stackParams['EnableCost'] -eq 'true') {
            Write-Host "Export bucket $($stackParams['ExportBucketName']) was not created by this stack, so it will not be touched."
        }
        $Candidates += @{ Kind = 'artifacts'; Label = 'Artifacts'; Name = $stackParams['LambdaCodeBucket'] }
    } else {
        Write-Host 'Enter the bucket names to remove, or press Enter to skip each one.'
        foreach ($k in @(@('dashboard','Dashboard'), @('export','Export'), @('artifacts','Artifacts'))) {
            $n = (Read-Host "$($k[1]) bucket name").Trim()
            if ($n) { $Candidates += @{ Kind = $k[0]; Label = $k[1]; Name = $n } }
        }
    }

    # 3. Questions
    Write-Host "`n== What to remove ==" -ForegroundColor Cyan
    $BucketsToDelete = @()
    $BucketsKept     = @()
    foreach ($b in $Candidates) {
        if (-not $b.Name -or $b.Name -eq 'none') { continue }
        if ((Test-Bucket $b.Name) -ne 'owned') {
            Write-Host "$($b.Label) bucket $($b.Name) was not found in this account. Skipping."
            continue
        }
        if ($b.Kind -eq 'artifacts') {
            if ($b.Name -notlike '*aws-insights-*') {
                Write-Host "Artifacts bucket $($b.Name) does not look like one made by the installer. Leaving it untouched."
                continue
            }
            if (AskYesNo "Delete the artifacts bucket $($b.Name)? It holds only Lambda code and templates." $true) { $BucketsToDelete += $b.Name }
            else { $BucketsKept += $b.Name }
        } else {
            Write-Host "$($b.Label) bucket $($b.Name) holds your data and is kept when the stack is deleted." -ForegroundColor Yellow
            if (AskYesNo "Delete $($b.Name) and ALL of its contents? This cannot be undone." $false) {
                if ((Read-Host 'Type the bucket name to confirm, or press Enter to keep it') -ceq $b.Name) { $BucketsToDelete += $b.Name }
                else { Write-Host 'Name did not match. The bucket will be kept.'; $BucketsKept += $b.Name }
            } else { $BucketsKept += $b.Name }
        }
    }

    $DeleteLogs = AskYesNo 'Delete the Lambda log groups?' $true
    $UseTempUser = AskYesNo 'Use a temporary installer user with limited permissions? (recommended)' $true

        # Permission check
    $arn = aws sts get-caller-identity --query Arn --output text
    if ($arn -notlike '*:root') {
        if ($arn -match ':assumed-role/([^/]+)/') { $arn = aws iam get-role --role-name $Matches[1] --query Role.Arn --output text 2>$null }
        if ($UseTempUser) {
            $checks = @(
                @{ Actions = @('iam:CreateUser','iam:DeleteUser','iam:AttachUserPolicy','iam:DetachUserPolicy','iam:CreateAccessKey','iam:ListAccessKeys','iam:DeleteAccessKey'); Resource = "arn:aws:iam::${AccountId}:user/$InstallerUser" },
                @{ Actions = @('iam:CreatePolicy','iam:DeletePolicy'); Resource = "arn:aws:iam::${AccountId}:policy/$InstallerPolicy" })
        } else {
            $checks = @(@{ Actions = @('cloudformation:CreateStack','cloudformation:DeleteStack','s3:CreateBucket','s3:DeleteBucket','iam:CreateRole','iam:DeleteRole','iam:PassRole','lambda:CreateFunction','events:PutRule'); Resource = '*' })
        }
        $problems = @()
        foreach ($c in $checks) {
            $names = $c.Actions
            $denied = aws iam simulate-principal-policy --policy-source-arn "$arn" --action-names $names --resource-arns $c.Resource --query "EvaluationResults[?EvalDecision!='allowed'].EvalActionName" --output text 2>$null
            if ($LASTEXITCODE -ne 0) { $problems += '(could not be checked)'; break }
            if ($denied) { $problems += $denied }
        }
        if ($problems) {
            Write-Host "Permission check: $($problems -join ' ')" -ForegroundColor Yellow
            if (-not (AskYesNo 'Continue anyway?' $false)) { throw 'Stopped. Nothing was changed.' }
        }
    }

    # 4. Summary and confirmation
    Write-Host "`n== Summary ==" -ForegroundColor Cyan
    Write-Host ("Delete stack        : " + $(if ($StackExists) { $StackName } else { 'none found' }))
    Write-Host ("Delete buckets      : " + $(if ($BucketsToDelete.Count) { $BucketsToDelete -join ', ' } else { 'none' }))
    Write-Host ("Keep buckets        : " + $(if ($BucketsKept.Count) { $BucketsKept -join ', ' } else { 'none' }))
    Write-Host "Delete log groups   : $DeleteLogs"
    Write-Host "Temporary user      : $UseTempUser"
    if (-not $StackExists -and $BucketsToDelete.Count -eq 0 -and -not $DeleteLogs) { Write-Host 'Nothing to do.'; return }
    if ((Read-Host "`nType 'yes' to start the uninstall") -ne 'yes') { Write-Host 'Cancelled. Nothing was deleted.'; return }

    # 5. Temporary installer user
    if ($UseTempUser) {
        Write-Host "`n== Temporary installer user ==" -ForegroundColor Cyan
        if (-not (Enter-TempUser)) {
            if (AskYesNo 'Could not create the temporary user. Continue with your own login instead?' $false) {
                Write-Host 'Continuing with your own login.'
            } else {
                throw 'Stopped. Nothing was deleted.'
            }
        } else {
            Write-Host "Now running as $InstallerUser (removed automatically at the end)."
        }
    }

    # 6. Delete the stack
    if ($StackExists) {
        Write-Host "`n== Deleting stack '$StackName' ==" -ForegroundColor Cyan
        Write-Host 'This can take up to 15 minutes if CloudFront is included.'
        aws cloudformation delete-stack --stack-name $StackName --region $Region
        if ($LASTEXITCODE -ne 0) { throw 'Could not start the stack deletion.' }
        aws cloudformation wait stack-delete-complete --stack-name $StackName --region $Region
        if ($LASTEXITCODE -ne 0) { throw 'Stack deletion did not finish. Check the CloudFormation console, Events tab. No buckets were deleted.' }
        Write-Host 'Stack deleted.'
    }

    # 7. Delete buckets
    foreach ($name in $BucketsToDelete) {
        Write-Host "`n== Deleting bucket $name ==" -ForegroundColor Cyan
        aws s3 rb "s3://$name" --force --region $Region
        if ($LASTEXITCODE -ne 0) { Write-Host "Could not delete $name. Empty it and delete it from the S3 console." -ForegroundColor Yellow }
        else { Write-Host "Deleted $name." }
    }

    # 8. Delete log groups
    if ($DeleteLogs) {
        Write-Host "`n== Deleting log groups ==" -ForegroundColor Cyan
        foreach ($g in $LogGroups) {
            aws logs delete-log-group --log-group-name $g --region $Region *> $null
            if ($LASTEXITCODE -eq 0) { Write-Host "Deleted $g" } else { Write-Host "$g not found or already removed." }
        }
    }

    Write-Host "`n== Done ==" -ForegroundColor Green
    if ($BucketsKept.Count) { Write-Host ('Kept buckets: ' + ($BucketsKept -join ', ')) }
    Write-Host 'Note: a Data Export created by the installer is removed with the stack. One created manually is not removed.'

}
catch {
    Write-Host "`nERROR: $_" -ForegroundColor Red
    $script:Failed = $true
}
finally {
    if ($script:TempActive) { Exit-TempUser }
    if ($script:TempCreated) {
        Write-Host "`nRemoving the temporary installer user..."
        Remove-InstallerIdentity
    }
}
if ($script:Failed) { exit 1 }