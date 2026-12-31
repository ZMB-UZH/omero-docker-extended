#!/usr/bin/env bash
# Build the upstream pixel reader against the actual OMERO runtime, not a second
# dependency graph resolved by Gradle. Verify both the source and the finished JAR.
set -euo pipefail

classpath="$(realpath -e -- "$1")"
output="$(realpath -e -- "$2")"
version="$3"
commit="$4"
source_sha="$5"
# Reject malformed pins before starting any network or build activity.
python3 - "$version" "$commit" "$source_sha" <<'PY'
import re
import sys

version, commit, checksum = sys.argv[1:]
if not (
    re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version)
    and re.fullmatch(r"[0-9a-f]{40}", commit)
    and re.fullmatch(r"[0-9a-f]{64}", checksum)
):
    print("Invalid Zarr reader version, commit or SHA-256.", file=sys.stderr)
    sys.exit(2)
PY

work="$(mktemp -d)"
trap 'rm -rf -- "$work"' EXIT
cd "$work"
git init --quiet .
git remote add origin https://github.com/glencoesoftware/omero-zarr-pixel-buffer.git
git fetch --depth 1 --no-tags origin "$commit"
[[ "$(git rev-parse --verify 'FETCH_HEAD^{commit}')" == "$commit" ]]
git checkout --quiet --detach "$commit"

# Hash the inputs in path order, independent of upstream tar compression.
find src/main LICENSE.txt -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum > sources.sha256
printf '%s  sources.sha256\n' "$source_sha" | sha256sum --check --strict
grep -Fx "version = '$version'" build.gradle

mkdir classes
javac --release 11 -proc:none -g -encoding UTF-8 -classpath "$classpath/*" \
    -d classes src/main/java/com/glencoesoftware/omero/zarr/*.java
cp -R src/main/resources/. classes/
install -m 0644 LICENSE.txt "$output/LICENSE.txt"
git archive --prefix="omero-zarr-pixel-buffer-$version/" --format=tar.gz \
    --output="$output/source.tar.gz" "$commit"

# JDK 11's jar tool embeds the current time. Use ZIP's fixed default timestamp
# and store entries without compression so the result doesn't depend on zlib.
python3 - "$output/omero-zarr-pixel-buffer-$version.jar" "$version" "$commit" <<'PY'
from pathlib import Path
import sys
import zipfile

destination, version, commit = sys.argv[1:]
headers = (
    "Manifest-Version: 1.0",
    "Implementation-Title: OMERO Zarr Pixel Buffer",
    f"Implementation-Version: {version}",
    "Implementation-Vendor: Glencoe Software Inc.",
    f"Implementation-Build: {commit}",
)
root = Path("classes")
with zipfile.ZipFile(destination, "x") as jar:
    jar.writestr(zipfile.ZipInfo("META-INF/MANIFEST.MF"), "\r\n".join(headers) + "\r\n\r\n")
    for path in sorted(root.rglob("*")):
        if path.is_file():
            jar.writestr(zipfile.ZipInfo(path.relative_to(root).as_posix()), path.read_bytes())
PY
