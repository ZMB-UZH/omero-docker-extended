"""Verify the energies and intensities that feed the SEM-EDX table and figure."""

from io import BytesIO

import pytest

from omeroweb_import.services.omero import sem_edx_parser as edx


def _write(tmp_path, header, data):
    """Inputs: EMSA fields and measurements. Output: synthetic spectrum file."""
    path = tmp_path / "spectrum.txt"
    path.write_text(
        f"#TITLE : sample\n{header}\n#SPECTRUM : data\n{data}\n#ENDOFDATA : end\n",
        encoding="utf-8",
    )
    return path


@pytest.mark.parametrize(
    "packing", ["4\n8\n12\n16\n20", "4, 8, 12,\n16, 20,", "4 8 12 16 20"]
)
@pytest.mark.parametrize("offset", ["#OFFSET: -250", "#CHOFFSET: 2"])
def test_counts_use_channel_index_not_line_number(tmp_path, packing, offset):
    """Inputs: equivalent Y layouts. Output: all channels in calibrated keV."""
    path = _write(
        tmp_path,
        f"#DATATYPE: Y\n#NPOINTS: 5.\n#XUNITS: eV\n#XPERCHAN: 125\n{offset}",
        packing,
    )
    assert edx.parse_emsa_file(path)["spectrum"] == [
        (-0.25, 4),
        (-0.125, 8),
        (0, 12),
        (0.125, 16),
        (0.25, 20),
    ]


def test_explicit_coordinates_override_linear_scale(tmp_path):
    """Inputs: nonuniform XY energies. Output: original pairs converted only once."""
    path = _write(
        tmp_path,
        "#DATATYPE: XY\n#XPERCHAN: 100\n#OFFSET: 77\n#XUNITS: Energy (eV)\n#NPOINTS: 3",
        "5e2,1.1e2, 1250, 30\n3250, -4",
    )
    assert edx.parse_emsa_file(path)["spectrum"] == [(0.5, 110), (1.25, 30), (3.25, -4)]


def test_channel_offset_is_secondary_to_explicit_origin(tmp_path):
    """Inputs: measured origin plus rounded channel. Output: original calibration."""
    path = _write(
        tmp_path,
        "#datatype: y\n#offset: 0.125\n#xperchan: 0.25\n#choffset: 0\n#xunits: keV",
        "10,20,30",
    )
    assert edx.parse_emsa_file(path)["spectrum"] == [
        (0.125, 10),
        (0.375, 20),
        (0.625, 30),
    ]


@pytest.mark.parametrize(
    ("header", "data"),
    [
        ("#DATATYPE: Y\n#XUNITS: eV\n#OFFSET: 2", "1, 2"),
        ("#DATATYPE: Y\n#XUNITS: eV\n#XPERCHAN: 2", "1, 2"),
        ("#DATATYPE: Y\n#XPERCHAN: 0\n#OFFSET: 0\n#XUNITS: keV", "1, 2"),
        ("#DATATYPE: Y\n#XPERCHAN: 1\n#OFFSET: 0", "1, 2"),
        ("#DATATYPE: Y\n#XPERCHAN: 1\n#OFFSET: 0\n#XUNITS: keV", "1, ,2"),
        ("#DATATYPE: Y\n#XPERCHAN: 1\n#OFFSET: 0\n#XUNITS: keV", "1, nope, 3, 4"),
        ("#DATATYPE: XY\n#XUNITS: nm", "1,2"),
        ("#DATATYPE: XY\n#XUNITS: keV\n#NPOINTS: 2", "1,2"),
        ("#DATATYPE: XY\n#XUNITS: keV", "1,2,3"),
        ("#DATATYPE: XY\n#XUNITS: keV", "1,2\nnan,0"),
        ("#DATATYPE: XY\n#XUNITS: keV", "1,2\n2,1e500"),
        ("#DATATYPE: other", "1,2"),
    ],
)
def test_incomplete_or_uncalibrated_data_never_produces_a_partial_table(
    tmp_path, header, data
):
    """Inputs: ambiguous measurements. Output: no invented or shifted points."""
    assert edx.parse_emsa_file(_write(tmp_path, header, data))["spectrum"] == []


def test_old_export_without_axis_headers_stays_in_kev(tmp_path):
    """Inputs: legacy pair export. Output: unchanged energy and signal values."""
    path = _write(tmp_path, "##OXINSTLABEL: 8, 0.525, O", "0.5, 4\n0.525, 10")
    assert edx.parse_emsa_file(path)["spectrum"] == [(0.5, 4), (0.525, 10)]


def test_plot_keeps_negative_signal_and_declared_units(tmp_path, monkeypatch):
    """Inputs: baseline-corrected data. Output: no clipping or invented rate."""
    path = _write(
        tmp_path, "#DATATYPE: XY\n#XUNITS: keV\n#YUNITS: Counts", "1,-5\n2,10"
    )
    figures = []
    monkeypatch.setattr(edx.plt, "close", figures.append)
    edx.create_edx_spectrum_plot(path, output_stream=BytesIO())
    axes = figures[0].axes[0]
    assert axes.get_ylim()[0] <= -5
    assert axes.get_ylabel() == "Counts"
    assert axes.get_xlabel() == "keV"


@pytest.mark.parametrize("peaks", [[0.52], [0.51, 0.53]])
def test_single_effective_label_needs_no_crossover(tmp_path, peaks):
    """Inputs: one peak or two that merge. Output: complete, readable plot."""
    path = _write(
        tmp_path,
        "\n".join(f"##OXINSTLABEL: 8, {p}, O" for p in peaks),
        "0.5, 1\n0.52, 12\n0.55, 1",
    )
    buf = BytesIO()
    assert edx.create_edx_spectrum_plot(path, output_stream=buf)
    assert buf.getvalue().startswith(b"\x89PNG")


@pytest.mark.parametrize(("unit", "energy"), [("meV", 1e-6), ("MeV", 1e3)])
def test_energy_prefixes_are_case_sensitive(tmp_path, unit, energy):
    """Inputs: milli- and mega-electron volts. Output: distinct calibrated keV."""
    path = _write(tmp_path, f"#DATATYPE: XY\n#XUNITS: {unit}", "1, 23")
    assert edx.parse_emsa_file(path)["spectrum"] == [(energy, 23)]


def test_reject_ambiguous_or_truncated_spectra(tmp_path, monkeypatch):
    """Inputs: contradictory fields and oversized data. Output: no partial results."""
    monkeypatch.setenv(edx.SEM_EDX_MAX_SPECTRUM_POINTS_ENV, "2")
    for header, data in (
        ("#XUNITS: keV\n#XUNITS: eV", "1,2"),
        ("#ENDOFDATA: end", "1,2"),
        ("#DATATYPE: XY", "1,2,3,4,5,6"),
    ):
        assert not edx.parse_emsa_file(_write(tmp_path, header, data))["spectrum"]


def test_descending_xy_plot_retains_order_and_finds_the_correct_peak(
    tmp_path, monkeypatch
):
    """Inputs: a descending energy scan. Output: unaltered samples and correct label."""
    path = _write(tmp_path, "##OXINSTLABEL: 8, 0.525, O", "0.61,1\n0.525,14\n0.45,3")
    figures = []
    monkeypatch.setattr(edx.plt, "close", figures.append)
    edx.create_edx_spectrum_plot(path, output_stream=BytesIO())
    axes = figures[0].axes[0]
    assert list(axes.lines[0].get_xdata()) == [0.61, 0.525, 0.45]
    assert axes.texts[0].xy == (0.525, 14)


@pytest.mark.parametrize("count", [2, 8, 64])
def test_label_placement_is_independent_and_respects_crowded_axes(count):
    """Inputs: closely spaced lines. Output: no overlap, clipping, or shared RNG state."""
    from itertools import combinations
    from types import SimpleNamespace
    import random

    specs = []
    for i in range(count):
        x = 50 + 6 * (i % 8) + (i // 8) * 125
        specs.append(
            dict(
                id=i,
                x_peak=x,
                y_peak=240,
                width=28,
                height=22,
                peak_energies=[x],
                spectrum_y=240,
            )
        )
    axes = edx.BBox(0, 0, 1150, 650)
    transform = SimpleNamespace(transData=SimpleNamespace(transform=lambda xy: xy))
    before = random.getstate()
    results = []
    for _ in range(2):
        placer = edx.GeneticLabelPlacer(
            specs, axes, transform, population_size=8, elite_size=2, generations=8
        )
        solved = placer.evolve()
        results.append([(g.label_id, g.x, g.y) for g in solved.genes])
    assert random.getstate() == before
    assert results[0] == results[1]
    assert [idx for idx, _, _ in results[0]] == list(range(count))
    boxes = [edx.BBox(x - 14, y - 11, x + 14, y + 11) for _, x, y in results[0]]
    assert all(
        0 <= box.x0 < box.x1 <= 1150 and 240 < box.y0 < box.y1 <= 650 for box in boxes
    )
    assert not any(a.overlaps(b) for a, b in combinations(boxes, 2))


def test_merged_peak_leaders_cross_even_when_label_boxes_are_disjoint():
    """Inputs: disjoint labels and a distant secondary peak. Output: one crossing penalty."""
    from types import SimpleNamespace

    specs = [
        dict(
            id=i,
            x_peak=x,
            y_peak=40,
            width=30,
            height=20,
            peak_energies=energies,
            spectrum_y=40,
        )
        for i, (x, energies) in enumerate([(50, [50, 300]), (200, [200]), (450, [450])])
    ]
    transform = SimpleNamespace(transData=SimpleNamespace(transform=lambda xy: xy))
    placer = edx.GeneticLabelPlacer(specs, edx.BBox(0, 0, 500, 300), transform)
    assert placer.calculate_fitness(placer.generate_initial_chromosome()) == 100


def test_many_merged_peaks_need_no_quadratic_search(monkeypatch):
    """Inputs: many peaks per symbol. Output: retain both labels without comparing every leader."""
    from types import SimpleNamespace

    specs = [
        dict(
            id=i,
            x_peak=150 + i * 5,
            y_peak=40,
            width=30,
            height=22,
            peak_energies=[150 + i * 5] * 256,
            spectrum_y=40,
        )
        for i in (0, 1)
    ]
    transform = SimpleNamespace(transData=SimpleNamespace(transform=lambda xy: xy))
    placer = edx.GeneticLabelPlacer(specs, edx.BBox(0, 0, 500, 300), transform)
    monkeypatch.setattr(
        placer, "calculate_fitness", lambda _: pytest.fail("unbounded scoring")
    )
    first, second = placer.evolve().genes
    assert abs(first.x - second.x) >= 30 or abs(first.y - second.y) >= 22


def test_plot_label_borders_and_leaders_are_separate(tmp_path, monkeypatch):
    """Inputs: close peaks. Output: every leader is behind the measured label rectangles."""
    from itertools import combinations

    points = [
        (0.704, 81, "Fe"),
        (0.852, 110, "Ni"),
        (0.93, 120, "Cu"),
        (1.041, 110, "Na"),
        (1.254, 130, "Mg"),
        (2.622, 590, "Cl"),
    ]
    header = "\n".join(f"##OXINSTLABEL: 0,{x},{name}" for x, _, name in points)
    samples = "\n".join(f"{x},{intensity}" for x, intensity, _ in points)
    source = _write(tmp_path, header, "0,0\n0.525,420\n" + samples + "\n10,0")
    figures = []
    monkeypatch.setattr(edx.plt, "close", figures.append)
    edx.create_edx_spectrum_plot(source, output_stream=BytesIO())
    fig = figures[0]
    ax = fig.axes[0]
    labels = [a for a in ax.texts if a.get_text()]
    lines = [a for a in ax.texts if not a.get_text()]
    assert len(labels) == len(lines) == len(points)
    assert max(a.get_zorder() for a in lines) < min(a.get_zorder() for a in labels)
    boxes = [
        a.get_bbox_patch().get_window_extent(fig.canvas.get_renderer()) for a in labels
    ]
    assert all(
        ax.bbox.contains(*corner) for box in boxes for corner in box.get_points()
    )
    assert not any(a.overlaps(b) for a, b in combinations(boxes, 2))
    trace = ax.lines[0].get_path().transformed(ax.transData)
    assert not any(trace.intersects_bbox(box, filled=False) for box in boxes)


def test_plot_label_at_left_edge_moves_above_full_width_trace():
    """Inputs: a plateau and a label at the edge. Output: no clipping or covering data."""
    from matplotlib.figure import Figure

    ax = Figure(figsize=(2, 2), dpi=100).add_axes((0, 0, 1, 1))
    ax.set(xlim=(0, 1), ylim=(0, 1))
    ax.plot([0, 1], [0.25, 0.25])
    x, y = ax.transData.transform((0.05, 0.25))
    label = edx.LabelGene(0, x, y)
    edx._clear_spectrum_trace([label], [{"width": 20, "height": 10}], ax)
    assert label.x == x
    assert y < label.y - 5 < label.y + 5 <= ax.bbox.y1
