# Licensing and institutional deployment

This project supplies an OMERO deployment and extensions. The repository
author licenses the original work under the [GNU Affero GPL, version 3 or
later](../../LICENSE). Building an image does not change the license of its
dependencies. A university can run and modify the project; institutional
status is not a blanket exception to distribution, service or model terms.

## Before offering a service

- Identify the source revision, local patches and build inputs for the code
  users will run. For modified AGPL software, offer network users the
  corresponding source at no charge (see section 13 of the license).
  A link to an unmodified upstream tree does not cover local modifications.
- Official builds set `OMERO_BUILD_SOURCE_URL` to the revision. For custom
  builds set it at build time or set `OMERO_PUBLIC_SOURCE_URL` in the web
  environment. Use an HTTPS source location accessible to all service users.
  Verify the source link from the web client with a normal user account.
  Never include private settings, credentials or research data in that tree.
- Treat external model APIs and hosted services as separate providers.
  Check the terms, retention, access and data-processing agreement for each.
  Filenames and sample values can identify people or unpublished work.
  Use manual parsing or the internal local provider for private material,
  subject to your data policy.

## Before distributing deployments

Review the **specific builds**, not just the project names. Record image
digests, package locks, notices, build instructions, modifications and
sources for every distributed binary. Keep corresponding sources available
under the applicable terms for the required period. A package list, a
checksum or a link to a moving branch is not a substitute. Retain the
notices under `/usr/local/share/licenses`, package documentation and the
licenses inside libraries when repackaging. Include the applicable notices
and source access alongside images and offline media.

| Component | What to check |
| --- | --- |
| [OME licensing](https://www.openmicroscopy.org/licensing/) | OMERO.server, Bio-Formats, OMERO.web, viewers, scripts and Figure have distinct notices. Review the [server](https://github.com/ome/openmicroscopy/blob/v5.6.18/LICENSE.txt), [web source](https://github.com/ome/omero-web/tree/v5.33.4), [Figure](https://github.com/ome/omero-figure/blob/v9.1.0/LICENSE) and the bundled plugin versions. Do not rely on a single package classifier. |
| [OMERO.downloader](https://github.com/ome/omero-downloader/tree/v0.3.3) | Keep its GPL notices, corresponding source archive and build recipe under `/usr/local/share/licenses/omero-downloader`. The command uses the OMERO client libraries and Apache Commons CLI; retain their licenses and notices as well. |
| [ZeroC Ice 3.6.5](https://github.com/zeroc-ice/ice/blob/v3.6.5/ICE_LICENSE) | The archived source specifies GPL version 2 with particular exceptions. OMERO.web includes AGPL notices. Confirm that your review or license covers distribution of the combined builds, including any modifications. Do not infer permission from a different release's license or from running the components in containers. |
| Imaris | [ImarisConvertBioformats](https://github.com/imaris/ImarisConvertBioformats/blob/b363fe927914dfdcf1c7fdbf721e50e8cce67cc3/LICENSE.txt) and [ImarisWriter](https://github.com/imaris/ImarisWriter/blob/b128e6e7d1a147261e9d5caf24ebc6b5c9c63779/LICENSE.txt) are separate from the desktop application. The connector does not grant an Imaris or XT license. |
| Monitoring and caching | [Grafana and Loki](https://grafana.com/licensing/) include AGPL terms. [Redis 8](https://redis.io/legal/licenses/) offers multiple licensing options, including the AGPL. Record which terms apply to the versions you distribute. Check third-party plugins separately. |
| Container services | Check [Docker's subscription terms](https://www.docker.com/legal/docker-subscription-service-agreement/) for any use of Desktop, Hub and hosted build or analysis services. Do not equate classroom use with every institutional deployment. Linux Engine is distinct from a Desktop subscription. |
| Local AI | Model weights are not bundled. [Ministral 3](https://mistral.ai/news/mistral-3) uses Apache 2.0. Check the actual downloaded variant and retain its notices if redistributing it. The previous [Qwen2.5 3B Instruct license](https://huggingface.co/Qwen/Qwen2.5-3B-Instruct/blob/main/LICENSE) restricts use to noncommercial research or evaluation, not general institutional use. |
| Bundled assets and development tools | Keep both [Vizarr notices](../../third_party/vizarr-be7ccc260e848a2829873c8746f32b4f43599435/UPSTREAM.md), the [optional tool notices](ai-agent-upstream-sources.md) and [DevSkim metadata terms](../../tools/devskim-metadata-v1.0.103/LICENSE.txt). These do not license research datasets or user content. |

This checklist helps operators prepare a review. It does not grant rights
to third-party software or replace an institution's agreements. Recheck
changed versions, combinations, distributions and service plans.
