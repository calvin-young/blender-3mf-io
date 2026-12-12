# Part file or print file: what Export As writes

**Export As** in the export dialog picks one of two kinds of 3MF. Both write the same meshes, colors and textures;
they differ in how the parts are arranged.

| | A Part File | A Print File (PBF) |
|---|---|---|
| Meant for | one part: a library part, or a part sent to someone to place in their own build | a whole build, ready for the printer, with every part where it belongs |
| Build items | one, for the whole file | one per part |
| Your objects become | components of one part object, named after the file | parts of their own, each keeping its name |
| Placement | each object's position and rotation go into its component, relative to the part | each part's position and rotation go into its build item, as in the scene |
| Centering | **Center** (on by default): the part is centered on the origin in X and Y with its lowest point at Z=0; off keeps it where it is in the scene | never: parts stay where they are, so a packed build comes back packed |
| Readers count it as | one part (SmartStream, MiniMagics); a group in Netfabb | as many parts as build items |
| What counts as a part | everything exported | **Parts**: an object and everything parented to it (One per Object), or every mesh (One per Mesh) |

In both, linked duplicates (Alt+D) are written once and placed several times, units are baked into the vertices
(1 unit = 1 mm by default), and each object's metadata travels with its object.

A print file for **Orca / Bambu** or **Prusa / SuperSlicer** is a slicer project instead: parts centered on that
slicer's bed, colors as filaments, and the slicer's own settings files.

The dialog starts at **A Print File** when the export has more than one part (a packed build, say), since a part
file would merge and center them; with one part it starts at your default. A choice you make holds for the session.

**Custom** shows every option, including **Layout** (One Part in One File, Separate Parts in One File, One File per
Part), which is what Export As sets for you. Other programs don't all read components alike: see
[how readers count parts](TESTING_AND_BENCHMARKS.md#how-readers-count-parts).

An example: two linked copies of a bracket at X = 50 and X = 80. The part file has one build item whose part holds
two components at X = -15 and X = +15 (centered); the print file has two build items at X = 50 and X = 80.
