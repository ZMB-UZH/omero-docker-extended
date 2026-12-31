#!/bin/sh
exec java -cp '/opt/omero/downloader/classes:/opt/omero/downloader/commons-cli.jar:/opt/omero/server/OMERO.server/lib/client/*' \
    org.openmicroscopy.client.downloader.Download "$@"
