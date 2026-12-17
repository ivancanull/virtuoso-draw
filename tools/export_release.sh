#!/usr/bin/env bash
# Export the committed tree as a new repository with one commit (fresh history).
#   tools/export_release.sh DEST
# Leaves out the internal records, refuses if a site-specific pattern remains,
# then runs the tests in the export.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
dest="${1:?usage: tools/export_release.sh DEST}"
exclude=(docs/decisions.md docs/development-plan.md tools/export_release.sh)

[[ -e "$dest" ]] && { echo "refusing: $dest exists" >&2; exit 1; }
cd "$here"
[[ -z "$(git status --porcelain)" ]] || { echo "refusing: commit or stash your changes first" >&2; exit 1; }
[[ -f LICENSE ]] || { echo "refusing: add a LICENSE first" >&2; exit 1; }
# The public commit's author is given explicitly, never taken from this machine's git config.
: "${RELEASE_AUTHOR_NAME:?set RELEASE_AUTHOR_NAME (the public author name)}"
: "${RELEASE_AUTHOR_EMAIL:?set RELEASE_AUTHOR_EMAIL (the public author email)}"

mkdir -p "$dest"
git archive HEAD | tar -x -C "$dest"
for path in "${exclude[@]}"; do rm -f "$dest/$path"; done

# The denylist names private sites and PDKs, so it lives outside the repository.
: "${RELEASE_DENYLIST:?set RELEASE_DENYLIST (a file of extended regexes, one per line)}"
patterns="$(grep -v '^#' "$RELEASE_DENYLIST" | grep -v '^$' | paste -sd'|')"
if printf '%s\n%s\n' "$RELEASE_AUTHOR_NAME" "$RELEASE_AUTHOR_EMAIL" | grep -qE "$patterns"; then
  echo "refusing: the release author matches the denylist" >&2; rm -rf "$dest"; exit 1
fi
if hits="$(grep -rInE "$patterns" "$dest")"; then
  echo "refusing: site-specific content in the export:" >&2
  echo "$hits" | head -40 >&2
  rm -rf "$dest"
  exit 1
fi

cd "$dest"
git init -q
git add -A
GIT_AUTHOR_NAME="$RELEASE_AUTHOR_NAME" GIT_AUTHOR_EMAIL="$RELEASE_AUTHOR_EMAIL" \
GIT_COMMITTER_NAME="$RELEASE_AUTHOR_NAME" GIT_COMMITTER_EMAIL="$RELEASE_AUTHOR_EMAIL" \
  git -c user.name="$RELEASE_AUTHOR_NAME" -c user.email="$RELEASE_AUTHOR_EMAIL" commit -qm "Initial public release"
python3 -m pytest -q
echo "exported to $dest ($(git ls-files | wc -l) files, one commit)"
