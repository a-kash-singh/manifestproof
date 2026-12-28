#!/usr/bin/env bash
# Runs manifestproof on a pull request and keeps one comment up to date. Inputs come from action.yml as variables.
set -euo pipefail

if [[ -z "${GITHUB_BASE_REF:-}" ]]; then
  echo "::error::manifestproof needs a pull_request event"
  exit 1
fi

# actions/checkout fetches only one commit, but the point where the branch left the base is needed.
if [[ "$(git rev-parse --is-shallow-repository)" == true ]]; then
  git fetch -q --no-tags --unshallow origin
fi
git fetch -q --no-tags origin "+refs/heads/$GITHUB_BASE_REF:refs/remotes/origin/$GITHUB_BASE_REF"

read -ra paths <<<"$PATHS"
read -ra more <<<"$ARGS"
out="$RUNNER_TEMP/manifestproof.out" err="$RUNNER_TEMP/manifestproof.err" body="$RUNNER_TEMP/manifestproof.md"
status=0
manifestproof check "${paths[@]}" --against "refs/remotes/origin/$GITHUB_BASE_REF" --format markdown ${more[@]+"${more[@]}"} >"$out" 2>"$err" || status=$?
cat "$err" >&2
{
  echo "<!-- manifestproof -->"
  if [[ -s "$out" ]]; then
    head -c 60000 "$out" # GitHub refuses comments over 65536 characters
  else
    printf '### manifestproof could not run\n\n~~~~\n%s\n~~~~\n' "$(tail -c 3000 "$err")"
  fi
} >"$body"
cat "$body"
cat "$body" >>"$GITHUB_STEP_SUMMARY"

comment() {
  local id method=POST path="repos/$GITHUB_REPOSITORY/issues/$PR/comments"
  id=$(gh api --paginate "$path" --jq '.[] | select(.user.type == "Bot" and (.body | startswith("<!-- manifestproof -->"))) | .id') || return
  id=${id%%$'\n'*}
  if [[ -n "$id" ]]; then
    method=PATCH path="repos/$GITHUB_REPOSITORY/issues/comments/$id"
  elif [[ "$status" == 0 ]] && ! grep -q '^[|-]' "$out"; then
    return 0 # nothing to say
  fi
  gh api -X "$method" "$path" -F "body=@$body" >/dev/null
}
if [[ "$COMMENT" == true ]] && ! comment; then
  echo "::warning::manifestproof could not comment. The job needs 'pull-requests: write', which pull requests from forks do not get. The report is in the job summary."
fi
exit "$status"
