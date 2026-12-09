#!/usr/bin/env bash
# Pin the source before building, or verify an already pinned release tag.
set -euo pipefail

fail() {
  echo "::error::$*" >&2
  exit 1
}

tag=${RELEASE_TAG:?RELEASE_TAG is required}
[[ "$tag" =~ ^v[0-9]+\.[0-9]+\.[0-9]+([.-][a-zA-Z0-9.-]+)?$ ]] || fail "Invalid release tag: $tag"
[[ "$tag" != v7.2.1 ]] || fail "Use a new tag for the binary release."
tag_ref="refs/tags/$tag"
git check-ref-format "$tag_ref" || fail "Invalid Git tag: $tag"

# A successful, empty response means missing. Transport and permission failures
# must stop the release, never fall through to creating a supposedly missing tag.
read_tag() {
  local refs
  refs=$(git ls-remote --tags origin "$tag_ref" "$tag_ref^{}") || fail "Could not read remote release tag."
  tag_sha=
  if [[ -n "$refs" ]]; then
    git fetch --no-tags origin "$tag_ref" || fail "Could not fetch remote release tag."
    tag_sha=$(git rev-parse --verify 'FETCH_HEAD^{commit}') || fail "Release tag does not point to a commit."
  fi
}

verify_tag() {
  read_tag
  [[ -n "$tag_sha" ]] || fail "Release tag $tag is missing; refusing to create it during publication."
  [[ "$tag_sha" == "$source_sha" ]] || fail "Release tag $tag points to $tag_sha, not the build commit $source_sha."
}

if [[ "${1:-}" == --verify ]]; then
  [[ $# == 2 && "$2" =~ ^[0-9a-f]{40}$ ]] || fail "Usage: prepare-release.sh --verify <full commit SHA>"
  source_sha=$(git rev-parse --verify 'HEAD^{commit}')
  [[ "$source_sha" == "$2" ]] || fail "Checked-out source does not match the pinned build commit."
  verify_tag
  echo "Verified $tag at $source_sha."
  exit 0
fi
[[ $# == 0 ]] || fail "Usage: prepare-release.sh [--verify <full commit SHA>]"

case "${GITHUB_EVENT_NAME:-}" in
  workflow_dispatch)
    default_ref="refs/heads/${RELEASE_DEFAULT_BRANCH:?RELEASE_DEFAULT_BRANCH is required}"
    [[ "${GITHUB_REF:-}" == "$default_ref" ]] || fail "Run a manual release from the default branch."
    # The branch may have advanced while this run waited in the release queue.
    # Fetch once, then carry this exact immutable commit through every job.
    git fetch --no-tags origin "$default_ref"
    source_sha=$(git rev-parse --verify 'FETCH_HEAD^{commit}')
    ;;
  push)
    [[ "${GITHUB_REF:-}" == "$tag_ref" ]] || fail "Only release-tag pushes are supported."
    source_sha=$(git rev-parse --verify 'HEAD^{commit}')
    ;;
  *) fail "Unsupported release event: ${GITHUB_EVENT_NAME:-missing}" ;;
esac

read_tag
if [[ -z "$tag_sha" ]]; then
  [[ "$GITHUB_EVENT_NAME" != push ]] || fail "The triggering release tag was deleted; refusing to recreate it."
  # No force: another publisher may reserve this name between our read and push.
  # Its tag is acceptable only if it resolves to the very same source commit.
  if ! git push origin "$source_sha:$tag_ref"; then
    echo "Tag creation failed; checking for an exact matching concurrent tag." >&2
  fi
  verify_tag
else
  [[ "$tag_sha" == "$source_sha" ]] || fail "Release tag $tag already points to $tag_sha, not selected source $source_sha. Choose a new tag."
fi

printf 'tag=%s\nsha=%s\n' "$tag" "$source_sha" >> "${GITHUB_OUTPUT:?GITHUB_OUTPUT is required}"
echo "Prepared $tag at $source_sha."
