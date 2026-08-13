"""End-to-end tests for SVG parsing, STL topology, and face orientation."""

from pathlib import Path

import numpy as np
import pytest
import trimesh

from svg2stl import analyze_stl, convert_svg_to_stl, parse_svg_contours, validate_stl


PROJECT_ROOT = Path(__file__).parents[1]
EXAMPLE_SVG = PROJECT_ROOT / "examples" / "simple_shapes.svg"


def test_simple_example_is_an_outward_oriented_volume(tmp_path):
    """The generic circle-and-triangle example must be safe to slice."""
    output = convert_svg_to_stl(
        EXAMPLE_SVG,
        output_path=tmp_path / "simple_shapes.stl",
        thickness=2.0,
        definition=12,
    )

    report = analyze_stl(output)

    # Keep the individual assertions so a failure names the exact regression.
    assert report.printable
    assert report.watertight
    assert report.winding_consistent
    assert report.is_volume
    assert report.boundary_edges == 0
    assert report.non_manifold_edges == 0
    assert report.degenerate_faces == 0
    assert report.duplicate_faces == 0
    assert report.signed_volume > 0
    assert np.isclose(report.extents[2], 2.0)


def test_parser_reads_every_closed_example_contour():
    """Separate SVG path elements should all become plate cutouts."""
    contours = parse_svg_contours(EXAMPLE_SVG, definition=8)

    assert len(contours) == 2
    assert all(len(contour) >= 3 for contour in contours)


def test_validator_rejects_inconsistent_face_winding(tmp_path):
    """Watertightness must not hide one incorrectly oriented triangle."""
    mesh = trimesh.creation.box(extents=(2.0, 2.0, 2.0))
    mesh.faces[0] = mesh.faces[0][::-1]
    output = tmp_path / "flipped_face.stl"
    mesh.export(output)

    with pytest.raises(ValueError, match="winding_consistent=False"):
        validate_stl(output)
