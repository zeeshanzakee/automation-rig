#!/bin/bash
# Run from the patched checkout. No staging, force push or CI wait.
set -euo pipefail
expected=${1:?Supply the verified index tree}
main=${2:?Supply the path of your main checkout}
mode=${3:---check}
stop() { echo "$*" >&2; exit 1; }
[[ "$expected" =~ ^[a-f0-9]{40}$ ]] || stop "Invalid tree"
[[ "$mode" == --publish || "$mode" == --check ]] || stop "Unknown mode"
[[ "$(git -C "$main" branch --show-current)" == main ]] || stop "Check main checkout"
[[ "$(git rev-parse --show-toplevel)" == "$(pwd -P)" ]] || stop "Run at the patched root"
[[ "$(git rev-parse --path-format=absolute --git-common-dir)" == "$(git -C "$main" rev-parse --path-format=absolute --git-common-dir)" ]] || stop "Different Git repositories"
[[ "$(git branch --show-current)" ]] || stop "Detached checkout"
python="$main/.venv/bin/python"
[[ -x "$python" ]] || stop "Missing Rig Python"
verify() {
  [[ "$(git write-tree)" == "$expected" ]] || stop "Index does not match the reviewed patch"
  git diff --quiet || stop "Unstaged changes"
  [[ -z "$(git ls-files --others --exclude-standard)" ]] || stop "Untracked files"
  git diff --cached --check
  git merge-base --is-ancestor "$(git -C "$main" rev-parse HEAD)" HEAD || stop "Main diverged"
}
verify
base=$(git rev-parse HEAD)
if [[ "$mode" == --publish ]]; then
  url=$(git -C "$main" remote get-url --push --all origin)
  case "${url%.git}" in
    https://github.com/zeeshanzakee/automation-rig|git@github.com:zeeshanzakee/automation-rig|ssh://git@github.com/zeeshanzakee/automation-rig) ;;
    *) stop "Unexpected push URL" ;;
  esac
  git -C "$main" fetch origin main
  remote=$(git -C "$main" rev-parse FETCH_HEAD)
  git merge-base --is-ancestor "$remote" HEAD || stop "Remote has newer work. Reconcile first."
fi
evidence=$(mktemp -d "${TMPDIR:-/tmp}/rig-regression.XXXXXXXX")
echo "Regression evidence in $evidence"
"$python" -B -m engine.acceptance_run run "$evidence"
node --test tests/study/*.mjs tests/canvas/*.mjs
verify
[[ "$(git rev-parse HEAD)" == "$base" ]] || stop "Branch moved during tests"
if [[ "$mode" == --check ]]; then
  echo "Local regression passed. No publication requested."
  exit 0
fi
if ! git diff --cached --quiet; then
  git commit -m "Integrate Sarratum Delivery Intelligence, agent incident consultation and commissioning audit"
fi
tip=$(git rev-parse HEAD)
[[ "$(git rev-parse "$tip^{tree}")" == "$expected" ]] || stop "Commit changed"
[[ -z "$(git -C "$main" status --porcelain)" ]] || stop "Main checkout has local work"
[[ "$(git -C "$main" branch --show-current)" == main ]] || stop "Main checkout changed"
git -C "$main" merge --ff-only "$tip"
[[ "$(git -C "$main" rev-parse HEAD)" == "$tip" ]] || stop "Local main moved"
[[ "$(git -C "$main" remote get-url --push --all origin)" == "$url" ]] || stop "Push URL changed"
[[ "$(git ls-remote "$url" refs/heads/main | cut -f1)" == "$remote" ]] || stop "Remote moved during tests"
git -C "$main" push origin "$tip:refs/heads/main"
[[ "$(git ls-remote "$url" refs/heads/main | cut -f1)" == "$tip" ]] || stop "Check remote tip"
echo "Verified GitHub main $tip. CI result pending."
