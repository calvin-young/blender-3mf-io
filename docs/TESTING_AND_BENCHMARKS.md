# Testing against real files, and benchmarks

Fork-only notes (branch `test-all-prs`), not part of any upstream PR. Last run: 2026-10-27, Blender 5.2.3 LTS on
Ubuntu (dual-Xeon workstation, 104 threads, 750 GB RAM). The add-on's import uses up to 16 worker processes for
large files; laptop-class timings (4–8 cores) are noted where measured.

## The test corpus

65 real 3MF files from Multi Jet Fusion production use: 50 builds ("buckets") and 15 single parts. They are
private and never committed; this page names them only by corpus ID (`bucket-NN`, `part-NN`). Contents:

| | Count | Notes |
|---|---|---|
| Producer: Netfabb | 39 | `History/history.xml`, a component wrapper per placed part, texture files renamed to 32-hex IDs |
| Producer: Materialise Magics | 22 | One colorgroup and texture groups per object, layered textures (`multiproperties`), repeated build items |
| Producer: unknown | 2 | Color calibration parts |
| Inferred printer: 580 (color) | 37 | Fits 332 × 200 × 268 mm, carries color |
| Inferred printer: 4200/5200/5600 class | 16 | Larger than the 580 envelope, mostly TPU / PA builds without color |
| Layered textures | 11 | `colorgroup + texture`, `texture + texture`, one 3-layer stack; label textures with transparency |
| Size | 0.2 MB – 885 MB | Up to 26 M triangles in one build, up to 642 build items |
| Damaged | 2 | Model > 4 GB written without ZIP64: the model is missing from the ZIP central directory |

Plus the 3MF Consortium's public samples (`3mf-samples`: core, materials, production, slices, beam lattice,
and the validation MUSTPASS / MUSTFAIL sets) and the add-on's own test files.

## What is checked for every file

1. Import with the add-on (fork and upstream `master`), recording per object: vertex and triangle counts,
   world bounding box, coordinate and index checksums, material slots and their triangle counts, UV sums.
2. The fast parser against the element-by-element parser: identical geometry, UVs and materials.
3. Export (Standard, placement kept), then validate the export with **lib3mf 2.5** (the 3MF Consortium's
   reference library), normal and strict mode.
4. Re-import the export and compare with step 1: objects, triangle counts, bounding boxes (0.1 mm), UV sums
   and per-material triangle counts.

Result (fork, all 63 readable files): **identical after round trip**; every export reads in lib3mf without
errors; 27 pass strict mode, the rest only hit lib3mf's missing support for PBR display properties
(`pbspeculardisplayproperties`, valid per the Materials spec). Upstream `master` can't export the 12 files with
layered textures in under an hour, and its headless exports point at a thumbnail it never wrote, which lib3mf
and Netfabb reject.

Bugs this found (fixed on branches, see `git log` of `test-all-prs`): `<multi>` read from the wrong namespace;
layered textures flattened; quadratic UV lookup in passthrough export; textures and texture groups written twice;
model metadata names in object metadata groups; internal `3mf:` metadata written; damaged ZIPs unreadable; one
mesh copy per build item; Smooth by Angle silently skipped in Blender 4.2; test-runner flags for 4.2.

## How readers count parts

Three small synthetic files with the same two cubes, each written a different way. Linux readers were run on
2026-11-03, Windows programs on 2026-11-04, each with its default settings unless the row says otherwise.

| Reader | Components in one build item | One mesh with two shells | Two build items |
|---|---|---|---|
| This add-on (default) | 2 objects | 1 object | 2 objects |
| This add-on (Merge Components) | 1 object | 1 object | 2 objects |
| HP SmartStream 3D Build Manager 2.0 | 1 part | 1 part | 2 parts |
| MiniMagics 23.5 | 1 part | 1 part | 2 parts |
| Netfabb 2021.1 (defaults: Split 3MF Build Items and Use Components as Groups on) | 1 group of 2 parts | 1 part with 2 shells | 2 parts |
| Netfabb, Use Components as Groups off | 2 flat parts | 1 part with 2 shells | 2 parts |
| Netfabb, Split 3MF Build Items off | whole file is 1 part, named after the file | 1 part | whole file is 1 part, named after the file |
| Rhino 8 | 1 block instance | 1 mesh | 2 meshes |
| 3D Builder, CAD Assistant | 2 boxes on screen, parts not counted | same | same |
| lib3mf 2.x | 1 build item, 2 meshes | 1 build item, 1 mesh | 2 build items, 2 meshes |
| OrcaSlicer 2.4.2 | 1 object, 2 parts | 1 object, 2 parts | 2 objects |
| PrusaSlicer 2.9.6 | 2 objects | 1 object, 2 parts | 2 objects |
| trimesh | 2 geometries | 1 geometry | 2 geometries |
| assimp | 2 meshes | 1 mesh | 2 meshes |

**In short:** the MJF tools count build items. Components stay one part in SmartStream and MiniMagics, and only
Netfabb opens them up, as a group. MiniMagics also lists every object in its import dialog before it imports.

## How readers show color

Synthetic test files, run 2026-11-04. These are viewports with no printer selected, so they say nothing yet about
what prints. "Grey" means the program showed its default color.

| Reader | Base material, whole object | Base material, per face | Color group, flat | Color group, per vertex | Texture | Layered (multiproperties) | PBR display properties | Alpha |
|---|---|---|---|---|---|---|---|---|
| SmartStream 2.0 | grey | yes | yes | yes | yes | one layer only, no blend | grey | ignored |
| Netfabb 2021.1 | yes | yes | yes | yes | yes | one layer only, no blend | color, metal shade, translucent glass | color-group alpha ignored |
| MiniMagics 23.5 | yes | yes | yes | yes | yes | blended | not checked | ignored |
| 3D Builder | yes | yes | yes | yes | yes | blended | glossy, metal, glass | ignored in color groups |
| Rhino 8 | grey | grey | not checked | yes | yes | one layer only | not checked | not checked |
| CAD Assistant | first color on every object | file refused | not checked | grey | file refused | file refused | first color | not checked |

Layered textures print on the Jet Fusion 580 when the job is sent through the printer's API (user report; through
Magics presumably too, not checked). SmartStream itself may flatten the layers: it shows one, and prints sent
through it haven't been tested.

Slicer paint attributes (`paint_color`, `slic3rpe:mmu_segmentation`) show as plain grey in SmartStream and Netfabb.
Files this add-on imports from a slicer and exports again as a standard 3MF keep their colors everywhere.

CAD Assistant refused 6 of 13 files with "Cannot open root file in archive", including files that other readers
open. The cause isn't known.

## What makes readers refuse a file

| Cause | SmartStream | Netfabb | Other | This add-on |
|---|---|---|---|---|
| Thumbnail relationship pointing at a missing image | "Failed to import" | "Could not create OPC part" | lib3mf refuses | The fork writes the relationship only with a thumbnail. Upstream and the slicers wrote it when run without a window |
| Model metadata name with an undeclared prefix (`zoo:Custom`) | "Failed to import" | warning | | The fork declares the prefix on export (found here: imported names used to be written undeclared) |
| Degenerate triangles | "Failed to import" | "Invalid Model Coordinate Indices" | lib3mf refuses | Reads it |
| A file with every object type, including `other` | loads | refuses: bad enum constant, which type wasn't isolated | | Keeps the imported type |
| Layered file from upstream, repaired thumbnail | loads | "Resource Index is invalid" | | The fork's layered export loads |
| A component referring to an object defined later in the file | "Failed to import" | "Could not find Object associated to Component" | MiniMagics crashes | Every export of a parent with children did this until 2.7.7-fork.11 |

Other messages seen: Netfabb warns "A MeshObject with triangle-properties is missing an object-level property"
when textured objects have no default `pid`; the fork now writes one. An inside-out mesh shows solid dark red with a
warning triangle in Netfabb, and a red badge and red build box in SmartStream, whatever its colors are.

The `b3mf:name` attribute this add-on writes on textured and layered materials (2.7.7-fork.9) loads without
complaint in SmartStream, Netfabb and MiniMagics (2026-11-09). Print files with 5 parents of 4 meshes each load as
5 parts in SmartStream and MiniMagics and 5 groups in Netfabb (Parts: One per Object), or 20 parts everywhere
(One per Mesh).

## Which readers keep metadata

Four synthetic files in [3MF Zoo](https://github.com/calvin-young/3mf-zoo) hold the same made-up generator
parameters (JSON) in the four places the specification allows, plus the core `Application` name:
`core-22-meta-model-namespaced` (model `<metadata>` in a declared namespace), `core-23-meta-object-group` (object
and build-item `<metadatagroup>`), `core-24-meta-attachment` (`/Metadata/parameters.json` with a MustPreserve
relationship) and `core-25-meta-application`. "Kept" means the entry is still there after the program opens the file
and saves or exports it again. The design this feeds is [METADATA.md](METADATA.md).

| Program | Model metadata (namespaced) | Object metadatagroup | Item metadatagroup | JSON attachment (MustPreserve) | Application |
|---|---|---|---|---|---|
| This add-on, 2.7.7-fork.15 (import, export Standard) | kept, with its namespace | kept | moved to each copy's object | kept | replaced with its own |
| Netfabb 2027, Lua `load3mf` and `saveto3mf` (mesh level) | dropped | dropped | dropped | dropped | dropped (no metadata written) |
| Netfabb 2021.1, Export Part from the GUI | not tested: the installed 2021 stopped on a licensing error (2026-11-26) | | | | |
| MiniMagics 23.5 (Save Selected Part(s) As, 3MF) | dropped | dropped | dropped | dropped | dropped (writes no metadata at all) |
| Houdini 20.5, Palace3D Read3mf, Save3mf | dropped | dropped | dropped | dropped | replaced (`Houdini 3MF Export 3.1`); Read3mf keeps Title, Designer, Description, Copyright, Application as detail attributes, which Save3mf doesn't write back |
| Rhino 8 (Import, Export) | value kept, but every prefix becomes `customXMLNS0` with a blank namespace URI | dropped | dropped | dropped | kept as `customXMLNS0:Application`, like Designer and CreationDate, so readers no longer see them as the core names |
| PrusaSlicer 2.9.6 | queued | queued | queued | queued | queued |
| OrcaSlicer 2.4.2 (Bambu Studio alike), `--export-3mf` | kept, but its namespace declaration dropped (undeclared prefix) | moved to model metadata, last value only | moved to model metadata, last value only | dropped | replaced (`BambuStudio-...`); Designer kept, CreationDate emptied |
| SmartStream 2.0, 3D Builder | can't save 3MF; all four files load (core-23 as its four copies) | | | | |

Tested 2026-11-21. Only this add-on keeps object and item metadata; every other program that writes 3MF loses
it, and only Rhino and OrcaSlicer keep model metadata at all, both damaging its namespace. So generator
parameters survive a trip through another program only in this add-on: METADATA.md's fallback (match parts to
their part files by mesh) is needed for builds packed elsewhere. MiniMagics was saved from core-23 only; it writes
no metadata element of any kind, so the other files can't fare better. Not yet tested: Netfabb's own Export Part
(licence), PrusaSlicer.

## What programs write

| Program | Can it write 3MF? | Structure it writes | Notes |
|---|---|---|---|
| This add-on | yes | see the Export As table in the README | |
| Netfabb 2021.1 (Export Part, as 3MF) | yes | every part is a mesh object wrapped in one component, named the same, in one build item. Adds `Metadata/thumbnail.png` and `History/history.xml` | Options: Export Group Structure, Merge color and texture to 3MF multi-properties (with a blending method), Check and fix Topology |
| Rhino 8 | yes | keeps build items, and block instances become nested components (6 component objects for 2 cubes). No object names, so readers make up their own (`Mesh_2`) | Keeps textures. Per-face and whole-object base materials were already lost on import |
| MiniMagics 23.5 | yes, no options | one file per part ("One by one" in the save dialog); a part imported from components becomes a regular part after a warning. Keeps layers as `multiproperties`. `.png.png` texture names, no thumbnail or history | |
| Houdini 20.5, Palace3D Save3mf | yes | the whole input as one object | Reads with Read3mf. `Opaque` is added to texture names |
| SmartStream 2.0 | no | | File menu saves its own `.ssp` project only |

Netfabb's and Rhino's files import into this add-on, and Rhino's load in SmartStream and Netfabb.

**Layers on export** (2026-11-04). Netfabb's Merge color and texture option writes `multiproperties` from a part with color and
texture on separate triangles, with `multiply` or `mix` as chosen. A part that already has a `mix` label layer always comes out as
`multiply`, with the option on or off and with either method, so a transparent label turns black. MiniMagics keeps the layer as `mix`. Rhino drops it. Files only; nothing printed. The files are in
[3MF Zoo](https://github.com/calvin-young/3mf-zoo) as `exp-netfabb-*`, `exp-minimagics-*`, `exp-rhino-*`.

**MiniMagics and shells:** a part with two shells, whether from components or one mesh, shows "This part contains
errors and cannot be printed" under Diagnostics, with 0 inverted normals and 0 bad edges. SmartStream and Netfabb
don't warn about the shells themselves.

## Programs to test against

Windows programs on the test VM: Netfabb, Rhino, MiniMagics, CAD Assistant, 3D Builder, Houdini, HP SmartStream 3D
Build Manager (the software that ships with HP Jet Fusion printers). Linux: OrcaSlicer, PrusaSlicer, lib3mf, trimesh, assimp.

## Blind spots (to test later)

- **Printing:** every result above is what a program shows, not what prints. Layered textures print on the 580
  when sent through the API (user report); print one of this add-on's layered exports, including label textures
  that are replaced at job submission. A print sent through SmartStream, which may flatten the layers.
- **Other producers not in the corpus:** Autodesk Fusion / Inventor,
  Microsoft 3D Builder, Materialise 3-matic, Siemens NX, SolidWorks, Rhino, 3D Systems 3D Sprint, Stratasys
  GrabCAD Print, Cura, Bambu Studio, nTopology.
- **Extensions with little or no real-file coverage:** beam lattice, slices, secure content, volumetric,
  displacement, Materialise boolean components (namespace seen in 2 files), production external models outside
  slicer projects, triangle sets from MJF tools.
- **Edge cases:** proper ZIP64 files over 4 GB, units other than mm, mirrored (negative-determinant)
  transforms, Dual Tone (5600) halftone textures at production resolution.
- **Laptop timings** on real hardware (ZBook Firefly class) instead of CPU-pinned runs.

## Benchmarks (partial: run still in progress at 03:42, remaining files to be added)

What these numbers mean, the cross-program charts, the structure benchmark (one big mesh vs copies vs instances),
why the fork is faster and a 3MF feature matrix per program: [BENCHMARKS.md](BENCHMARKS.md).

Blender rows: time inside Blender for import (+ export, Standard). Other tools: wall clock per process. PrusaSlicer memory isn't measurable through Flatpak. Assimp's 3MF writer drops geometry under components (empty files). pymeshlab loads only the first object of multi-object files. Upstream master needs over 15 minutes to export layered-texture builds (timeouts).

### Load (read into memory): seconds / peak memory

| File | Add-on (upstream master) | Add-on (this fork) | lib3mf 2.5 (Python) | trimesh 4.x | pymeshlab | Assimp 5.x CLI | OrcaSlicer 2.4.2 CLI | PrusaSlicer 2.9.6 CLI |
|---|---|---|---|---|---|---|---|---|
| **part-07**: Netfabb, 0.41M unique / 0.41M placed triangles, 7.0 MB, components | 2.9 / 871 MB | 1.1 / 429 MB | 0.6 / 100 MB | 1.9 / 712 MB | 1.0 / 192 MB | 0.8 / 251 MB | 1.5 / 195 MB | 1.0 |
| **bucket-04**: Netfabb, 1.21M unique / 1.21M placed triangles, 17.2 MB, colors, components | 11.4 / 1.8 GB | 1.7 / 554 MB | 1.8 / 108 MB | 5.4 / 1.9 GB | 3.4 / 259 MB | 2.4 / 680 MB | 11.0 / 379 MB | 2.5 |
| **bucket-01**: Netfabb, 2.59M unique / 3.89M placed triangles, 118.3 MB, textures, components, repeated items | 47.6 / 5.4 GB | 5.6 / 1.1 GB | 6.1 / 295 MB | 16.0 / 6.6 GB | 12.7 / 922 MB | 8.1 / 2.3 GB | 14.0 / 764 MB | 7.9 |
| **bucket-35**: Magics, 0.06M unique / 0.06M placed triangles, 0.6 MB, colors | 0.6 / 386 MB | 0.2 / 349 MB | 0.1 / 25 MB | 0.2 / 149 MB | 0.2 / 89 MB | 0.1 / 41 MB | 0.8 / 108 MB | 0.3 |
| **bucket-28**: Magics, 0.47M unique / 24.77M placed triangles, 12.9 MB, layered textures, repeated items | 96.2 / 2.9 GB | 2.7 / 717 MB | 0.8 / 78 MB | 2.2 / 858 MB | 14.9 / 2.8 GB | 1.1 / 331 MB | 471.1 / 323 MB | 10.2 |
| **bucket-34**: Magics, 2.72M unique / 16.19M placed triangles, 65.3 MB, layered textures, repeated items | 64.0 / 5.7 GB | 11.4 / 2.3 GB | 7.7 / 662 MB | 17.5 / 7.6 GB | 23.5 / 2.7 GB | 13.6 / 3.0 GB | 21.1 / 744 MB | 15.8 |
| **bucket-40**: Netfabb, 8.43M unique / 9.49M placed triangles, 144.0 MB, components, repeated items | 71.3 / 10.3 GB | 8.1 / 2.1 GB | 13.4 / 341 MB | 38.2 / 12.7 GB | 29.1 / 1.2 GB | 22.1 / 4.6 GB | 36.2 / 2.0 GB | 15.8 |
| **bucket-33**: Magics, 9.95M unique / 19.90M placed triangles, 320.3 MB, layered textures, repeated items | 206.5 / 19.8 GB | 24.0 / 4.4 GB | – | – | – | – | – | – |

### Load + write 3MF: seconds / peak memory

| File | Add-on (upstream master) | Add-on (this fork) | lib3mf 2.5 (Python) | trimesh 4.x | pymeshlab | Assimp 5.x CLI | OrcaSlicer 2.4.2 CLI | PrusaSlicer 2.9.6 CLI |
|---|---|---|---|---|---|---|---|---|
| **part-07**: Netfabb, 0.41M unique / 0.41M placed triangles, 7.0 MB, components | 5.2 / 865 MB | 2.1 / 500 MB | 1.0 / 100 MB | 3.1 / 713 MB | – | 0.5 (empty) / 251 MB | 3.4 / 195 MB | 2.6 |
| **bucket-04**: Netfabb, 1.21M unique / 1.21M placed triangles, 17.2 MB, colors, components | 16.9 / 1.8 GB | 5.0 / 711 MB | 3.2 / 108 MB | 9.0 / 1.9 GB | – | 1.5 (empty) / 681 MB | 12.2 / 427 MB | 6.8 |
| **bucket-01**: Netfabb, 2.59M unique / 3.89M placed triangles, 118.3 MB, textures, components, repeated items | 94.4 / 5.4 GB | 25.6 / 2.1 GB | 13.5 / 294 MB | 25.1 / 6.6 GB | – | 5.2 (empty) / 2.3 GB | 17.4 / 761 MB | 23.0 |
| **bucket-35**: Magics, 0.06M unique / 0.06M placed triangles, 0.6 MB, colors | 0.9 / 391 MB | 0.4 / 359 MB | 0.1 / 26 MB | 0.4 / 149 MB | – | 0.3 / 41 MB | 0.9 / 118 MB | 0.5 |
| **bucket-28**: Magics, 0.47M unique / 24.77M placed triangles, 12.9 MB, layered textures, repeated items | timeout | 5.8 / 996 MB | 1.8 / 78 MB | 3.5 / 859 MB | – | 104.1 / 4.0 GB | 454.3 / 407 MB | 97.9 |
| **bucket-34**: Magics, 2.72M unique / 16.19M placed triangles, 65.3 MB, layered textures, repeated items | 149.9 / 5.8 GB | 62.7 / 4.0 GB | 18.7 / 661 MB | 25.9 / 7.6 GB | – | 68.6 / 4.3 GB | 25.9 / 740 MB | 81.5 |
| **bucket-40**: Netfabb, 8.43M unique / 9.49M placed triangles, 144.0 MB, components, repeated items | 99.6 / 10.3 GB | 27.4 / 2.1 GB | 22.9 / 340 MB | 70.4 / 12.7 GB | – | 12.0 (empty) / 4.6 GB | 39.0 / 2.0 GB | 56.0 |
| **bucket-33**: Magics, 9.95M unique / 19.90M placed triangles, 320.3 MB, layered textures, repeated items | – | 129.8 / 9.3 GB | – | – | – | – | – | – |


## Texture tiling

MiniMagics 23.5 and SmartStream 2.0 repeat a texture outside its image whatever `tilestyle` says (`none` or
`clamp` included), so texture coordinates outside 0 to 1 show repeated image there. Found while testing Decal
Press (2026-11-26), which now keeps every texture coordinate inside the image.
