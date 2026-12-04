# Import and export benchmarks: what the numbers mean

Fork-only notes (branch `test-all-prs`), not part of any upstream PR. Written 2026-12-04 to answer questions after
a presentation of the cross-program timings. Older per-file numbers (Linux readers, peak memory) are in
[TESTING_AND_BENCHMARKS.md](TESTING_AND_BENCHMARKS.md#benchmarks-partial-run-still-in-progress-at-0342-remaining-files-to-be-added).

**Short version.** Import time follows the *structure* of a file far more than its triangle count. What matters
is how much geometry has to be parsed (distinct meshes, not placed copies), how many vertices each triangle brings
(shared or not), how many objects have to be created, and which material features are used. The published
"7 to 32 times faster" is a range over five real builds with different structures; on synthetic files the gap to
the current add-on runs from no difference (one mesh placed through components) to 50 times (one mesh placed by
many build items).

## 1. The five builds behind the published charts

The Workbench charts and the presentation use five real production builds. They stay private; this table
describes their structure only (corpus IDs as in TESTING_AND_BENCHMARKS.md). Timings: the Windows test VM
(24 threads, 64 GB), 2026-11-05, Blender 5.2.3, median of 2 to 3 runs.

| Chart label | Corpus ID | Writer | Build items | Distinct meshes | Unique / placed triangles | File | Materials | Fork import | Current add-on |
|---|---|---|---|---|---|---|---|---|---|
| 1.2 M | bucket-04 | Netfabb | 86 | 86 | 1.21 M / 1.21 M | 17.2 MB | per-face colors | 2.2 s | 14.6 s |
| 3.9 M | bucket-01 | Netfabb | 40 | 7 | 2.59 M / 3.89 M | 118.3 MB | 4 textures | 7.3 s | 63.0 s |
| 9.5 M | bucket-40 | Netfabb | 56 | 18 | 8.43 M / 9.49 M | 144.0 MB | none | 11.4 s | 94.4 s |
| 19.9 M | bucket-33 | Magics | 11 | 7 | 9.95 M / 19.90 M | 320.3 MB | 19 textures, layered | 36.1 s | 270.3 s |
| 24.8 M | bucket-28 | Magics | 642 | 6 | 0.47 M / 24.77 M | 12.9 MB | 21 textures, layered, transparent labels | 3.9 s | 123.3 s |

What the parts are: the 1.2 M build is a dense mix of 86 different mechanical and decorative parts, each wrapped
in its own component (Netfabb's habit). The 3.9 M build is 40 parts, some of them the same part placed up to
12 times, plus textured freeform parts. The 9.5 M build is 56 large organic uncolored parts with fine
perforations: nearly every triangle is unique. The 19.9 M build is 11 large, finely tessellated textured
figurines with label plates, most meshes used twice. The 24.8 M build is 642 small parts made from only 6 meshes,
one of them placed 210 times. (Pictures of the real builds exist locally for internal slides; they are not
published.)

**Why the fork takes 3.9 s for 24.8 M triangles but 11.4 s for 9.5 M.** The 24.8 M build holds only 0.47 M
triangles of distinct geometry: 642 build items point at 6 mesh objects. The fork parses each mesh once and lets
the 642 Blender objects share those 6 meshes (linked duplicates, the same thing Alt+D makes), so it does the work
of a 0.5 M triangle file plus 642 cheap objects and 21 textures. The 9.5 M build has 8.43 M distinct triangles,
18 times more geometry to read. Re-measured on the Linux workstation on 2026-12-04: 2.7 s for the 24.8 M build
(6 mesh datablocks behind 642 objects), 8.3 s for the 9.5 M build (18 meshes behind 56 objects). The current
add-on also parses each mesh once, but builds a full mesh copy for every build item that places it, so it creates
all 24.8 M triangles in Blender (123 s).

So the chart labels (placed triangles) are fair as "what ends up on the build plate" but misleading as "how much
work the reader does". Future charts should show both counts.

## 2. Structure benchmark: first slice (Blender only)

Synthetic files with the same total triangle count, about 1 M (Suzanne subdivided 5 times = 1,007,616 triangles; the sphere and grid 991,232),
written different ways by [`tests/benchmarks/make_structure_files.py`](../tests/benchmarks/make_structure_files.py),
which writes the XML directly so both add-ons read identical bytes. Timed by
[`tests/benchmarks/time_import.py`](../tests/benchmarks/time_import.py): a fresh Blender per run, the add-on's
`api.import_3mf()`, median of 3 runs. Linux workstation (104 threads), Blender 5.2.3, fork `test-all-prs` at
`ade3966` against upstream `master` at `b715c9a` (2026-11-14). Run-to-run spread was under 0.3 s (0.5 s for the
current add-on's texture file). "Warm" (a second import in the same session after clearing the scene) was within
0.15 s of cold for every file, so a warm Blender does not change the comparison; the first import of a session
pays no noticeable start-up cost.

| File | Structure | Fork | Current add-on | Ratio | Peak memory fork / current |
|---|---|---|---|---|---|
| a1 | Suzanne, one object | 1.03 s | 5.86 s | 5.7× | 534 / 1408 MB |
| a2 | UV sphere, one object, 991 k triangles | 0.98 s | 5.78 s | 5.9× | 523 / 1391 MB |
| a3 | noisy height-field grid, one object | 1.00 s | 5.73 s | 5.7× | 524 / 1391 MB |
| a4 | Suzanne as triangle soup (3 own vertices per triangle) | 2.04 s | 13.67 s | 6.7× | 803 / 3129 MB |
| a5 | Suzanne, 9 decimals instead of 4 (14.6 MB instead of 10.3) | 1.10 s | 6.17 s | 5.6× | |
| a6 | Suzanne, ZIP stored without compression (70 MB) | 0.91 s | 5.74 s | 6.3× | |
| b | 4 separate copies of 251 k | 1.05 s | 5.87 s | 5.6× | |
| b | 16 separate copies of 63 k | 2.36 s | 5.88 s | 2.5× | |
| b | 64 separate copies of 15.7 k | 2.13 s | 5.99 s | 2.8× | |
| b | 256 separate copies of 3.9 k | 2.45 s | 6.47 s | 2.6× | |
| b | 1024 separate copies of 968 | 3.39 s | 7.05 s | 2.1× | |
| c | one 251 k mesh, 4 build items | 0.56 s | 2.17 s | 3.9× | 389 / 657 MB |
| c | one 63 k mesh, 16 build items | 0.16 s | 1.32 s | 8.2× | |
| c | one 15.7 k mesh, 64 build items | 0.05 s | 1.23 s | 24.6× | |
| c | one 3.9 k mesh, 256 build items | 0.03 s | 1.51 s | 50× | |
| c | one 968 mesh, 1024 build items | 0.10 s | 2.33 s | 23× | |
| d | one 251 k mesh, 4 component wrappers (Netfabb style) | 0.58 s | 1.49 s | 2.6× | |
| d | one 63 k mesh, 16 component wrappers | 0.15 s | 0.36 s | 2.4× | |
| d | one 968 mesh, 1024 component wrappers | 0.14 s | 0.12 s | 0.9× | |
| e1 | Suzanne, per-triangle color group (8 colors) | 1.22 s | 8.75 s | 7.2× | |
| e2 | Suzanne, 1024² texture with UVs | 2.31 s | 16.57 s | 7.2× | 786 / 2354 MB |
| e3 | Suzanne, layered: color group + texture (`m:multiproperties`) | 3.29 s | 11.51 s* | 3.5× | 1102 / 2156 MB |
| f | 15.7 k triangles and 2000 metadata entries | 0.08 s | 0.10 s | 1.2× | |

\* The current add-on reads `<multi>` only in the core namespace, so it found no layers in this file (written with
`m:multi`, as Netfabb and Magics write it) and gave every triangle the default material. Its time here is for less
work than the fork did.

What this shows:

- **Shape doesn't matter; vertex sharing does.** Suzanne, a sphere and a height field with the same triangle
  count take the same time in both add-ons. A parser sees numbers, not shapes. A triangle soup, where every
  triangle brings its own three vertices (some writers do this), doubles the time, because there are 6 times as
  many vertices to read.
- **File size and compression barely matter.** More decimals (+40 % bytes) cost 7 %; an uncompressed ZIP 7 times
  bigger is slightly faster (no inflating). Megabytes are a poor predictor; vertex and triangle counts are good.
- **One big mesh vs many separate copies:** the opposite of the guess in the question. The fork's lead is largest
  on one big mesh (5.7×) and shrinks to 2 to 3× when the same triangles are split into 16 to 1024 separate
  objects. The fork reads big meshes in worker processes on several cores (from about 64 MB of mesh XML); small
  objects are read one by one on one core, and every Blender object has a fixed cost.
- **Instances are where the biggest differences are, and they depend on *how* the file instances.** One mesh
  placed by many build items (Magics style): the fork shares one mesh and finishes in 0.03 to 0.56 s; the current
  add-on makes a copy per item (4 to 50× slower). One mesh placed through component wrappers (Netfabb style): the
  current add-on already shares the mesh, so both are fast and close.
- **Materials widen the gap** to about 7× for colors and textures, because the current add-on resolves materials
  triangle by triangle. Layered materials are the fork's slowest path per triangle (it builds the layers as a
  node tree and per-vertex property lookups), still 3.5× ahead of a reader that skips the layers.
- **Metadata** is noise at any realistic amount.

## 3. Plan for a robust cross-program benchmark

The first slice above covers the Blender add-ons on Linux. The full plan runs the same matrix through every
program on the test VM. Planned, not done:

**Files** (all synthetic, generated, publishable; scripts in `tests/benchmarks/`):

| Axis | Levels | Why |
|---|---|---|
| Total placed triangles | 0.1 M, 1 M, 10 M, 30 M | Scaling; where programs fall over |
| Split | 1 object; 4, 16, 64, 256, 1024 separate copies | Per-object cost |
| Instancing | copies vs build items vs component wrappers vs nested components (Rhino style) | The largest single effect, handled differently by every reader |
| Unique share | 100 %, 50 %, 2 % of placed triangles unique | Matches real builds (2 % to 100 % here) |
| Vertex sharing | welded vs triangle soup | 2× effect |
| Shape | Suzanne, sphere, height field (control) | Confirms shape doesn't matter in other readers too |
| Number format | 4 vs 9 decimals; ZIP stored vs deflate | File size without more geometry |
| Materials | none, whole-object base material, per-face color group, per-vertex color group, 1 texture, 20 textures, layered (color + texture, texture + texture with alpha), composite | Cost per feature, and which readers skip features (a fast reader that drops layers isn't faster) |
| Texture size | 1 K, 4 K, 8 K images | Image decoding vs geometry |
| Metadata and extras | 0 vs 2000 entries, thumbnail, attachments | Expected noise; checking |
| Several model files | Production extension `p:path` | Some readers refuse these |

**Method:**

- One machine for everything (the VM, 24 threads, 64 GB), one program at a time, nothing else running.
- Fresh process per run: cold. Plus a warm run (second file in the same session) for the programs where that is
  the real workflow (Netfabb, Magics, Houdini).
- At least 3 runs; report the median and the spread. GUI programs: subtract a small-file baseline (start-up and
  dialog), screenshot the result as proof, as in the 2026-11-05 run.
- Record what each reader actually produced: placed triangle count, number of parts, which materials show. A
  reader that skips a feature gets a footnote, not a win.
- Peak memory, since SmartStream ran out of 64 GB on a file the fork reads in under 1 GB.
- Report time per million *unique* triangles alongside time per file, and chart against both counts.
- Houdini: time `hdk_read3mf` with the Read button and the cook separately (the 2026-11-05 harness pressed Read and
  then forced a cook; whether that reads the file twice is not known), and with Only Geometry on and off.
- Ask Calvin before publishing anything from the Netfabb 2027 trial.

**Aggregate score:** geometric mean of (program time ÷ fork time) over every file the program read correctly, with
the count of files it refused, failed or read incompletely shown next to it. A geometric mean stops one extreme
file (50×) from dominating.

## 4. Why the fork is faster: program by program

Score: geometric mean of (program time ÷ fork time) over the five builds above, import, VM, 2026-11-05. Higher means
slower than the fork. "Code" means read in the source; "black box" means inferred from timings and behavior only.

| Program | Import score | Export score | Behavior | Why the fork is faster | Basis |
|---|---|---|---|---|---|
| Current Blender add-on (upstream `master`) | 10.2× (6.6 to 31.6) | 1.8× on 3 builds; the 2 largest unfinished after 30 min | Full Materials support except layered textures (first layer only, and `m:multi` not found); shares meshes only for component wrappers | Parses every vertex and triangle as an XML element in Python; resolves materials per triangle; copies the mesh for every build item that places it; one process. The fork parses vertex and triangle blocks with a few numpy calls, resolves each distinct property once, uses worker processes for big meshes, shares meshes between build items | Code |
| Netfabb 2021.1 | 4.8× (2.5 to 11.8) | 6.0× (2.9 to 59) | One layer of layered textures; components become groups | Per-part work: its time follows the number of parts (46 s for 642 small parts of 6 meshes, about the same as 56 large parts of 8.4 M unique triangles). Likely builds and checks a full part per build item | Black box |
| MiniMagics 23.5 | 3.4× (2.5 to 4.7) | 4.8× on 4 builds | Blends layered textures; writes one file per part | About 9 s whatever the build, even for 642 parts: looks like a fixed overhead and mesh reuse for repeated items. Slower per unique triangle on big unique meshes (38 s for 8.4 M) | Black box |
| SmartStream 3D Build Manager 2.0 | 8.1× on 4 builds | can't write 3MF | One layer of layered textures | Ran out of 64 GB on the 24.8 M build, which the fork reads in 0.7 GB: it expands every placed copy into full geometry, and uses a lot of memory per triangle | Black box |
| Rhino 8 | 3.9× on 3 builds | 2.4× on 3 builds | One layer; build items become meshes, components blocks | Didn't finish the two largest (layered, many textures) in 25 min | Black box |
| 3D Builder | 4.8× on 3 builds | 2.6× on 3 builds | Blends layered textures | Refused the two largest | Black box |
| Houdini 20.5, Palace3D `hdk_read3mf` | 5.0× (3.5 to 11.3) | 6.5× (2.5 to 131) | Blends layers in linear light; no composite materials, no `multiply` blend, root model file only | Reads the whole XML into a tinyxml2 document tree first, then walks it; merges every build item and component into one geometry, so every placed copy becomes real primitives with per-primitive attributes (`object_id`, `mesh_name`, color); no sign of multithreading in the plugin | Help page and the plugin binary (libraries it links); source not available here |

The fork's own export is fast mostly because Standard mode writes each shared mesh once (the 24.8 M build exports
in 3.6 s to a 14.8 MB file) and formats vertex and triangle blocks with numpy instead of per-element strings.

## 5. A hand benchmark from earlier, squared with these

Calvin's earlier hand-timed test on one 16 MB sample file: Houdini `hdk_read3mf` 2.8 s, the old Read3mf never
finished, Netfabb 2021 6.1 s, 3D Builder 5.8 s, 3D Viewer 5.8 s, the Blender add-on (upstream at the time) 8.3 s.
The closest file in the published set is the 1.2 M build (17.2 MB): Netfabb 5.6 s, Houdini 7.6 s, 3D Builder
10.8 s, current add-on 14.6 s, fork 2.2 s.

- **Netfabb agrees** (6.1 s vs 5.6 s), so the machines are comparable.
- **Houdini, 3D Builder and the add-on were all about twice as fast on the hand-timed file** as on the 1.2 M
  build. That points at the file: the same megabytes can be very different work (section 2: a soup file takes
  twice as long as a welded one; 86 separate objects with per-face colors cost more than a few big plain ones).
  The 1.2 M build is 86 objects in 86 component wrappers with per-face colors; Houdini adds a color and two
  attributes to every primitive.
- **Houdini relative to Netfabb:** 2.2× faster on the hand-timed file, 0.7× to 1.1× of Netfabb on the five builds.
  Possible reasons, untested: the file's structure (above), a different Read3mf build, or the harness (Read button
  plus a forced cook, see section 3).
- **3D Viewer** couldn't be installed on the VM (no Store package), so it isn't in the charts.
- To settle it: run the hand-timed file through the same harness, and time Houdini with Only Geometry on.

## 6. How much of the 3MF specification each program handles

"Yes" = read and shown/kept; "kept" = carried through import and export but not shown; "ignored" = read past
with a warning; "refused" = file not opened. Sources: **v** verified on test files (this page,
TESTING_AND_BENCHMARKS.md, 3MF Zoo), **c** read in code, **d** from the program's documentation, **?** not known.

| Feature | This fork | Current add-on | Houdini Read3mf | Netfabb 2021 | MiniMagics 23.5 | SmartStream 2.0 | 3D Builder | Rhino 8 |
|---|---|---|---|---|---|---|---|---|
| Core: mesh, units, build item transforms | yes v | yes v | yes d | yes v | yes v | yes v | yes v | yes v |
| Core: components | yes, as parent and children v | yes v | merged into one geometry d | as groups v | one part v | one part v | yes v | blocks v |
| Repeated objects shared, not copied | build items and components v c | components only c | no, copied d | ? | likely (timing) | no (out of memory) | ? | ? |
| Core: model metadata | kept, with namespaces v | read c | 5 known names as attributes v | ? | dropped v | n/a | n/a | namespace damaged v |
| Object and item metadatagroup | kept v | ? | dropped v | ? | dropped v | n/a | n/a | dropped v |
| Base materials | yes v | yes v | yes d | yes v | yes v | per face only v | yes v | grey v |
| Color groups (flat, per vertex) | yes v | yes c | yes d | yes v | yes v | yes v | yes v | per vertex v |
| Color alpha | yes c | yes c | yes d | ignored v | ignored v | ignored v | ignored v | ? |
| Texture 2D | yes v | yes c | yes d | yes v | yes v | yes v | yes v | yes v |
| Texture tile style | yes c | kept c | ? | ? | always repeats v | always repeats v | ? | ? |
| Texture filter | ? | ? | ignored, warning d | ? | ? | ? | ? | ? |
| Multiproperties (layered), `mix` | blended in a node tree; Flatten on export v | first layer only; `m:multi` not found c | blended in linear light d | one layer v | blended v | one layer v | blended v | one layer v |
| Multiproperties `multiply` | yes c | no c | refuses d | writes it on export v | ? | ? | ? | ? |
| Composite materials | kept, not shown c | kept, not shown c | ignored (or refuses inside a layer) d | ? | ? | ? | ? | ? |
| PBR display properties | ? | ? | ? | yes v | ? | grey v | yes v | ? |
| Production: several model files (`p:path`) | yes c | yes c | refuses d | ? | ? | ? | ? | ? |
| Production: UUIDs | kept and written c | written in Orca mode c | ? | written v | ? | ? | ? | ? |
| Triangle sets | yes c | yes c | ? | ? | ? | ? | ? | ? |
| Thumbnail | written v | written (missing image bug) v | ? | written v | not written v | n/a | ? | ? |
| Slice extension | ignored, warning c | ignored, warning c | ignored, warning d | ? | ? | ? | ? | ? |
| Beam lattice | ignored (mesh part only), warning c | same c | ignored, warning d | ? | ? | ? | ? | ? |
| Volumetric, displacement | ignored, warning c | same c | ignored, warning d | ? | ? | ? | ? | ? |
| Secure content (encrypted parts) | not supported c | not supported c | ? | ? | ? | ? | ? | ? |
| Degenerate triangles | reads v | ? | ? | refuses v | ? | refuses v | ? | ? |

Why the fork ignores some extensions: Slice, Beam Lattice, Volumetric and Displacement describe geometry that is not
a triangle mesh (stacks of contours, beams, voxel fields, displacement maps); Blender could represent them, but no
file in the MJF corpus uses them, so they have not been worth the work. Secure content needs key handling the
add-on doesn't have. Gaps marked ? are on the list for the cross-program run in section 3.

## Reproduce

```
blender --background --factory-startup -noaudio --python tests/benchmarks/make_structure_files.py -- OUT_DIR
blender --background --factory-startup -noaudio --python tests/benchmarks/time_import.py -- ADDON_PARENT OUT_DIR/a1-suzanne-1x1007k.3mf
```

`ADDON_PARENT` is a folder holding `io_mesh_3mf` (for example a worktree of `upstream/master`), so one script times
any version.
