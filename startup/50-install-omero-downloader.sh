#!/bin/bash
# Older installations pinned a downloaded ZIP at startup. Never ignore a
# nonstandard pin: it needs review before switching to the source-built tool.
set -euo pipefail

target=/opt/omero/downloader
version=$(< "$target/.version")
legacy_sha256=aa52ea030ff74391bad02833cf6325d51415d9563d507637b4302f810240595b
if [[ -v OMERO_DOWNLOADER_VERSION || -v OMERO_DOWNLOADER_SHA256 ]]; then
    digest=${OMERO_DOWNLOADER_SHA256:-}
    if [[ ${OMERO_DOWNLOADER_VERSION:-} != "$version" || ${digest,,} != "$legacy_sha256" ]]; then
        echo 'The downloader is now built into the server image. Review the old OMERO_DOWNLOADER settings before removing them; see docs/operations/upgrade-environment.md.' >&2
        exit 1
    fi
fi
if [[ ! -x /usr/local/bin/omero-downloader || ! -r "$target/commons-cli.jar" ||
      ! -r "$target/classes/org/openmicroscopy/client/downloader/Download.class" ]]; then
    echo 'OMERO.downloader is missing from the server image. Rebuild the image before starting OMERO.' >&2
    exit 1
fi
