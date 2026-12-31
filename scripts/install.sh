#!/usr/bin/env bash
# scripts/install.sh
# AWS Insights - guided install (Bash).
# Optionally creates a temporary installer user, packages and uploads the Lambda zips,
# deploys shared/cloudformation/setup.yaml, uploads the dashboard pages, and sets up
# how the dashboards are viewed (CloudFront, S3 website, or nothing).
# First release: us-east-1 only.

set -u

REGION="us-east-1"
STACK_NAME="aws-insights"
KEY_PREFIX="aws-insights"
INSTALLER_USER="aws-insights-installer"
INSTALLER_POLICY="AwsInsightsInstallerPolicy"
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT" || exit 1

TEMP_ACTIVE=0
TEMP_CREATED=0
ORIG_AKI_SET=0; ORIG_SAK_SET=0; ORIG_TOK_SET=0
ORIG_AKI=""; ORIG_SAK=""; ORIG_TOK=""
ACCOUNT_ID=""

# ---------- helpers ----------
red()  { printf '\033[31m%s\033[0m\n' "$*"; }
cyan() { printf '\033[36m%s\033[0m\n' "$*"; }
yel()  { printf '\033[33m%s\033[0m\n' "$*"; }
grn()  { printf '\033[32m%s\033[0m\n' "$*"; }

fail() { red "ERROR: $*"; exit 1; }

# ask "prompt" "default"  -> prints the answer
ask() {
  local a
  read -r -p "$1 [$2]: " a
  a="${a#"${a%%[![:space:]]*}"}"
  a="${a%"${a##*[![:space:]]}"}"
  echo "${a:-$2}"
}

# ask_yes_no "prompt" y|n  -> returns 0 for yes, 1 for no
ask_yes_no() {
  local d="$2" hint a
  if [ "$d" = "y" ]; then hint="Y/n"; else hint="y/N"; fi
  while true; do
    read -r -p "$1 [$hint]: " a
    a="$(echo "$a" | tr '[:upper:]' '[:lower:]')"
    case "$a" in
      "") [ "$d" = "y" ] && return 0 || return 1 ;;
      y|yes) return 0 ;;
      n|no) return 1 ;;
      *) echo "Please answer y or n." ;;
    esac
  done
}

tf() { if [ "$1" = "1" ]; then echo "true"; else echo "false"; fi; }

org_slug() {
  local s
  s="$(echo "$1" | tr '[:upper:]' '[:lower:]' | sed -E 's/[^a-z0-9]+/-/g; s/^-+//; s/-+$//')"
  s="$(echo "$s" | cut -c1-20 | sed -E 's/-+$//')"
  [ -z "$s" ] && s="org"
  echo "$s"
}

# Sets N_DASH, N_EXPORT, N_ART from the naming choice.
set_names() {
  if [ "$USE_ORG_PREFIX" = "1" ]; then
    local slug; slug="$(org_slug "$ORG_NAME")"
    N_DASH="${slug}-aws-insights-dashboard"
    N_EXPORT="${slug}-aws-insights-export"
    N_ART="${slug}-aws-insights-artifacts"
    if [ "$WITH_ACCOUNT" = "1" ]; then
      N_DASH="${N_DASH}-${ACCOUNT_ID}"; N_EXPORT="${N_EXPORT}-${ACCOUNT_ID}"; N_ART="${N_ART}-${ACCOUNT_ID}"
    fi
  else
    N_DASH="aws-insights-dashboard-${ACCOUNT_ID}"
    N_EXPORT="aws-insights-export-${ACCOUNT_ID}"
    N_ART="aws-insights-artifacts-${ACCOUNT_ID}"
  fi
}

# Prints 'free' (name available), 'owned' (already in this account) or 'taken' (someone else's).
bucket_state() {
  local out
  if out="$(aws s3api head-bucket --bucket "$1" --region "$REGION" 2>&1)"; then echo owned; return; fi
  if echo "$out" | grep -qE '404|Not Found'; then echo free; else echo taken; fi
}

# Removes the temporary installer user and policy. Safe to run when they do not exist.
# Must run with your own credentials, not the temporary ones.
remove_installer_identity() {
  local policy_arn="arn:aws:iam::${ACCOUNT_ID}:policy/${INSTALLER_POLICY}" keys k
  keys="$(aws iam list-access-keys --user-name "$INSTALLER_USER" --query 'AccessKeyMetadata[].AccessKeyId' --output text 2>/dev/null)" || keys=""
  for k in $keys; do
    aws iam delete-access-key --user-name "$INSTALLER_USER" --access-key-id "$k" >/dev/null 2>&1
  done
  aws iam detach-user-policy --user-name "$INSTALLER_USER" --policy-arn "$policy_arn" >/dev/null 2>&1
  aws iam delete-user --user-name "$INSTALLER_USER" >/dev/null 2>&1
  aws iam delete-policy --policy-arn "$policy_arn" >/dev/null 2>&1
}

exit_temp_user() {
  if [ "$ORIG_AKI_SET" = "1" ]; then export AWS_ACCESS_KEY_ID="$ORIG_AKI"; else unset AWS_ACCESS_KEY_ID; fi
  if [ "$ORIG_SAK_SET" = "1" ]; then export AWS_SECRET_ACCESS_KEY="$ORIG_SAK"; else unset AWS_SECRET_ACCESS_KEY; fi
  if [ "$ORIG_TOK_SET" = "1" ]; then export AWS_SESSION_TOKEN="$ORIG_TOK"; else unset AWS_SESSION_TOKEN; fi
  TEMP_ACTIVE=0
}

# Returns 0 on success, 1 on failure (and cleans up after itself).
enter_temp_user() {
  local policy_arn="arn:aws:iam::${ACCOUNT_ID}:policy/${INSTALLER_POLICY}"
  local src="$REPO_ROOT/shared/iam-policies/installer-policy.json" tmp out keyline aki sak arn i ok
  remove_installer_identity   # clear leftovers from an earlier run

  if [ ! -f "$src" ]; then yel "Missing $src"; return 1; fi
  tmp="$(mktemp)"
  sed "s/ACCOUNT_ID/${ACCOUNT_ID}/g" "$src" > "$tmp"

  TEMP_CREATED=1
  if ! out="$(aws iam create-policy --policy-name "$INSTALLER_POLICY" --policy-document "file://$tmp" 2>&1)"; then
    rm -f "$tmp"; yel "$out"; remove_installer_identity; TEMP_CREATED=0; return 1
  fi
  rm -f "$tmp"
  if ! out="$(aws iam create-user --user-name "$INSTALLER_USER" 2>&1)"; then
    yel "$out"; remove_installer_identity; TEMP_CREATED=0; return 1
  fi
  if ! out="$(aws iam attach-user-policy --user-name "$INSTALLER_USER" --policy-arn "$policy_arn" 2>&1)"; then
    yel "$out"; remove_installer_identity; TEMP_CREATED=0; return 1
  fi
  if ! keyline="$(aws iam create-access-key --user-name "$INSTALLER_USER" --query 'AccessKey.[AccessKeyId,SecretAccessKey]' --output text 2>&1)"; then
    yel "$keyline"; remove_installer_identity; TEMP_CREATED=0; return 1
  fi
  aki="$(echo "$keyline" | awk '{print $1}')"
  sak="$(echo "$keyline" | awk '{print $2}')"

  if [ -n "${AWS_ACCESS_KEY_ID+x}" ];     then ORIG_AKI_SET=1; ORIG_AKI="$AWS_ACCESS_KEY_ID"; fi
  if [ -n "${AWS_SECRET_ACCESS_KEY+x}" ]; then ORIG_SAK_SET=1; ORIG_SAK="$AWS_SECRET_ACCESS_KEY"; fi
  if [ -n "${AWS_SESSION_TOKEN+x}" ];     then ORIG_TOK_SET=1; ORIG_TOK="$AWS_SESSION_TOKEN"; fi
  export AWS_ACCESS_KEY_ID="$aki"
  export AWS_SECRET_ACCESS_KEY="$sak"
  unset AWS_SESSION_TOKEN
  TEMP_ACTIVE=1

  echo "Waiting for the new user to become active..."
  ok=0
  for i in $(seq 1 12); do
    arn="$(aws sts get-caller-identity --query Arn --output text 2>/dev/null)" || arn=""
    case "$arn" in *"user/${INSTALLER_USER}") ok=1; break ;; esac
    sleep 5
  done
  if [ "$ok" != "1" ]; then exit_temp_user; remove_installer_identity; TEMP_CREATED=0; return 1; fi
  sleep 15   # allow the permissions to take effect
  return 0
}

cleanup() {
  local code=$?
  if [ "$TEMP_ACTIVE" = "1" ]; then exit_temp_user; fi
  if [ "$TEMP_CREATED" = "1" ]; then
    echo
    echo "Removing the temporary installer user..."
    remove_installer_identity
  fi
  exit "$code"
}
trap cleanup EXIT
trap 'exit 130' INT TERM

# ---------- 1. Prerequisites ----------
echo; cyan "== Checking prerequisites =="

command -v aws >/dev/null 2>&1 || fail "AWS CLI v2 not found. Install it from https://aws.amazon.com/cli/ and run again."

PY=""
for c in python3 python; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3,9) else 1)' >/dev/null 2>&1; then PY="$c"; break; fi
done
[ -n "$PY" ] || fail "Python 3.9 or later not found. Install it and run again."

ACCOUNT_ID="$(aws sts get-caller-identity --query Account --output text 2>/dev/null)" || ACCOUNT_ID=""
[[ "$ACCOUNT_ID" =~ ^[0-9]{12}$ ]] || fail 'Not logged in to AWS. Run "aws configure" or "aws sso login" and try again.'
echo "AWS account: $ACCOUNT_ID   Region: $REGION"

# ---------- 2. Questions ----------
echo; cyan "== Settings (press Enter to accept the default) =="

org_re='^[A-Za-z0-9 ._&-]+$'
while true; do
  ORG_NAME="$(ask 'Organization name' 'My Organization')"
  if [ "${#ORG_NAME}" -le 60 ] && [[ "$ORG_NAME" =~ $org_re ]]; then break; fi
  echo "Use letters, numbers, spaces and . _ & - only (60 characters maximum)."
done

while true; do
  BUDGET="$(ask 'Monthly AWS budget in US dollars (0 for none)' '0')"
  if [[ "$BUDGET" =~ ^[0-9]+(\.[0-9]+)?$ ]]; then break; fi
  echo "Enter a number, for example 1000."
done

ENABLE_SECURITY=0; ENABLE_COST=0; CREATE_EXPORT=0; IDLE_SCAN=0
if ask_yes_no "Enable the security scan?" y; then ENABLE_SECURITY=1; fi
if ask_yes_no "Enable the cost dashboard?" y; then ENABLE_COST=1; fi
[ "$ENABLE_SECURITY" = "1" ] || [ "$ENABLE_COST" = "1" ] || fail "Enable at least one pillar."

if [ "$ENABLE_COST" = "1" ]; then
  echo "The Data Export can only be created from the payer (billing) account."
  if ask_yes_no "Create the daily cost Data Export automatically?" y; then CREATE_EXPORT=1; fi
  if ask_yes_no "Include idle-resource checks (extra read-only permissions)?" y; then IDLE_SCAN=1; fi
fi

echo
echo "How do you want to view the dashboards?"
echo "  1) CloudFront - HTTPS address, the bucket itself stays private (recommended)"
echo "  2) S3 static website - public bucket, HTTP only"
echo "  3) None - install only; I will arrange access myself"
while true; do
  VIEW_CHOICE="$(ask 'Choose 1, 2 or 3' '1')"
  case "$VIEW_CHOICE" in 1|2|3) break ;; *) echo "Enter 1, 2 or 3." ;; esac
done

if [ "$VIEW_CHOICE" = "2" ]; then
  echo
  red "*** SECURITY WARNING - PUBLIC DASHBOARDS ***"
  echo "This option makes the whole dashboard bucket readable by anyone on the internet"
  echo "who has the address. That includes security findings, your AWS account ID and"
  echo "cost data. The address uses plain HTTP, so traffic is not encrypted."
  echo "Only use it for non-sensitive data or short-lived testing. Option 1 (CloudFront)"
  echo "adds HTTPS and keeps the bucket itself private."
  read -r -p "Type I UNDERSTAND to continue, or press Enter to go back: " confirm
  [ "$confirm" = "I UNDERSTAND" ] || fail "Cancelled. Run the script again and choose option 1 or 3."
  bpa="$(aws s3control get-public-access-block --account-id "$ACCOUNT_ID" --region "$REGION" \
        --query 'PublicAccessBlockConfiguration.[BlockPublicPolicy,RestrictPublicBuckets]' --output text 2>/dev/null)" || bpa=""
  if echo "$bpa" | grep -qi "true"; then
    fail 'Account-level "Block Public Access" is on, so a public website cannot be created. Choose option 1 or 3, or change that account setting first.'
  fi
fi

echo
USE_TEMP_USER=0
if ask_yes_no "Use a temporary installer user with limited permissions? (recommended)" y; then USE_TEMP_USER=1; fi

# Permission check
problems=""
check() {
  local resource="$1" out; shift
  out="$(aws iam simulate-principal-policy --policy-source-arn "$arn" --action-names "$@" --resource-arns "$resource" \
        --query 'EvaluationResults[?EvalDecision!=`allowed`].EvalActionName' --output text 2>/dev/null)" || out="(could-not-be-checked)"
  if [ -n "$out" ]; then problems="$problems $out"; fi
}
arn="$(aws sts get-caller-identity --query Arn --output text)"
case "$arn" in
  *:root) ;;
  *)
    case "$arn" in *:assumed-role/*)
      role="${arn#*:assumed-role/}"
      arn="$(aws iam get-role --role-name "${role%%/*}" --query Role.Arn --output text 2>/dev/null)" ;;
    esac
    if [ "${USE_TEMP_USER:-0}" = "1" ]; then
      check "arn:aws:iam::${ACCOUNT_ID}:user/${INSTALLER_USER}" iam:CreateUser iam:DeleteUser iam:AttachUserPolicy iam:DetachUserPolicy iam:CreateAccessKey iam:ListAccessKeys iam:DeleteAccessKey
      check "arn:aws:iam::${ACCOUNT_ID}:policy/${INSTALLER_POLICY}" iam:CreatePolicy iam:DeletePolicy
    else
      check "*" cloudformation:CreateStack cloudformation:DeleteStack s3:CreateBucket s3:DeleteBucket iam:CreateRole iam:DeleteRole iam:PassRole lambda:CreateFunction events:PutRule
    fi
    if [ -n "$problems" ]; then
      yel "Permission check:$problems"
      ask_yes_no "Continue anyway?" n || fail "Stopped. Nothing was changed."
    fi ;;
esac

echo
echo "Bucket naming:"
echo "  1) Account ID suffix, e.g. aws-insights-dashboard-$ACCOUNT_ID (default)"
echo "  2) Organization prefix, e.g. my-org-aws-insights-dashboard"
USE_ORG_PREFIX=0
[ "$(ask 'Choose 1 or 2' '1')" = "2" ] && USE_ORG_PREFIX=1

# ---------- 3. Bucket names ----------
echo; cyan "== Checking bucket names =="
WITH_ACCOUNT=0
while true; do
  set_names
  problems=""
  for pair in "dashboard:$N_DASH" "export:$N_EXPORT" "artifacts:$N_ART"; do
    kind="${pair%%:*}"; name="${pair#*:}"
    if [ "${#name}" -lt 3 ] || [ "${#name}" -gt 63 ] || ! [[ "$name" =~ ^[a-z0-9][a-z0-9.-]*[a-z0-9]$ ]]; then
      fail "Invalid bucket name: $name"
    fi
    if [ "$kind" = "export" ] && [ "$ENABLE_COST" != "1" ]; then continue; fi
    state="$(bucket_state "$name")"
    if [ "$state" = "taken" ] || { [ "$state" = "owned" ] && [ "$kind" != "artifacts" ]; }; then
      problems="${problems}${problems:+, }${name} (${state})"
    fi
  done
  [ -z "$problems" ] && break
  yel "Not available: $problems"
  if [ "$USE_ORG_PREFIX" = "1" ] && [ "$WITH_ACCOUNT" = "0" ] && ask_yes_no "Add the account ID to the names?" y; then
    WITH_ACCOUNT=1; continue
  fi
  fail "Choose a different organization name or naming option and run again."
done
DASHBOARD_BUCKET="$N_DASH"
ARTIFACTS_BUCKET="$N_ART"
if [ "$ENABLE_COST" = "1" ]; then EXPORT_BUCKET="$N_EXPORT"; else EXPORT_BUCKET="none"; fi

# ---------- 4. Summary and confirmation ----------
case "$VIEW_CHOICE" in
  1) VIEW_TEXT="CloudFront (HTTPS)" ;;
  2) VIEW_TEXT="S3 static website (PUBLIC, HTTP)" ;;
  3) VIEW_TEXT="None" ;;
esac
echo; cyan "== Summary =="
echo "Stack name         : $STACK_NAME"
echo "Region             : $REGION"
echo "Organization       : $ORG_NAME"
echo "Monthly budget     : $BUDGET"
echo "Security scan      : $(tf $ENABLE_SECURITY)"
echo "Cost dashboard     : $(tf $ENABLE_COST)"
echo "Create Data Export : $(tf $CREATE_EXPORT)"
echo "Idle-resource scan : $(tf $IDLE_SCAN)"
echo "Dashboard viewing  : $VIEW_TEXT"
echo "Temporary user     : $(tf $USE_TEMP_USER)"
echo "Dashboard bucket   : $DASHBOARD_BUCKET"
echo "Export bucket      : $EXPORT_BUCKET"
echo "Artifacts bucket   : $ARTIFACTS_BUCKET"
echo
read -r -p "Type 'yes' to start the install: " go
if [ "$go" != "yes" ]; then echo "Cancelled. Nothing was created."; exit 0; fi

# ---------- 5. Temporary installer user ----------
if [ "$USE_TEMP_USER" = "1" ]; then
  echo; cyan "== Temporary installer user =="
  if enter_temp_user; then
    echo "Now running as $INSTALLER_USER (removed automatically at the end)."
  else
    if ask_yes_no "Could not create the temporary user. Continue with your own login instead?" n; then
      echo "Continuing with your own login."
    else
      fail "Stopped. Nothing was deployed."
    fi
  fi
fi

# ---------- 6. Artifacts bucket ----------
echo; cyan "== Artifacts bucket =="
if [ "$(bucket_state "$ARTIFACTS_BUCKET")" = "free" ]; then
  aws s3api create-bucket --bucket "$ARTIFACTS_BUCKET" --region "$REGION" >/dev/null 2>&1 || fail "Could not create bucket $ARTIFACTS_BUCKET."
  aws s3api put-public-access-block --bucket "$ARTIFACTS_BUCKET" --region "$REGION" \
    --public-access-block-configuration BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
  echo "Created $ARTIFACTS_BUCKET"
else
  echo "Using existing $ARTIFACTS_BUCKET"
fi

# HTTPS-only policy on the artifacts bucket
policy="{\"Version\":\"2012-10-17\",\"Statement\":[{\"Sid\":\"DenyInsecureTransport\",\"Effect\":\"Deny\",\"Principal\":\"*\",\"Action\":\"s3:*\",\"Resource\":[\"arn:aws:s3:::${ARTIFACTS_BUCKET}\",\"arn:aws:s3:::${ARTIFACTS_BUCKET}/*\"],\"Condition\":{\"Bool\":{\"aws:SecureTransport\":\"false\"}}}]}"
aws s3api put-bucket-policy --bucket "$ARTIFACTS_BUCKET" --region "$REGION" --policy "$policy" \
  || yel "Could not set the HTTPS-only policy on $ARTIFACTS_BUCKET."

# ---------- 7. Package and upload Lambdas ----------
echo; cyan "== Packaging Lambda functions =="
"$PY" scripts/package_lambdas.py || fail "Packaging failed."

for zip_name in security-lambda.zip cost-lambda.zip; do
  zip_path="$(find "$REPO_ROOT" -type f -name "$zip_name" -print0 2>/dev/null | xargs -0 ls -t 2>/dev/null | head -n 1)"
  if [ -z "$zip_path" ]; then
    if { [ "$zip_name" = "security-lambda.zip" ] && [ "$ENABLE_SECURITY" = "1" ]; } || \
       { [ "$zip_name" = "cost-lambda.zip" ] && [ "$ENABLE_COST" = "1" ]; }; then
      fail "$zip_name not found after packaging."
    fi
    continue
  fi
  aws s3 cp "$zip_path" "s3://$ARTIFACTS_BUCKET/$KEY_PREFIX/$zip_name" --region "$REGION" || fail "Upload of $zip_name failed."
done

# ---------- 8. Deploy the stack ----------
echo; cyan "== Deploying CloudFormation stack =="
if [ "$VIEW_CHOICE" = "1" ]; then CF=1; else CF=0; fi
if [ "$VIEW_CHOICE" = "2" ]; then WEB=1; else WEB=0; fi
if [ "$ENABLE_COST" = "1" ] && [ "$CREATE_EXPORT" = "1" ]; then MAKE_EXPORT=1; else MAKE_EXPORT=0; fi

params=(
  "OrganizationName=$ORG_NAME"
  "MonthlyBudget=$BUDGET"
  "DashboardBucketName=$DASHBOARD_BUCKET"
  "EnableSecurity=$(tf $ENABLE_SECURITY)"
  "EnableCost=$(tf $ENABLE_COST)"
  "ExportBucketName=$EXPORT_BUCKET"
  "CreateExportBucket=$(tf $ENABLE_COST)"
  "CreateCostExport=$(tf $MAKE_EXPORT)"
  "EnableIdleScan=$(tf $IDLE_SCAN)"
  "EnableCloudFront=$(tf $CF)"
  "EnableS3Website=$(tf $WEB)"
  "LambdaCodeBucket=$ARTIFACTS_BUCKET"
  "LambdaCodeKeyPrefix=$KEY_PREFIX"
)

aws cloudformation deploy \
  --template-file shared/cloudformation/setup.yaml \
  --stack-name "$STACK_NAME" \
  --region "$REGION" \
  --capabilities CAPABILITY_NAMED_IAM \
  --s3-bucket "$ARTIFACTS_BUCKET" --s3-prefix cfn \
  --parameter-overrides "${params[@]}" \
  || fail "Stack deployment failed. Check the CloudFormation console, Events tab."

# ---------- 9. Upload dashboard pages ----------
echo; cyan "== Uploading dashboard pages =="
folders=("overview")
[ "$ENABLE_COST" = "1" ] && folders+=("cost/dashboard")
[ "$ENABLE_SECURITY" = "1" ] && folders+=("security/dashboard")
for f in "${folders[@]}"; do
  aws s3 sync "$REPO_ROOT/$f" "s3://$DASHBOARD_BUCKET/" --region "$REGION" || fail "Upload of $f failed."
done

# First run, so the dashboards have data straight away
echo; cyan "== Running the first scan =="
functions=()
[ "$ENABLE_SECURITY" = "1" ] && functions+=("aws-insights-security-lambda")
[ "$ENABLE_COST" = "1" ] && functions+=("aws-insights-cost-lambda")
for fn in "${functions[@]}"; do
  echo "Running $fn (this can take a few minutes)..."
  result="$(aws lambda invoke --function-name "$fn" --region "$REGION" --cli-read-timeout 900 --query FunctionError --output text /dev/null)" || result="failed"
  [ "$result" = "None" ] || yel "$fn did not complete. It will run again on its daily schedule."
done

# ---------- 10. Finish ----------
echo; grn "== Done =="
case "$VIEW_CHOICE" in
  1)
    aws cloudformation describe-stacks --stack-name "$STACK_NAME" --region "$REGION" --query 'Stacks[0].Outputs' --output table
    echo "CloudFront can take 10 to 15 minutes to become reachable the first time."
    echo "Anyone who has the CloudFront address can open the dashboards."
    ;;
  2)
    echo "Public dashboard address (HTTP): http://$DASHBOARD_BUCKET.s3-website-$REGION.amazonaws.com"
    echo "Reminder: anyone with this address can read the dashboard data."
    ;;
  3)
    echo "Dashboard bucket: $DASHBOARD_BUCKET"
    echo "No viewing address was created. Arrange access yourself, or re-run with option 1 or 2."
    ;;
esac
echo "Dashboards refresh daily. Cost figures can take up to 24 hours to appear."