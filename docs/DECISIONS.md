# Fork decisions and plans

Fork-only notes (branch `test-all-prs`), not part of any upstream PR. Issues are disabled on the fork, so planned work is listed here; bugs and features that suit upstream go to the [upstream tracker](https://github.com/Ghostkeeper/Blender3mfFormat/issues) as PRs. Newest first.

## Decisions

- **Import dialog layout (2026-12-10, fork build 2.7.7-fork.23 and later):** boxes in the order Unit Scale, Placement, Components, Materials, Normals. The property `join components` is shown as **Merge Components** (property name unchanged, so scripts and saved settings still work); Origin Placement is shown as **Origin**. Upstream wording is unchanged on the PR branches.
- **Reuse Existing Meshes:** off by default; new objects are linked to an identical mesh already in the file (tolerance match, so near-identical meshes count). Chosen so that re-importing never changes what is already in the file, except by reusing a mesh that is clearly identical.
- **Texture hint:** after importing a textured file, the status bar reports it and offers a button to switch the viewport to Texture colour, rather than changing the viewport silently.
- **Upstream merges:** the fork follows upstream tags (2.7.8 merged); PR branches are cut from upstream master, and `test-all-prs` is their merge plus fork-only changes.
- **Test data:** real files stay private; docs name them by corpus ID only ([TESTING_AND_BENCHMARKS.md](TESTING_AND_BENCHMARKS.md)).

## Built in the fork

- **Group Components** (import, fork.22): each part made of components gets its own collection, on by default, like Netfabb's "Use Components as Groups".
- **Import into a collection** (fork.22): active, new (named after the file) or existing collection.

## Export As starts at A Print File for several parts (assumption, to confirm with Calvin)

2026-12-12: exporting a packed build with the default Export As (A Part File, Center on) merged every part into one
and moved the whole build about 190 mm. The dialog now starts at A Print File when the export has more than one
top-level part, and keeps a choice made in the dialog for the rest of the session. The orchestrator's proposal,
not yet confirmed by Calvin; scenes are not checked for Bucket Builder buckets, since the part count covers them.

## Planned, not built

- **Test matrix and importer comparison table**: which 3MF features (one or many meshes, instances via build items or components, vertex colours vs UV textures vs layered or shared textures) each program reads and writes, and where this add-on stands. Proposals only.
- **FullSpectrum blended filaments** and other slicer items: see [ROADMAP.md](../ROADMAP.md) (upstream's file; its status column is the source).
