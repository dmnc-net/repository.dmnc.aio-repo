#!/usr/bin/env bash
# Create or inspect an immutable Git snapshot of Kodi's static download paths.
set -euo pipefail

mode=${1:-}
initial=${2:-}
if [[ "$mode" != check && "$mode" != publish ]] ||
   [[ -n "$initial" && "$initial" != --initial ]] || [[ "$#" -gt 2 ]]; then
    echo "Usage: bash tools/distribution.sh {check|publish} [--initial]" >&2
    exit 2
fi

scratch=$(mktemp -d "${RUNNER_TEMP:-/tmp}/dmnc-distribution.XXXXXX")
publish_tree="$scratch/snapshot"
cleanup() {
    if [[ -f "$publish_tree/.git" ]]; then
        git worktree remove --force "$publish_tree"
    fi
    rm -r -- "$scratch"
}
trap cleanup EXIT

ref=refs/heads/distribution
previous=()
if git ls-remote --exit-code origin "$ref" > "$scratch/remote"; then
    read -r remote_sha remote_ref < "$scratch/remote"
    if [[ "$initial" == --initial || "$remote_ref" != "$ref" ]]; then
        echo "Distribution branch already exists or failed ref validation." >&2
        exit 1
    fi
    git fetch --no-tags origin "$ref"
    if [[ "$(git rev-parse FETCH_HEAD)" != "$remote_sha" ]]; then
        echo "Distribution changed during fetch. Run the command again." >&2
        exit 1
    fi
    mkdir "$scratch/previous"
    git archive "$remote_sha" | tar -xf - -C "$scratch/previous"
    previous=(--previous "$scratch/previous")
else
    status=$?
    if [[ "$status" != 2 || ( "$mode" == publish && "$initial" != --initial ) ]]; then
        echo "Cannot resolve the current distribution. Verify the branch or explicitly initialize it." >&2
        exit 1
    fi
fi

python3 -m tools.build bootstrap --check
python3 -m tools.build build "${previous[@]}" --output "$scratch/site"
if [[ "$mode" == check ]]; then
    exit 0
fi

redirect=$(curl --fail --silent --show-error --location --max-time 30 \
    --output /dev/null --write-out '%{url_effective}' https://git.io/aiorepo)
expected=https://raw.githubusercontent.com/dmnc-net/repository.dmnc.aio-repo/master/repository.dmnc.aio-repo.zip
if [[ "$redirect" != "$expected" ]]; then
    echo "Unexpected bootstrap redirect destination: $redirect" >&2
    exit 1
fi

if [[ -n "${remote_sha:-}" ]]; then
    git worktree add --detach "$publish_tree" "$remote_sha"
else
    git worktree add --detach "$publish_tree" HEAD
fi
git -C "$publish_tree" rm -qr -- .
cp -a "$scratch/site/." "$publish_tree"
git -C "$publish_tree" add --all
if [[ -n "${remote_sha:-}" ]]; then
    if git -C "$publish_tree" diff --cached --quiet; then
        echo "The distribution already matches the validated snapshot."
        exit 0
    fi
    git -C "$publish_tree" commit -m "Publish validated Kodi distribution snapshot"
    commit=$(git -C "$publish_tree" rev-parse HEAD)
else
    tree=$(git -C "$publish_tree" write-tree)
    commit=$(git -C "$publish_tree" commit-tree "$tree" -m "Publish validated Kodi distribution snapshot")
fi
git -C "$publish_tree" push origin "$commit:$ref"
