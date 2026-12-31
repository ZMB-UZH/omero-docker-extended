# Changelog

All notable changes to this project are documented in this file. The format is
based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and release
identifiers follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Public entries are written for operators and users. They must not contain
credentials, personal or host-specific information, private infrastructure
details, or technical information that would enable misuse.

## [Unreleased]

### Changed

- Choose filename columns directly or review suggestions from the updated local model.
- Reduced application image sizes and the work needed for searches and storage quota checks.

### Fixed

- Improved concurrent uploads, dataset selection, and metadata alignment when fields are removed.
- Corrected spectrum energy calibration. Preserved image spacing in Imaris exports and time intervals in OME-Zarr conversions.

### Upgrade Notes

- Follow the [upgrade guide](docs/operations/upgrade-environment.md) before rebuilding. Keep your settings, data, and Redis volume. Install `ministral-3:3b` to use the new local default.

### Verification

- Linux tests and isolated VM checks covered uploads, metadata, rendering, exports, monitoring, and session continuity.

## [1.4.0-main.1] - 2026-11-19

### Changed

- Updated OMERO.web, Bio-Formats2Raw, database, and monitoring components for security and stability.

### Fixed

- Improved browser imports when requests arrive together and recovery when a worker fails to start.

### Upgrade Notes

- Preserve your settings, data, and Redis volume. Follow the [environment upgrade guide](https://github.com/ZMB-UZH/omero-docker-extended/blob/918c7b0ca6da965bade7d5a6f09d3f41423a7d72/docs/operations/upgrade-environment.md), back up both databases, and complete the [PostgreSQL 16.16 checks](https://github.com/ZMB-UZH/omero-docker-extended/blob/918c7b0ca6da965bade7d5a6f09d3f41423a7d72/docs/operations/postgres-maintenance.md#updating-postgresql-16).

### Verification

- Linux tests, GitHub workflows, and isolated test-VM import and converter checks passed.

## [1.3.0-main.1] - 2026-10-13

### Changed

- Updated compatible OMERO, application, and monitoring dependencies.
- Added automatically renewed TLS for monitoring backends and database exporters.
- Made Redis session and queue storage persistent across container replacements.

### Fixed

- Improved session continuity, Imaris connector recovery, concurrent imports, spectrum attachments, and Zarr handling.
- Corrected deployment permission checks, temporary-file cleanup, and image packaging.

### Upgrade Notes

- Install the release bundle or rebuild application images, retaining existing configuration and data.
- Before replacing services, follow the [monitoring upgrade guidance](https://github.com/ZMB-UZH/omero-docker-extended/blob/1.3.0-main.1/docs/operations/monitoring.md#fresh-installs-and-upgrades) and [Redis persistence migration](https://github.com/ZMB-UZH/omero-docker-extended/blob/1.3.0-main.1/docs/operations/redis-persistence.md#existing-installations).
- No OMERO database schema migration is required.

### Verification

- Linux automated tests and live import, rendering, export, session, and monitoring checks passed.

## [1.2.2-main.1] - 2026-09-23

### Changed

- Improved application startup, spectrum import completion and attachment targeting, and display handling for Zarr images.
- Strengthened automated scan-result verification.

### Upgrade Notes

- Rebuild application images; retain existing configuration and data.
- No database migration or storage-layout change.

### Verification

- Linux tests and live import, rendering, and monitoring checks passed.

## [1.2.1-main.1] - 2026-09-20

### Changed

- Updated compatible application libraries and bundled a verified Java client for browser imports.
- Made application-image hardening the default and expanded automated dependency checks.
- Clarified deployment and maintenance guidance.

### Upgrade Notes

- Rebuild application images; retain existing configuration and data.
- No database migration or storage-layout change.

### Verification

- Linux automated tests and live import, rendering, export, and monitoring checks passed.

## [1.2.0-main.1] - 2026-09-19

### Changed

- Updated compatible OMERO, monitoring, and maintenance dependencies.
- Improved import reliability, storage handling, search efficiency, and monitoring accuracy.
- Refined installation, recovery, and operator documentation.

### Upgrade Notes

- Rebuild application images and refresh services, retaining existing configuration and data.
- No database migration or storage-layout change.

### Verification

- Linux automated tests and live import, rendering, export, and monitoring checks passed.

## [1.1.2-main.1] - 2026-09-05

### Fixed

- Fixed file-import startup and imported-image verification.

### Changed

- Updated compatible monitoring services, Zarr dependencies, and maintenance tooling.

### Upgrade Notes

- Rebuild application images; use OME-Zarr 0.18.0 and OMERO CLI Zarr 0.9.0.
- No database migration or storage-layout change.

### Verification

- Automated tests and live import/monitoring checks passed.

## [1.1.1-main.1] - 2026-08-22

### Changed

- Updated OMERO.web to 5.33.0 with compatible Django and OMERO.py releases.
- Refreshed supported service, CI, and developer toolchain versions.
- Disabled unused Alloy telemetry.

### Fixed

- Prevented stale upgrade settings from selecting mismatched build artifacts.
- Restored native Zarr conversion with an isolated supported Java runtime.

### Upgrade Notes

- Rebuild the customized application images.
- No database migration or storage-layout change is required.

### Verification

- Passed automated CI, live deployment tests, and Docker image analysis.

## [1.1.0-main.1] - 2026-07-22

This release improves reliability, monitoring, and release integrity without
changing the supported OMERO application line or storage layout.

### Added

- Added reproducible release artifacts with checksums, an image manifest, SBOM,
  provenance, and Docker Scout analysis.

### Changed

- Updated Grafana to 13.1.1 and Alloy to 1.18.0; retained stable Ollama 0.32.1
  and OMERO.web 5.32.0.
- Standardized Linux storage, temporary-file, configuration, startup, and health
  checks for fresh installations and upgrades.
- Improved HTTPS container management and authenticated monitoring integration.

### Fixed

- Fixed IMS export processor startup, completion detection, and result handling.
- Fixed proxied Grafana dashboards and monitoring authentication.
- Fixed Zarr download compatibility with the supported Django 5.2 line.
- Fixed repeated-upgrade configuration drift and optional-setting handling.

### Security

- Strengthened application, container, build, and release safeguards. Technical
  details are intentionally omitted from public release notes.

### Upgrade Notes

- Rebuild the customized application images to install the updated runtime and
  dependencies.
- No database migration, storage relocation, or operator-value rewrite is
  required.

### Verification

- Passed Linux CI with 100% measured Python coverage, live deployment checks,
  and Docker Scout analysis.

[Unreleased]: https://github.com/ZMB-UZH/omero-docker-extended/compare/1.4.0-main.1...HEAD
[1.4.0-main.1]: https://github.com/ZMB-UZH/omero-docker-extended/compare/1.3.0-main.1...1.4.0-main.1
[1.3.0-main.1]: https://github.com/ZMB-UZH/omero-docker-extended/compare/1.2.2-main.1...1.3.0-main.1
[1.2.2-main.1]: https://github.com/ZMB-UZH/omero-docker-extended/compare/1.2.1-main.1...1.2.2-main.1
[1.2.1-main.1]: https://github.com/ZMB-UZH/omero-docker-extended/compare/1.2.0-main.1...1.2.1-main.1
[1.2.0-main.1]: https://github.com/ZMB-UZH/omero-docker-extended/compare/1.1.2-main.1...1.2.0-main.1
[1.1.2-main.1]: https://github.com/ZMB-UZH/omero-docker-extended/compare/1.1.1-main.1...1.1.2-main.1
[1.1.1-main.1]: https://github.com/ZMB-UZH/omero-docker-extended/compare/1.1.0-main.1...1.1.1-main.1
[1.1.0-main.1]: https://github.com/ZMB-UZH/omero-docker-extended/compare/1.0.1-main.1...1.1.0-main.1
