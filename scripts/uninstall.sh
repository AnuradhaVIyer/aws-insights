#!/usr/bin/env bash
# scripts/uninstall.sh
# AWS Insights - guided uninstall (Bash).
# Deletes the CloudFormation stack, then (with confirmation) the buckets the stack keeps,
# the Lambda log groups, and the temporary installer user.
# First release: us-east-1 only.

set -u

REGION="us-east-1"
STACK_NAME="aws-insights"
INSTALLER_USER="aws-insights-installer"
INSTALLER_POLICY="AwsInsightsInstallerPolicy"
LOG_GROUPS=("/aws/lambda/aws-insights-security-lambda" "/aws/lambda/aws-insights-cost-lambda")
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

# Prints 'free' (does not exist), 'owned' (exists in this account) or 'taken' (someone else's).
bucket_state() {
  local out
  if out="$(aws s3api head-bucket --bucket "$1" --region "$REGION" 2>&1)"; then echo owned; return; fi
  if echo "$out" | grep -qE '404|Not Found'; then echo free; else echo taken; fi
}

# Reads one stack parameter value from the saved list.
get_param() {
  echo "$STACK_PARAMS" | awk -F'\t' -v k="$1" '$1==k {print $2; exit}'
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

ACCOUNT_ID="$(aws sts get-caller-identity --query Account --output text 2>/dev/null)" || ACCOUNT_ID=""
[[ "$ACCOUNT_ID" =~ ^[0-9]{12}$ ]] || fail 'Not logged in to AWS. Run "aws configure" or "aws sso login" and try again.'
echo "AWS account: $ACCOUNT_ID   Region: $REGION"

# ---------- 2. Find what was installed ----------
echo; cyan "== Looking for the installed stack =="
if ! stack_error="$(aws cloudformation describe-stacks --stack-name "$STACK_NAME" --region "$REGION" 2>&1 >/dev/null)"; then
  case "$stack_error" in
    *"does not exist"*) ;;
    *) fail "Could not read the stack: $stack_error" ;;
  esac
fi
STACK_EXISTS=0
STACK_PARAMS=""
if STACK_PARAMS="$(aws cloudformation describe-stacks --stack-name "$STACK_NAME" --region "$REGION" \
      --query 'Stacks[0].Parameters[].[ParameterKey,ParameterValue]' --output text 2>/dev/null)" && [ -n "$STACK_PARAMS" ]; then
  STACK_EXISTS=1
  echo "Found stack '$STACK_NAME'."
else
  STACK_PARAMS=""
  yel "Stack '$STACK_NAME' was not found."
fi

CAND_KIND=(); CAND_LABEL=(); CAND_NAME=()
add_candidate() { CAND_KIND+=("$1"); CAND_LABEL+=("$2"); CAND_NAME+=("$3"); }

if [ "$STACK_EXISTS" = "1" ]; then
  add_candidate dashboard Dashboard "$(get_param DashboardBucketName)"
  if [ "$(get_param EnableCost)" = "true" ] && [ "$(get_param CreateExportBucket)" = "true" ]; then
    add_candidate export Export "$(get_param ExportBucketName)"
  elif [ "$(get_param EnableCost)" = "true" ]; then
    echo "Export bucket $(get_param ExportBucketName) was not created by this stack, so it will not be touched."
  fi
  add_candidate artifacts Artifacts "$(get_param LambdaCodeBucket)"
else
  echo "Enter the bucket names to remove, or press Enter to skip each one."
  for pair in "dashboard:Dashboard" "export:Export" "artifacts:Artifacts"; do
    read -r -p "${pair#*:} bucket name: " n
    n="$(echo "$n" | tr -d '[:space:]')"
    [ -n "$n" ] && add_candidate "${pair%%:*}" "${pair#*:}" "$n"
  done
fi

# ---------- 3. Questions ----------
echo; cyan "== What to remove =="
BUCKETS_DELETE=(); BUCKETS_KEPT=()
for i in "${!CAND_NAME[@]}"; do
  kind="${CAND_KIND[$i]}"; label="${CAND_LABEL[$i]}"; name="${CAND_NAME[$i]}"
  [ -z "$name" ] || [ "$name" = "none" ] && continue
  if [ "$(bucket_state "$name")" != "owned" ]; then
    echo "$label bucket $name was not found in this account. Skipping."
    continue
  fi
  if [ "$kind" = "artifacts" ]; then
    case "$name" in
      *aws-insights-*) ;;
      *) echo "Artifacts bucket $name does not look like one made by the installer. Leaving it untouched."; continue ;;
    esac
    if ask_yes_no "Delete the artifacts bucket $name? It holds only Lambda code and templates." y; then
      BUCKETS_DELETE+=("$name")
    else
      BUCKETS_KEPT+=("$name")
    fi
  else
    yel "$label bucket $name holds your data and is kept when the stack is deleted."
    if ask_yes_no "Delete $name and ALL of its contents? This cannot be undone." n; then
      read -r -p "Type the bucket name to confirm, or press Enter to keep it: " typed
      if [ "$typed" = "$name" ]; then BUCKETS_DELETE+=("$name")
      else echo "Name did not match. The bucket will be kept."; BUCKETS_KEPT+=("$name"); fi
    else
      BUCKETS_KEPT+=("$name")
    fi
  fi
done

DELETE_LOGS=0
ask_yes_no "Delete the Lambda log groups?" y && DELETE_LOGS=1
USE_TEMP_USER=0
ask_yes_no "Use a temporary installer user with limited permissions? (recommended)" y && USE_TEMP_USER=1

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

join_by_comma() { local out="" x; for x in "$@"; do out="${out}${out:+, }${x}"; done; echo "${out:-none}"; }

# ---------- 4. Summary and confirmation ----------
echo; cyan "== Summary =="
if [ "$STACK_EXISTS" = "1" ]; then echo "Delete stack        : $STACK_NAME"; else echo "Delete stack        : none found"; fi
echo "Delete buckets      : $(join_by_comma "${BUCKETS_DELETE[@]+"${BUCKETS_DELETE[@]}"}")"
echo "Keep buckets        : $(join_by_comma "${BUCKETS_KEPT[@]+"${BUCKETS_KEPT[@]}"}")"
if [ "$DELETE_LOGS" = "1" ]; then echo "Delete log groups   : true"; else echo "Delete log groups   : false"; fi
if [ "$USE_TEMP_USER" = "1" ]; then echo "Temporary user      : true"; else echo "Temporary user      : false"; fi

if [ "$STACK_EXISTS" = "0" ] && [ "${#BUCKETS_DELETE[@]}" -eq 0 ] && [ "$DELETE_LOGS" = "0" ]; then
  echo "Nothing to do."; exit 0
fi
echo
read -r -p "Type 'yes' to start the uninstall: " go
if [ "$go" != "yes" ]; then echo "Cancelled. Nothing was deleted."; exit 0; fi

# ---------- 5. Temporary installer user ----------
if [ "$USE_TEMP_USER" = "1" ]; then
  echo; cyan "== Temporary installer user =="
  if enter_temp_user; then
    echo "Now running as $INSTALLER_USER (removed automatically at the end)."
  else
    if ask_yes_no "Could not create the temporary user. Continue with your own login instead?" n; then
      echo "Continuing with your own login."
    else
      fail "Stopped. Nothing was deleted."
    fi
  fi
fi

# ---------- 6. Delete the stack ----------
if [ "$STACK_EXISTS" = "1" ]; then
  echo; cyan "== Deleting stack '$STACK_NAME' =="
  echo "This can take up to 15 minutes if CloudFront is included."
  aws cloudformation delete-stack --stack-name "$STACK_NAME" --region "$REGION" || fail "Could not start the stack deletion."
  aws cloudformation wait stack-delete-complete --stack-name "$STACK_NAME" --region "$REGION" \
    || fail "Stack deletion did not finish. Check the CloudFormation console, Events tab. No buckets were deleted."
  echo "Stack deleted."
fi

# ---------- 7. Delete buckets ----------
for name in "${BUCKETS_DELETE[@]+"${BUCKETS_DELETE[@]}"}"; do
  echo; cyan "== Deleting bucket $name =="
  if aws s3 rb "s3://$name" --force --region "$REGION"; then
    echo "Deleted $name."
  else
    yel "Could not delete $name. Empty it and delete it from the S3 console."
  fi
done

# ---------- 8. Delete log groups ----------
if [ "$DELETE_LOGS" = "1" ]; then
  echo; cyan "== Deleting log groups =="
  for g in "${LOG_GROUPS[@]}"; do
    if aws logs delete-log-group --log-group-name "$g" --region "$REGION" >/dev/null 2>&1; then
      echo "Deleted $g"
    else
      echo "$g not found or already removed."
    fi
  done
fi

echo; grn "== Done =="
if [ "${#BUCKETS_KEPT[@]}" -gt 0 ]; then echo "Kept buckets: $(join_by_comma "${BUCKETS_KEPT[@]}")"; fi
echo "Note: a Data Export created by the installer is removed with the stack. One created manually is not removed."