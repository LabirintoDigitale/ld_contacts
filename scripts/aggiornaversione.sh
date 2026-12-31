#!/usr/bin/env bash
# Release di ld_contacts, lanciata a mano invece del workflow GitHub.
# Alza la patch della versione in custom_components/ld_contacts/manifest.json, committa, tagga e crea la release.
set -euo pipefail
cd "$(dirname "$0")/.."
DRY_RUN="${DRY_RUN:-0}"
if ! git diff --quiet || ! git diff --cached --quiet; then
  echo "Ci sono modifiche non committate: committa o annulla prima della release." >&2
  exit 1
fi
git checkout -q main
git pull -q --ff-only origin main
git fetch -q --tags origin
MANIFEST="custom_components/ld_contacts/manifest.json"
CURRENT=$(grep -oP "\"version\"\s*:\s*\"\K[^\"]+" "$MANIFEST" | head -1)
IFS='.' read -r MA MI PA <<< "$CURRENT"
NEW="${MA}.${MI}.$((PA + 1))"
while git rev-parse -q --verify "refs/tags/v${NEW}" >/dev/null; do
  IFS='.' read -r MA MI PA <<< "$NEW"
  NEW="${MA}.${MI}.$((PA + 1))"
done
TAG="v$NEW"
echo "Versione: $CURRENT -> $NEW"
if [ "$DRY_RUN" = 1 ]; then echo "[dry-run] commit, tag $TAG, push e gh release create $TAG"; exit 0; fi
sed -i -E "s/\"version\": \"[^\"]*\"/\"version\": \"$NEW\"/" "$MANIFEST"
git add "$MANIFEST"
if ! git diff --cached --quiet; then
  git -c user.name="Release locale" -c user.email="release@localhost" commit -q -m "chore: release $TAG [skip ci]"
fi
git tag "$TAG"
git push -q origin HEAD:main
git push -q origin "$TAG"
if command -v gh >/dev/null 2>&1; then
  gh release create "$TAG" --title "$TAG" --generate-notes
  echo "Release $TAG pubblicata."
else
  echo "gh non installato: tag $TAG pubblicato. Crea la release a mano su https://github.com/LabirintoDigitale/ld_contacts/releases/new (scegli il tag $TAG, Generate release notes, Publish release)."
fi
