# Vizarr Vendored Build

- Upstream repository: <https://github.com/hms-dbmi/vizarr>
- Upstream branch: `main`
- Upstream commit: `be7ccc260e848a2829873c8746f32b4f43599435`
- Local payload: production build output under `dist/`
- Local patch: `patches/omero-linear-intensity-interpolation.patch`
- Software: [MIT](dist/LICENSE-MIT), from the pinned revision's root `LICENSE`.
- Artwork: [CC BY 4.0](dist/LICENSE) by Trevor Manz, from `assets/LICENSE`.
  The interpolation and channel changes below affect the viewer code, not the artwork.

Run `sha256sum --strict --check SHA256SUMS` from this directory to verify
both upstream license files before distributing the build.

Build command used for this snapshot:

```bash
corepack pnpm@9.5.0 install --frozen-lockfile
git apply patches/omero-linear-intensity-interpolation.patch
VIZARR_PREFIX=./ corepack pnpm@9.5.0 build
```

Source maps are not vendored. The runtime package copies this exact `dist/`
tree into `omero_web_zarr/static/omero_web_zarr/vendor/vizarr/<commit>/`
during the OMERO.web image build.

The local patch keeps the upstream commit pin unchanged but changes two viewer
runtime details:

- raw intensity multiscale tiles use linear interpolation, matching OMERO.iviewer
  when interpolation is enabled instead of magnifying native pixels with hard
  nearest-neighbor blocks;
- RGBA/interleaved channel axis detection uses `Array.includes()` rather than
  JavaScript's object-key `in` operator.
