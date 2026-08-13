# svg2stl

`svg2stl` converts closed SVG paths into cutouts in a rectangular STL plate.
The result is intended for stencil making and other simple 3D-printing jobs
where a 2D design needs a physical thickness.

![Two simple SVG cutouts: a circle and a triangle](examples/simple_shapes.svg)

## Installation

Clone the repository and install it in a virtual environment:

```sh
git clone https://github.com/avipars/svg2stl.git
cd svg2stl
python -m venv .venv
python -m pip install -e .
```

On Windows, use `.venv\Scripts\python` in place of `python` after creating the
environment. On macOS and Linux, activate it with `source .venv/bin/activate`.

## Command line

Convert the included generic example into a 2 mm thick plate:

```sh
svg2stl examples/simple_shapes.svg --thickness 2 --output simple_shapes.stl
```

Curved SVG segments are approximated with straight edges. Increase
`--definition` for smoother curves at the cost of more triangles:

```sh
svg2stl examples/simple_shapes.svg --definition 16
```

Useful options:

- `--thickness`: extrusion height in the SVG coordinate unit
- `--definition`: samples used for each curved SVG segment
- `--padding`: plate margin as a fraction of the artwork size
- `--mesh-size`: explicit Gmsh element size override
- `--skip`: ignore a known number of unwanted leading contours
- `--show`: open the Gmsh graphical preview
- `--no-validate`: write without running the post-export mesh checks

By default, the output is written beside the SVG with the same base name. Use
`--output` to choose another location.

## Python API

```python
from svg2stl import analyze_stl, convert_svg_to_stl

output = convert_svg_to_stl(
    "examples/simple_shapes.svg",
    output_path="simple_shapes.stl",
    thickness=2.0,
    definition=12,
)

report = analyze_stl(output)
print(report)
assert report.printable
```

`convert_svg_to_stl` validates its output by default. Validation checks that the
mesh is watertight, consistently wound, manifold, free of degenerate or
duplicate triangles, and represents a positive-volume solid.

## Why face orientation matters

An STL can be watertight while still containing inconsistently oriented faces.
Every edge may belong to two triangles, but if neighbouring triangles traverse
their shared edge in the same direction, a slicer cannot reliably distinguish
inside from outside.

The converter therefore creates a true OpenCASCADE volume and calls Gmsh's
`setOutwardOrientation` for that volume after meshing. This explicitly points
the bottom, top, outside wall, and cutout walls away from the solid before the
STL is written. Post-export validation prevents this subtle defect from being
silently reintroduced.

## How conversion works

1. `svg.path` parses every SVG `<path>` element.
2. Lines use exact endpoints; arcs and Bezier curves are sampled into polygons.
3. A padded rectangle is built around all closed contours.
4. The contours become holes in an OpenCASCADE plane surface.
5. Gmsh extrudes the surface into a closed volume and triangulates it.
6. Boundary faces are oriented outward using the owning volume.
7. Trimesh checks the written STL for printing-related defects.

## SVG limitations

- Only closed `<path>` contours are converted.
- Every closed contour is treated as a cutout in the surrounding plate.
- SVG transforms and primitives such as `<rect>`, `<circle>`, and `<text>` are
  not applied. Convert them to paths in an SVG editor first.
- Fill rules, nested islands, and self-intersecting paths are not interpreted.
- The SVG coordinate unit becomes the STL model unit; most slicers interpret it
  as millimetres.

## Development and tests

Install the package with its test dependency and run pytest:

```sh
python -m pip install -e ".[test]"
python -m pytest
```

The tests use `examples/simple_shapes.svg` and verify the generated STL's
watertightness, winding, positive volume, edge manifoldness, triangle quality,
and thickness. A negative regression test reverses one box triangle to prove
that a watertight but inconsistently wound mesh is rejected.
