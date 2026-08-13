"""Convert closed SVG paths into a printable STL stencil plate.

Each closed SVG contour becomes a hole in a surrounding rectangular plate. The
plate is extruded into a real OpenCASCADE volume, meshed, oriented outwards, and
validated before the STL is returned to the caller.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path
from xml.dom import minidom

import gmsh
import numpy as np
import trimesh
from svg.path import Close, Line, Move, parse_path


@dataclass(frozen=True)
class MeshReport:
    """Mesh properties that determine whether a slicer can identify a solid.

    Watertightness alone is not sufficient: a closed surface can still contain
    inconsistently wound faces. ``printable`` therefore checks topology,
    orientation, degeneracy, duplicates, and positive volume together.
    """

    vertices: int
    faces: int
    boundary_edges: int
    non_manifold_edges: int
    degenerate_faces: int
    duplicate_faces: int
    watertight: bool
    winding_consistent: bool
    is_volume: bool
    signed_volume: float
    extents: tuple[float, float, float]

    @property
    def printable(self) -> bool:
        """Return whether the mesh passes all printing checks used here."""
        return (
            self.watertight
            and self.winding_consistent
            and self.is_volume
            and self.boundary_edges == 0
            and self.non_manifold_edges == 0
            and self.degenerate_faces == 0
            and self.duplicate_faces == 0
            and self.signed_volume > 0
        )


def _same_point(a, b, atol=1e-9):
    """Compare sampled SVG points while allowing harmless float noise."""
    return bool(np.allclose(a, b, atol=atol, rtol=0))


def _finish_contour(points):
    """Remove sampling duplicates and return an implicitly closed polygon."""
    cleaned = []
    for point in points:
        if not cleaned or not _same_point(cleaned[-1], point):
            cleaned.append(point)

    # Close commands often repeat the first point. Gmsh closes the wire itself,
    # so retaining that duplicate would create a zero-length final edge.
    while len(cleaned) > 1 and _same_point(cleaned[0], cleaned[-1]):
        cleaned.pop()

    # A contour needs at least three distinct points to enclose an area.
    return np.asarray(cleaned, dtype=float) if len(cleaned) >= 3 else None


def parse_svg_contours(svg_path, definition=12, skip=0):
    """Read all usable closed ``<path>`` contours from an SVG file.

    Lines need only their exact endpoint. Curves and arcs are sampled because
    Gmsh and STL ultimately operate on polygons and triangles, not SVG curves.
    Open paths are ignored because they cannot define a cutout.
    """
    if definition < 1:
        raise ValueError("definition must be at least 1")
    if skip < 0:
        raise ValueError("skip cannot be negative")

    document = minidom.parse(str(svg_path))
    try:
        path_data = [
            node.getAttribute("d")
            for node in document.getElementsByTagName("path")
            if node.getAttribute("d").strip()
        ]
    finally:
        document.unlink()

    if not path_data:
        raise ValueError("No SVG <path> with a d attribute was found")

    contours = []
    for data in path_data:
        points = []
        for segment in parse_path(data):
            if isinstance(segment, Move):
                # A Move starts a subpath but does not draw an edge.
                points = [[segment.end.real, segment.end.imag]]
                continue

            samples = 1 if isinstance(segment, (Line, Close)) else definition
            for t in np.linspace(0.0, 1.0, samples + 1)[1:]:
                point = segment.point(float(t))
                points.append([point.real, point.imag])

            if isinstance(segment, Close):
                contour = _finish_contour(points)
                if contour is not None:
                    contours.append(contour)
                points = []

    # Some SVG exporters add unwanted contours before the useful artwork. This
    # retains the original package's ``skip`` escape hatch for those files.
    contours = contours[skip:]
    if not contours:
        raise ValueError("No usable closed contours remain after skip")
    return contours


def analyze_stl(stl_path, degenerate_threshold=1e-8):
    """Inspect an STL for common topology and face-orientation defects."""
    # STL repeats coordinates for each triangle. Processing merges coincident
    # vertices so adjacency and edge ownership describe the actual surface.
    mesh = trimesh.load_mesh(stl_path, process=True)
    if not isinstance(mesh, trimesh.Trimesh):
        raise ValueError(f"Expected one STL mesh, got {type(mesh).__name__}")

    # A closed 2-manifold uses every unique edge exactly twice. One owner marks
    # a boundary; three or more owners mark non-manifold geometry.
    edge_counts = np.bincount(mesh.edges_unique_inverse)

    # Sorting vertex IDs makes duplicate detection independent of face winding.
    sorted_faces = np.sort(mesh.faces, axis=1)
    _, face_counts = np.unique(sorted_faces, axis=0, return_counts=True)

    return MeshReport(
        vertices=len(mesh.vertices),
        faces=len(mesh.faces),
        boundary_edges=int(np.count_nonzero(edge_counts == 1)),
        non_manifold_edges=int(np.count_nonzero(edge_counts > 2)),
        degenerate_faces=int(
            np.count_nonzero(mesh.area_faces < float(degenerate_threshold))
        ),
        duplicate_faces=int(np.sum(np.maximum(face_counts - 1, 0))),
        watertight=bool(mesh.is_watertight),
        winding_consistent=bool(mesh.is_winding_consistent),
        is_volume=bool(mesh.is_volume),
        signed_volume=float(mesh.volume),
        extents=tuple(float(value) for value in mesh.extents),
    )


def validate_stl(stl_path, degenerate_threshold=1e-8):
    """Return a mesh report, or explain why an STL is unsafe to slice."""
    report = analyze_stl(stl_path, degenerate_threshold=degenerate_threshold)
    if report.printable:
        return report

    failures = [
        f"{name}={getattr(report, name)}"
        for name in ("watertight", "winding_consistent", "is_volume")
        if not getattr(report, name)
    ]
    failures.extend(
        f"{name}={getattr(report, name)}"
        for name in (
            "boundary_edges",
            "non_manifold_edges",
            "degenerate_faces",
            "duplicate_faces",
        )
        if getattr(report, name) != 0
    )
    if report.signed_volume <= 0:
        failures.append(f"signed_volume={report.signed_volume}")
    raise ValueError("STL mesh validation failed: " + ", ".join(failures))


def convert_svg_to_stl(
    svg_path,
    thickness=1.0,
    definition=5,
    skip=0,
    show=False,
    output_path=None,
    padding=0.1,
    mesh_size=None,
    validate=True,
):
    """Create a rectangular plate with the SVG contours as cutouts."""
    svg_path = Path(svg_path)
    if not svg_path.is_file():
        raise FileNotFoundError(svg_path)
    if thickness <= 0:
        raise ValueError("thickness must be greater than 0")
    if padding < 0:
        raise ValueError("padding cannot be negative")

    contours = parse_svg_contours(svg_path, definition=definition, skip=skip)
    all_points = np.vstack(contours)

    # Build a plate around the complete artwork rather than assuming SVG paths
    # begin at the origin or use only positive coordinates.
    low = all_points.min(axis=0)
    high = all_points.max(axis=0)
    span = high - low
    pad = np.where(span > 0, span * padding, 1.0)
    low -= pad
    high += pad

    width, height = high - low
    if mesh_size is None:
        # Resolve both the smaller plate dimension and its comparatively thin
        # side walls without forcing callers to understand Gmsh sizing.
        mesh_size = max(min(width, height) / 18.0, thickness / 3.0)
    if mesh_size <= 0:
        raise ValueError("mesh_size must be greater than 0")

    outer = np.array(
        [
            [low[0], low[1]],
            [high[0], low[1]],
            [high[0], high[1]],
            [low[0], high[1]],
        ]
    )

    output_path = Path(output_path) if output_path else svg_path.with_suffix(".stl")
    output_path.parent.mkdir(parents=True, exist_ok=True)

    # Gmsh uses process-global state, so finalization belongs in a finally block
    # even when malformed input causes geometry creation or meshing to fail.
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("svg_to_stl")
        factory = gmsh.model.occ

        def add_loop(points):
            """Create one closed OpenCASCADE wire from ordered XY points."""
            point_tags = [
                factory.addPoint(float(x), float(y), 0.0, mesh_size)
                for x, y in points
            ]
            line_tags = [
                factory.addLine(point_tags[i], point_tags[(i + 1) % len(point_tags)])
                for i in range(len(point_tags))
            ]
            return factory.addCurveLoop(line_tags)

        # The first loop is the outside of the plate; later loops are holes.
        outer_loop = add_loop(outer)
        hole_loops = [add_loop(contour) for contour in contours]
        surface = factory.addPlaneSurface([outer_loop, *hole_loops])

        # Retain the volume tag: it is the reliable source of truth for deciding
        # which direction every boundary face should point.
        extruded = factory.extrude([(2, surface)], 0.0, 0.0, float(thickness))
        volume_tags = [tag for dimension, tag in extruded if dimension == 3]
        if not volume_tags:
            raise RuntimeError("Gmsh did not create a closed volume")

        # Publish queued OpenCASCADE edits before asking Gmsh to mesh the model.
        factory.synchronize()
        gmsh.model.mesh.generate(3)

        # This is the slicer fix. Without explicit volume-based orientation,
        # Gmsh can write the bottom and top triangles with the same +Z winding.
        # The shell is then watertight but has no consistent inside and outside.
        for volume_tag in volume_tags:
            gmsh.model.mesh.setOutwardOrientation(volume_tag)

        gmsh.write(str(output_path.resolve()))
        if show:
            gmsh.fltk.run()
    finally:
        gmsh.finalize()

    resolved_path = output_path.resolve()
    if validate:
        # Report a malformed result here instead of letting a slicer fail later
        # with a much less useful symptom.
        validate_stl(resolved_path)
    return resolved_path


def main(argv=None):
    """Run the command-line interface over the same tested Python API."""
    parser = argparse.ArgumentParser(description="Convert an SVG into a printable STL")
    parser.add_argument("svg_path", help="path to an SVG file")
    parser.add_argument("-t", "--thickness", type=float, default=1.0)
    parser.add_argument("-d", "--definition", type=int, default=5)
    parser.add_argument("-s", "--skip", type=int, default=0)
    parser.add_argument("-o", "--output", help="output STL path")
    parser.add_argument("--padding", type=float, default=0.1)
    parser.add_argument("--mesh-size", type=float)
    parser.add_argument("--show", action="store_true")
    parser.add_argument("--no-validate", action="store_true")
    args = parser.parse_args(argv)

    output = convert_svg_to_stl(
        svg_path=args.svg_path,
        thickness=args.thickness,
        definition=args.definition,
        skip=args.skip,
        show=args.show,
        output_path=args.output,
        padding=args.padding,
        mesh_size=args.mesh_size,
        validate=not args.no_validate,
    )
    print(output)


if __name__ == "__main__":
    main()
