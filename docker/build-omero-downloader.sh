#!/bin/bash
# Compile the original downloader with the same client classes used by OMERO.
set -euo pipefail

version=0.3.3
revision=f5dc2c68db0482efb022b72ad82ae7fd5094c2e4
source_digest=0a463248b530e7003b0c5956b2bba38be25c33fe95c72f0ea75f721bb2c2c035
cli_version=1.11.0
cli_digest=8f7f8605d68e15bf32db61ec94eac6fdafc51b1bdbe1e0e0802b57d23f387792
target=/opt/omero/downloader
client=/opt/omero/server/OMERO.server/lib/client
notices=/usr/local/share/licenses/omero-downloader
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
recipe=$(realpath "$0")
assets=$(dirname "$recipe")
cd "$work"

# Inputs: an HTTPS source, expected SHA-256 and local filename. Output: verified file.
fetch() {
    curl -fsSL --retry 4 --proto '=https' --proto-redir '=https' -o "$3" "$1"
    printf '%s  %s\n' "$2" "$3" | sha256sum --check --strict
}

fetch "https://codeload.github.com/ome/omero-downloader/tar.gz/$revision" \
    "$source_digest" source.tar.gz
fetch "https://repo.maven.apache.org/maven2/commons-cli/commons-cli/$cli_version/commons-cli-$cli_version.jar" \
    "$cli_digest" commons-cli.jar

tar --strip-components=1 -xzf source.tar.gz
# Resolve the two properties from the project's Maven-filtered source template.
package=org/openmicroscopy/client/downloader
sed -e "s/\${project\.name}/OMERO.downloader/g" \
    -e "s/\${project\.version}/$version/g" \
    "src/main/java-templates/$package/ProjectInfo.java" > "src/main/java/$package/ProjectInfo.java"
find src/main/java -name '*.java' -print | LC_ALL=C sort > sources
javac -J-Xmx256m --release 11 -proc:none -encoding UTF-8 \
    -cp "commons-cli.jar:$client/*" -d classes @sources

install -d -m 0755 "$target" "$notices"
install -m 0644 commons-cli.jar README.md "$target/"
install -m 0644 LICENSE.txt source.tar.gz "$notices/"
install -m 0644 "$recipe" "$notices/build-omero-downloader.sh"
install -m 0644 LICENSE.txt "$target/"
unzip -p commons-cli.jar META-INF/LICENSE.txt > "$notices/commons-cli-LICENSE.txt"
unzip -p commons-cli.jar META-INF/NOTICE.txt > "$notices/commons-cli-NOTICE.txt"
cp -R classes "$target/"
printf '%s\n' "$version" > "$target/.version"
install -m 0644 "$assets/downloader-logback.xml" "$target/classes/logback.xml"
install -m 0755 "$assets/omero-downloader.sh" "$target/download.sh"
ln -s "$target/download.sh" /usr/local/bin/omero-downloader
