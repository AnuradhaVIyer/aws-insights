# scripts/install.ps1
# AWS Insights - guided install (PowerShell).
# Optionally creates a temporary installer user, packages and uploads the Lambda zips,
# deploys shared/cloudformation/setup.yaml, uploads the dashboard pages, and sets up
# how the dashboards are viewed (CloudFront, S3 website, or nothing).
# First release: us-east-1 only.

$ErrorActionPreference = 'Continue'
$Region          = 'us-east-1'
$StackName       = 'aws-insights'
$KeyPrefix       = 'aws-insights'
$InstallerUser   = 'aws-insights-installer'
$InstallerPolicy = 'AwsInsightsInstallerPolicy'
$RepoRoot        = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

$script:TempActive  = $false
$script:TempCreated = $false
$script:Failed      = $false
$script:OrigEnv     = @{}

# ---------- helpers ----------
function Ask($prompt, $default) {
    $a = Read-Host "$prompt [$default]"
    if ([string]::IsNullOrWhiteSpace($a)) { return $default }
    return $a.Trim()
}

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

function TF($v) { if ($v) { 'true' } else { 'false' } }

function Get-OrgSlug($name) {
    $s = $name.ToLower() -replace '[^a-z0-9]+', '-'
    $s = $s.Trim('-')
    if ($s.Length -gt 20) { $s = $s.Substring(0, 20).Trim('-') }
    if ([string]::IsNullOrEmpty($s)) { $s = 'org' }
    return $s
}

function Get-Names($orgPrefix, $withAccount) {
    if ($orgPrefix) {
        $slug = Get-OrgSlug $OrgName
        $n = @{
            dashboard = "$slug-aws-insights-dashboard"
            export    = "$slug-aws-insights-export"
            artifacts = "$slug-aws-insights-artifacts"
        }
        if ($withAccount) { foreach ($k in @($n.Keys)) { $n[$k] = "$($n[$k])-$AccountId" } }
    } else {
        $n = @{
            dashboard = "aws-insights-dashboard-$AccountId"
            export    = "aws-insights-export-$AccountId"
            artifacts = "aws-insights-artifacts-$AccountId"
        }
    }
    return $n
}

# Returns 'free' (name available), 'owned' (already in this account) or 'taken' (someone else's).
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

    $pyVersion = (python --version 2>&1) -join ' '
    if ($pyVersion -notmatch 'Python (\d+)\.(\d+)') { throw 'Python not found. Install Python 3.9 or later and run again.' }
    if ([int]$Matches[1] -lt 3 -or ([int]$Matches[1] -eq 3 -and [int]$Matches[2] -lt 9)) { throw "Python 3.9 or later is required (found $pyVersion)." }

    $AccountId = (aws sts get-caller-identity --query Account --output text 2>$null)
    if ($LASTEXITCODE -ne 0 -or $AccountId -notmatch '^\d{12}$') { throw 'Not logged in to AWS. Run "aws configure" or "aws sso login" and try again.' }
    Write-Host "AWS account: $AccountId   Region: $Region"

    # 2. Questions
    Write-Host "`n== Settings (press Enter to accept the default) ==" -ForegroundColor Cyan

    while ($true) {
        $OrgName = Ask 'Organization name' 'My Organization'
        if ($OrgName.Length -le 60 -and $OrgName -match '^[A-Za-z0-9 ._&-]+$') { break }
        Write-Host 'Use letters, numbers, spaces and . _ & - only (60 characters maximum).'
    }

    while ($true) {
        $Budget = Ask 'Monthly AWS budget in US dollars (0 for none)' '0'
        if ($Budget -match '^\d+(\.\d+)?$') { break }
        Write-Host 'Enter a number, for example 1000.'
    }

    $EnableSecurity = AskYesNo 'Enable the security scan?' $true
    $EnableCost     = AskYesNo 'Enable the cost dashboard?' $true
    if (-not ($EnableSecurity -or $EnableCost)) { throw 'Enable at least one pillar.' }

    $CreateExport = $false
    $IdleScan     = $false
    if ($EnableCost) {
        Write-Host 'The Data Export can only be created from the payer (billing) account.'
        $CreateExport = AskYesNo 'Create the daily cost Data Export automatically?' $true
        $IdleScan     = AskYesNo 'Include idle-resource checks (extra read-only permissions)?' $true
    }

    Write-Host "`nHow do you want to view the dashboards?"
    Write-Host '  1) CloudFront - HTTPS address, the bucket itself stays private (recommended)'
    Write-Host '  2) S3 static website - public bucket, HTTP only'
    Write-Host '  3) None - install only; I will arrange access myself'
    while ($true) {
        $ViewChoice = Ask 'Choose 1, 2 or 3' '1'
        if ($ViewChoice -match '^[123]$') { $ViewChoice = [int]$ViewChoice; break }
        Write-Host 'Enter 1, 2 or 3.'
    }

    if ($ViewChoice -eq 2) {
        Write-Host "`n*** SECURITY WARNING - PUBLIC DASHBOARDS ***" -ForegroundColor Red
        Write-Host 'This option makes the whole dashboard bucket readable by anyone on the internet'
        Write-Host 'who has the address. That includes security findings, your AWS account ID and'
        Write-Host 'cost data. The address uses plain HTTP, so traffic is not encrypted.'
        Write-Host 'Only use it for non-sensitive data or short-lived testing. Option 1 (CloudFront)'
        Write-Host 'adds HTTPS and keeps the bucket itself private.'
        if ((Read-Host "Type I UNDERSTAND to continue, or press Enter to go back") -cne 'I UNDERSTAND') {
            throw 'Cancelled. Run the script again and choose option 1 or 3.'
        }
        $bpa = aws s3control get-public-access-block --account-id $AccountId --region $Region `
            --query 'PublicAccessBlockConfiguration.[BlockPublicPolicy,RestrictPublicBuckets]' --output text 2>$null
        if ($LASTEXITCODE -eq 0 -and "$bpa" -match 'True') {
            throw 'Account-level "Block Public Access" is on, so a public website cannot be created. Choose option 1 or 3, or change that account setting first.'
        }
    }

    $UseTempUser = AskYesNo "`nUse a temporary installer user with limited permissions? (recommended)" $true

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

    Write-Host "`nBucket naming:"
    Write-Host "  1) Account ID suffix, e.g. aws-insights-dashboard-$AccountId (default)"
    Write-Host '  2) Organization prefix, e.g. my-org-aws-insights-dashboard'
    $UseOrgPrefix = ((Ask 'Choose 1 or 2' '1') -eq '2')

    # 3. Bucket names
    Write-Host "`n== Checking bucket names ==" -ForegroundColor Cyan
    $withAccount = $false
    while ($true) {
        $Names = Get-Names $UseOrgPrefix $withAccount
        $problems = @()
        foreach ($k in 'dashboard','export','artifacts') {
            $name = $Names[$k]
            if ($name.Length -lt 3 -or $name.Length -gt 63 -or $name -notmatch '^[a-z0-9][a-z0-9.-]*[a-z0-9]$') { throw "Invalid bucket name: $name" }
            if ($k -eq 'export' -and -not $EnableCost) { continue }
            $state = Test-Bucket $name
            if ($state -eq 'taken' -or ($state -eq 'owned' -and $k -ne 'artifacts')) { $problems += "$name ($state)" }
        }
        if ($problems.Count -eq 0) { break }
        Write-Host ('Not available: ' + ($problems -join ', ')) -ForegroundColor Yellow
        if ($UseOrgPrefix -and -not $withAccount -and (AskYesNo 'Add the account ID to the names?' $true)) { $withAccount = $true; continue }
        throw 'Choose a different organization name or naming option and run again.'
    }
    $DashboardBucket = $Names.dashboard
    $ExportBucket    = if ($EnableCost) { $Names.export } else { 'none' }
    $ArtifactsBucket = $Names.artifacts

    # 4. Summary and confirmation
    $viewText = @{ 1 = 'CloudFront (HTTPS)'; 2 = 'S3 static website (PUBLIC, HTTP)'; 3 = 'None' }[$ViewChoice]
    Write-Host "`n== Summary ==" -ForegroundColor Cyan
    Write-Host "Stack name         : $StackName"
    Write-Host "Region             : $Region"
    Write-Host "Organization       : $OrgName"
    Write-Host "Monthly budget     : $Budget"
    Write-Host "Security scan      : $EnableSecurity"
    Write-Host "Cost dashboard     : $EnableCost"
    Write-Host "Create Data Export : $CreateExport"
    Write-Host "Idle-resource scan : $IdleScan"
    Write-Host "Dashboard viewing  : $viewText"
    Write-Host "Temporary user     : $UseTempUser"
    Write-Host "Dashboard bucket   : $DashboardBucket"
    Write-Host "Export bucket      : $ExportBucket"
    Write-Host "Artifacts bucket   : $ArtifactsBucket"
    if ((Read-Host "`nType 'yes' to start the install") -ne 'yes') { Write-Host 'Cancelled. Nothing was created.'; return }

    # 5. Temporary installer user
    if ($UseTempUser) {
        Write-Host "`n== Temporary installer user ==" -ForegroundColor Cyan
        if (-not (Enter-TempUser)) {
            if (AskYesNo 'Could not create the temporary user. Continue with your own login instead?' $false) {
                Write-Host 'Continuing with your own login.'
            } else {
                throw 'Stopped. Nothing was deployed.'
            }
        } else {
            Write-Host "Now running as $InstallerUser (removed automatically at the end)."
        }
    }

    # 6. Artifacts bucket
    Write-Host "`n== Artifacts bucket ==" -ForegroundColor Cyan
    if ((Test-Bucket $ArtifactsBucket) -eq 'free') {
        aws s3api create-bucket --bucket $ArtifactsBucket --region $Region *> $null
        if ($LASTEXITCODE -ne 0) { throw "Could not create bucket $ArtifactsBucket." }
        aws s3api put-public-access-block --bucket $ArtifactsBucket --region $Region `
            --public-access-block-configuration BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
        Write-Host "Created $ArtifactsBucket"
    } else {
        Write-Host "Using existing $ArtifactsBucket"
    }

    # HTTPS-only policy on the artifacts bucket
    $policy = @"
{"Version":"2012-10-17","Statement":[{"Sid":"DenyInsecureTransport","Effect":"Deny","Principal":"*","Action":"s3:*",
"Resource":["arn:aws:s3:::$ArtifactsBucket","arn:aws:s3:::$ArtifactsBucket/*"],"Condition":{"Bool":{"aws:SecureTransport":"false"}}}]}
"@
    $policyFile = Join-Path ([IO.Path]::GetTempPath()) 'aws-insights-https.json'
    [IO.File]::WriteAllText($policyFile, $policy)
    aws s3api put-bucket-policy --bucket $ArtifactsBucket --region $Region --policy "file://$policyFile"
    if ($LASTEXITCODE -ne 0) { Write-Host "Could not set the HTTPS-only policy on $ArtifactsBucket." -ForegroundColor Yellow }
    Remove-Item $policyFile -Force -ErrorAction SilentlyContinue

    # 7. Package and upload Lambdas
    Write-Host "`n== Packaging Lambda functions ==" -ForegroundColor Cyan
    python scripts/package_lambdas.py
    if ($LASTEXITCODE -ne 0) { throw 'Packaging failed.' }

    foreach ($zipName in 'security-lambda.zip','cost-lambda.zip') {
        $zip = Get-ChildItem -Path $RepoRoot -Recurse -Filter $zipName -File -ErrorAction SilentlyContinue |
               Sort-Object LastWriteTime -Descending | Select-Object -First 1
        if (-not $zip) {
            if (($zipName -like 'security*' -and $EnableSecurity) -or ($zipName -like 'cost*' -and $EnableCost)) { throw "$zipName not found after packaging." }
            continue
        }
        aws s3 cp $zip.FullName "s3://$ArtifactsBucket/$KeyPrefix/$zipName" --region $Region
        if ($LASTEXITCODE -ne 0) { throw "Upload of $zipName failed." }
    }

    # 8. Deploy the stack
    Write-Host "`n== Deploying CloudFormation stack ==" -ForegroundColor Cyan
    $params = @(
        "OrganizationName=$OrgName",
        "MonthlyBudget=$Budget",
        "DashboardBucketName=$DashboardBucket",
        "EnableSecurity=$(TF $EnableSecurity)",
        "EnableCost=$(TF $EnableCost)",
        "ExportBucketName=$ExportBucket",
        "CreateExportBucket=$(TF $EnableCost)",
        "CreateCostExport=$(TF ($EnableCost -and $CreateExport))",
        "EnableIdleScan=$(TF $IdleScan)",
        "EnableCloudFront=$(TF ($ViewChoice -eq 1))",
        "EnableS3Website=$(TF ($ViewChoice -eq 2))",
        "LambdaCodeBucket=$ArtifactsBucket",
        "LambdaCodeKeyPrefix=$KeyPrefix"
    )

    aws cloudformation deploy `
        --template-file shared/cloudformation/setup.yaml `
        --stack-name $StackName `
        --region $Region `
        --capabilities CAPABILITY_NAMED_IAM `
        --s3-bucket $ArtifactsBucket --s3-prefix cfn `
        --parameter-overrides @params
    if ($LASTEXITCODE -ne 0) { throw 'Stack deployment failed. Check the CloudFormation console, Events tab.' }

    # 9. Upload dashboard pages
    Write-Host "`n== Uploading dashboard pages ==" -ForegroundColor Cyan
    $folders = @('overview')
    if ($EnableCost)     { $folders += 'cost/dashboard' }
    if ($EnableSecurity) { $folders += 'security/dashboard' }
    foreach ($f in $folders) {
        aws s3 sync (Join-Path $RepoRoot $f) "s3://$DashboardBucket/" --region $Region
        if ($LASTEXITCODE -ne 0) { throw "Upload of $f failed." }
    }

    # First run, so the dashboards have data straight away
    Write-Host "`n== Running the first scan ==" -ForegroundColor Cyan
    $functions = @()
    if ($EnableSecurity) { $functions += 'aws-insights-security-lambda' }
    if ($EnableCost)     { $functions += 'aws-insights-cost-lambda' }
    foreach ($fn in $functions) {
        Write-Host "Running $fn (this can take a few minutes)..."
        $outFile = Join-Path ([IO.Path]::GetTempPath()) "$fn.json"
        $result = aws lambda invoke --function-name $fn --region $Region --cli-read-timeout 900 --query FunctionError --output text $outFile
        if ($LASTEXITCODE -ne 0 -or "$result" -ne 'None') {
            Write-Host "$fn did not complete. It will run again on its daily schedule." -ForegroundColor Yellow
        }
        Remove-Item $outFile -Force -ErrorAction SilentlyContinue
    }

    # 10. Finish
    Write-Host "`n== Done ==" -ForegroundColor Green
    switch ($ViewChoice) {
        1 {
            aws cloudformation describe-stacks --stack-name $StackName --region $Region --query 'Stacks[0].Outputs' --output table
            Write-Host 'CloudFront can take 10 to 15 minutes to become reachable the first time.'
            Write-Host 'Anyone who has the CloudFront address can open the dashboards.'
        }
        2 {
            Write-Host "Public dashboard address (HTTP): http://$DashboardBucket.s3-website-$Region.amazonaws.com"
            Write-Host 'Reminder: anyone with this address can read the dashboard data.'
        }
        3 {
            Write-Host "Dashboard bucket: $DashboardBucket"
            Write-Host 'No viewing address was created. Arrange access yourself, or re-run with option 1 or 2.'
        }
    }
    Write-Host 'Dashboards refresh daily. Cost figures can take up to 24 hours to appear.'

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