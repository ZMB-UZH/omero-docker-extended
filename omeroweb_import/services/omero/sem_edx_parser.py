"""
SEM EDX EMSA/MAS format parser and OMERO Table creator.

This module parses SEM EDX spectrum files in EMSA/MAS format and creates
one OMERO Table containing the spectrum X,Y data.
"""

import math
import os
import random

import logging
import re
import warnings
from bisect import bisect_left
from itertools import combinations, islice
from pathlib import Path
from typing import BinaryIO, Dict, List, Tuple, Any, Optional

import matplotlib

from omero_plugin_common.logging_utils import sanitized_exc_info
from omero_plugin_common.annotation_writes import save_namespaced_object

matplotlib.use("Agg")

with warnings.catch_warnings():
    warnings.filterwarnings(
        "ignore",
        message="Unable to import Axes3D.*",
        category=UserWarning,
        module="matplotlib.projections",
    )
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

logger = logging.getLogger(__name__)

SEM_EDX_MAX_FILE_BYTES_ENV = "OMERO_WEB_UPLOAD_SEM_EDX_MAX_FILE_BYTES"
SEM_EDX_MAX_LINES_ENV = "OMERO_WEB_UPLOAD_SEM_EDX_MAX_LINES"
SEM_EDX_MAX_SPECTRUM_POINTS_ENV = "OMERO_WEB_UPLOAD_SEM_EDX_MAX_SPECTRUM_POINTS"
SEM_EDX_MAX_ELEMENTS_ENV = "OMERO_WEB_UPLOAD_SEM_EDX_MAX_ELEMENTS"
SEM_EDX_MAX_PLOT_LABELS_ENV = "OMERO_WEB_UPLOAD_SEM_EDX_MAX_PLOT_LABELS"

DEFAULT_SEM_EDX_MAX_FILE_BYTES = 10 * 1024 * 1024
DEFAULT_SEM_EDX_MAX_LINES = 200000
DEFAULT_SEM_EDX_MAX_SPECTRUM_POINTS = 20000
DEFAULT_SEM_EDX_MAX_ELEMENTS = 512
DEFAULT_SEM_EDX_MAX_PLOT_LABELS = 64


def _env_int(env_key: str, default: int, min_value: int, max_value: int) -> int:
    """Return an integer environment limit within bounds.

    Inputs: `env_key`, `default`, `min_value`, `max_value`. Output: `int`.
    """
    raw = os.environ.get(env_key)
    try:
        value = (
            int(str(raw).strip()) if raw is not None and str(raw).strip() else default
        )
    except (TypeError, ValueError):
        value = default
    return max(min_value, min(max_value, value))


def _sem_edx_max_file_bytes() -> int:
    """Return max SEM-EDX input file bytes.

    Inputs: none. Output: `int`.
    """
    return _env_int(
        SEM_EDX_MAX_FILE_BYTES_ENV,
        DEFAULT_SEM_EDX_MAX_FILE_BYTES,
        1,
        1024 * 1024 * 1024,
    )


def _sem_edx_max_lines() -> int:
    """Return max SEM-EDX input lines.

    Inputs: none. Output: `int`.
    """
    return _env_int(
        SEM_EDX_MAX_LINES_ENV,
        DEFAULT_SEM_EDX_MAX_LINES,
        1,
        10_000_000,
    )


def _sem_edx_max_spectrum_points() -> int:
    """Return max SEM-EDX spectrum points.

    Inputs: none. Output: `int`.
    """
    return _env_int(
        SEM_EDX_MAX_SPECTRUM_POINTS_ENV,
        DEFAULT_SEM_EDX_MAX_SPECTRUM_POINTS,
        1,
        10_000_000,
    )


def _sem_edx_max_elements() -> int:
    """Return max SEM-EDX element labels.

    Inputs: none. Output: `int`.
    """
    return _env_int(
        SEM_EDX_MAX_ELEMENTS_ENV,
        DEFAULT_SEM_EDX_MAX_ELEMENTS,
        0,
        100000,
    )


def _sem_edx_max_plot_labels() -> int:
    """Return max SEM-EDX labels passed into plot placement.

    Inputs: none. Output: `int`.
    """
    return _env_int(
        SEM_EDX_MAX_PLOT_LABELS_ENV,
        DEFAULT_SEM_EDX_MAX_PLOT_LABELS,
        0,
        10000,
    )


class _PyplotCompat:
    """Minimal pyplot-compatible surface used by this module and its tests."""

    @staticmethod
    def subplots(*, figsize=(6.4, 4.8), dpi=None):
        """Return the subplots for `_PyplotCompat`.

        Inputs: `figsize`, `dpi`. Output: `tuple`.
        """
        fig = Figure(figsize=figsize, dpi=dpi)
        FigureCanvasAgg(fig)
        ax = fig.add_subplot(1, 1, 1)
        return fig, ax

    @staticmethod
    def close(fig=None):
        """Close `_PyplotCompat`'s fake resource handle.

        Inputs: `fig`. Output: None.
        """
        if fig is None:
            return
        fig.clear()


plt = _PyplotCompat()


def _energy_scale(units: str) -> float:
    """Inputs: EMSA XUNITS. Output: conversion factor to keV, never a guessed axis."""
    label = units.strip()
    enclosed = re.search(r"\(([^()]+)\)$", label)
    unit = enclosed.group(1).strip() if enclosed else label
    if unit == "MeV":
        return 1000.0
    if unit == "meV":
        return 1e-6
    if unit.lower() == "kev":
        return 1.0
    if unit.lower() == "ev":
        return 0.001
    raise ValueError("unsupported or missing energy unit")


def _calibration(header: dict[str, str]) -> tuple[bool, float, float, float]:
    """Inputs: EMSA headers. Output: counts-only flag, energy scale, origin and step."""
    kind = header.get("DATATYPE", "XY").upper()
    if kind == "XY":
        # Legacy Oxford exports without an axis header have explicit keV pairs.
        return False, _energy_scale(header.get("XUNITS", "keV")), 0.0, 0.0
    if kind != "Y":
        raise ValueError("unknown spectrum data type")
    factor = _energy_scale(header.get("XUNITS", ""))
    step = float(header.get("XPERCHAN", ""))
    if not math.isfinite(step) or step <= 0:
        raise ValueError("invalid energy increment")
    # OFFSET is the first channel's energy. CHOFFSET is the (possibly
    # rounded) index at zero energy, not another shift to add to OFFSET.
    origin = (
        float(header["OFFSET"])
        if "OFFSET" in header
        else -float(header.get("CHOFFSET", "")) * step
    )
    return True, factor, origin, step


def _read_spectrum(
    lines, header: dict[str, str], limit: int
) -> list[tuple[float, float]]:
    """Inputs: bounded EMSA lines and headers. Output: ordered keV and signal pairs."""
    counts_only, factor, origin, step = _calibration(header)
    strict = "DATATYPE" in header or "NPOINTS" in header
    points: list[tuple[float, float]] = []
    for line in lines:
        if line.lstrip("#").strip().upper().startswith("ENDOFDATA"):
            break
        if line.startswith("#"):
            continue
        if strict and (line.startswith(",") or re.search(r",\s*,", line)):
            raise ValueError("missing measurement")
        fields = (m.group() for m in re.finditer(r"[^,\s]+", line))
        for first in fields:
            if len(points) == limit:
                if strict:
                    raise ValueError("spectrum exceeds point limit")
                return points
            if counts_only:
                x = origin + len(points) * step
                y = float(first)
            else:
                second = next(fields, "")
                try:
                    x, y = float(first), float(second)
                except ValueError:
                    if strict:
                        raise
                    continue
            energy = x * factor
            if not math.isfinite(energy) or not math.isfinite(y):
                raise ValueError("nonfinite spectrum value")
            points.append((energy, y))
    if "NPOINTS" in header and float(header["NPOINTS"]) != len(points):
        raise ValueError("incorrect spectrum point count")
    return points


def _add_element(elements: list, value: str) -> None:
    """Inputs: Oxford Instruments label. Output: append one valid peak, in keV."""
    fields = value.split(",", 3)
    if len(fields) < 3:
        return
    try:
        atomic_number, energy = int(fields[0]), float(fields[1])
    except ValueError:
        return
    if math.isfinite(energy):
        elements.append(
            {
                "atomic_number": atomic_number,
                "energy_kev": energy,
                "symbol": fields[2].strip(),
            }
        )


def _bounded_lines(handle, limit: int):
    """Inputs: open text stream and line cap. Output: complete, bounded input."""
    for number, line in enumerate(handle, 1):
        if number > limit:
            raise ValueError("spectrum exceeds line limit")
        yield line.strip()


def parse_emsa_file(txt_path: Path) -> Dict[str, Any]:
    """Parse and validate the emsa file input.

    Inputs: `txt_path` (Path). Output: `Dict[str, Any]`.
    """
    empty_result = {"title": "", "metadata": {}, "elements": [], "spectrum": []}
    try:
        file_size = txt_path.stat().st_size
    except Exception as exc:
        logger.error("Could not inspect EMSA file", exc_info=sanitized_exc_info(exc))
        return empty_result

    max_file_bytes = _sem_edx_max_file_bytes()
    if file_size > max_file_bytes:
        logger.warning(
            "Rejected SEM EDX spectrum: %d bytes exceeds configured limit %d",
            file_size,
            max_file_bytes,
        )
        return empty_result

    title = ""
    metadata: Dict[str, str] = {}
    elements: List[Dict[str, Any]] = []
    spectrum: List[Tuple[float, float]] = []
    max_lines = _sem_edx_max_lines()
    max_elements = _sem_edx_max_elements()
    counts: dict[str, int] = {}
    try:
        with txt_path.open(encoding="utf-8-sig", errors="replace") as handle:
            lines = _bounded_lines(handle, max_lines)
            for line in lines:
                raw_key, sep, raw_value = line.partition(":")
                key = raw_key.lstrip("#").strip().upper()
                value = raw_value.strip()
                if key == "ENDOFDATA":
                    break
                if key == "SPECTRUM":
                    if sep:
                        metadata[key] = value
                    spectrum = _read_spectrum(
                        lines, metadata, _sem_edx_max_spectrum_points()
                    )
                    break
                if not line.startswith("#") or not sep:
                    continue
                if key == "OXINSTLABEL":
                    if len(elements) < max_elements:
                        _add_element(elements, value)
                    continue
                if key == "TITLE":
                    title = value
                if (
                    key
                    in {
                        "DATATYPE",
                        "XUNITS",
                        "XPERCHAN",
                        "OFFSET",
                        "CHOFFSET",
                        "NPOINTS",
                    }
                    and key in metadata
                    and metadata[key] != value
                ):
                    raise ValueError("conflicting spectrum calibration")
                suffix = counts.get(key, 0)
                candidate = key
                while candidate in metadata:
                    suffix += 1
                    candidate = f"{key}_{suffix}"
                counts[key] = suffix
                metadata[candidate] = value
    except ValueError:
        logger.warning(
            "Invalid or oversized SEM EDX spectrum; no derived spectrum generated."
        )
    except Exception as exc:
        logger.error("Could not parse EMSA file", exc_info=sanitized_exc_info(exc))
        return empty_result

    return {
        "title": title,
        "metadata": metadata,
        "elements": elements,
        "spectrum": spectrum,
    }


def _nearest_spectrum_point(
    spectrum: List[Tuple[float, float]],
    energy_kev: float,
) -> Optional[Tuple[float, float]]:
    """Return the nearest spectrum point.

    Inputs: `spectrum` (List[Tuple[float, float]]), `energy_kev` (float). Output:
    `Optional[Tuple[float, float]]`.
    """
    if not spectrum:
        return None
    idx = bisect_left(spectrum, (energy_kev,))
    if idx == 0:
        return spectrum[0]
    if idx >= len(spectrum):
        return spectrum[-1]
    before = spectrum[idx - 1]
    after = spectrum[idx]
    if abs(before[0] - energy_kev) <= abs(after[0] - energy_kev):
        return before
    return after


class BBox:
    """Bounding box for collision detection"""

    def __init__(self, x0, y0, x1, y1):
        """Create `BBox` with `x0`, `y0`, `x1`, and `y1`.

        Inputs: `x0`, `y0`, `x1`, `y1`. Output: None.
        """
        self.x0 = x0
        self.y0 = y0
        self.x1 = x1
        self.y1 = y1

    def overlaps(self, other):
        """If this bbox overlaps with another.

        Inputs: `other`. Output: bool.
        """
        return not (
            self.x1 <= other.x0
            or self.x0 >= other.x1
            or self.y1 <= other.y0
            or self.y0 >= other.y1
        )

    def overlap_area(self, other):
        """Calculate overlap area with another bbox.

        Inputs: `other`. Output: overlap area result.
        """
        if not self.overlaps(other):
            return 0.0

        x_overlap = min(self.x1, other.x1) - max(self.x0, other.x0)
        y_overlap = min(self.y1, other.y1) - max(self.y0, other.y0)
        return x_overlap * y_overlap


def lines_cross(x1, y1, x2, y2, x3, y3, x4, y4):
    """If line segment (x1,y1)-(x2,y2) crosses (x3,y3)-(x4,y4).

    Inputs: `x1`, `y1`, `x2`, `y2`, `x3`, `y3`, `x4`, `y4`. Output: bool.
    """

    def ccw(ax, ay, bx, by, cx, cy):
        """Return the ccw.

        Inputs: `ax`, `ay`, `bx`, `by`, `cx`, `cy`. Output: `bool`.
        """
        return (cy - ay) * (bx - ax) > (by - ay) * (cx - ax)

    return ccw(x1, y1, x3, y3, x4, y4) != ccw(x2, y2, x3, y3, x4, y4) and ccw(
        x1, y1, x2, y2, x3, y3
    ) != ccw(x1, y1, x2, y2, x4, y4)


class LabelGene:
    """Single label placement gene"""

    def __init__(self, label_id: int, x: float, y: float):
        """Create `LabelGene` with `label_id`, `x`, and `y`.

        Inputs: `label_id`, `x`, `y`. Output: None.
        """
        self.label_id = label_id
        self.x = x
        self.y = y

    def __repr__(self):
        """Return the debug representation.

        Inputs: none. Output: repr result.
        """
        return f"Gene(id={self.label_id}, x={self.x:.1f}, y={self.y:.1f})"


class Chromosome:
    """
    A complete solution (placement of all labels)
    genes: List of LabelGene objects
    fitness: Score (lower is better)
    """

    def __init__(self, genes: List[LabelGene]):
        """Create `Chromosome` with `genes`.

        Inputs: `genes`. Output: None.
        """
        self.genes = genes
        self.fitness = float("inf")

    def copy(self):
        """Deep copy of chromosome.

        Inputs: none. Output: `Chromosome` result.
        """
        return Chromosome([LabelGene(g.label_id, g.x, g.y) for g in self.genes])

    def __repr__(self):
        """Return the debug representation.

        Inputs: none. Output: repr result.
        """
        return f"Chromosome(genes={len(self.genes)}, fitness={self.fitness:.2f})"


class GeneticLabelPlacer:
    """Genetic algorithm for optimal label placement"""

    def __init__(
        self,
        label_specs: List[Dict[str, Any]],
        axes_bbox: BBox,
        ax,
        population_size: int = 200,
        generations: int = 500,
        mutation_rate: float = 0.15,
        elite_size: int = 10,
    ):
        """Create `GeneticLabelPlacer` with `label_specs`, `axes_bbox`, `ax`, `population_size`,
        `generations`, `mutation_rate`, and `elite_size`.

        Inputs: `label_specs`, `axes_bbox`, `ax`, `population_size`, `generations`,
        `mutation_rate`, `elite_size`. Output: None.
        """
        self.label_specs = label_specs
        self.axes_bbox = axes_bbox
        self.ax = ax
        self.population_size = population_size
        self.generations = generations
        self.mutation_rate = mutation_rate
        self.elite_size = elite_size
        self.rng = random.Random(0)

        # Store for line crossing checks
        self.peak_positions: dict[Any, list[tuple[float, float]]] = {}
        for spec in label_specs:
            self.peak_positions[spec["id"]] = []
            for peak_e in spec["peak_energies"]:
                px, py = ax.transData.transform((peak_e, spec["spectrum_y"]))
                self.peak_positions[spec["id"]].append((px, py))

    def generate_initial_chromosome(self) -> Chromosome:
        """Center each label over its peak where the axes permit.

        Inputs: none. Output: `Chromosome`.
        """
        genes = []

        for spec in self.label_specs:
            # Initial position: slightly above peak, centered on X
            w = spec["width"]
            h = spec["height"]

            x = spec["x_peak"]
            y = spec["y_peak"] + 30 + h / 2

            # Clamp to bounds
            min_x = self.axes_bbox.x0 + 10 + w / 2
            max_x = self.axes_bbox.x1 - 10 - w / 2
            min_y = spec["y_peak"] + 25 + h / 2
            max_y = self.axes_bbox.y1 - 10 - h / 2

            x = max(min_x, min(max_x, x))
            y = max(min_y, min(max_y, y))

            genes.append(LabelGene(spec["id"], x, y))

        return Chromosome(genes)

    def generate_random_chromosome(self) -> Chromosome:
        """Generate random valid placement.

        Inputs: none. Output: `Chromosome`.
        """
        genes = []

        for spec in self.label_specs:
            w = spec["width"]
            h = spec["height"]

            min_x = self.axes_bbox.x0 + 10 + w / 2
            max_x = self.axes_bbox.x1 - 10 - w / 2
            min_y = spec["y_peak"] + 25 + h / 2
            max_y = self.axes_bbox.y1 - 10 - h / 2

            if min_x > max_x or min_y > max_y:
                x = spec["x_peak"]
                y = spec["y_peak"] + 30 + h / 2
            else:
                x = self.rng.uniform(min_x, max_x)
                y = self.rng.uniform(min_y, max_y)

            genes.append(LabelGene(spec["id"], x, y))

        return Chromosome(genes)

    def calculate_fitness(self, chromosome: Chromosome) -> float:
        """Calculate fitness score (LOWER is better).

        Inputs: `chromosome`. Output: `float`.
        """
        # Build bboxes
        bboxes = []
        for gene in chromosome.genes:
            spec = self.label_specs[gene.label_id]
            w = spec["width"]
            h = spec["height"]
            bbox = BBox(gene.x - w / 2, gene.y - h / 2, gene.x + w / 2, gene.y + h / 2)
            bboxes.append(bbox)

        overlap_penalty = 0.0
        crossing_penalty = 0.0
        for i, j in combinations(range(len(bboxes)), 2):
            overlap = bboxes[i].overlap_area(bboxes[j])
            if overlap:
                overlap_penalty += overlap * 1000
            gene_i, gene_j = chromosome.genes[i], chromosome.genes[j]
            for px1, py1 in self.peak_positions[gene_i.label_id]:
                for px2, py2 in self.peak_positions[gene_j.label_id]:
                    if lines_cross(
                        px1, py1, gene_i.x, gene_i.y, px2, py2, gene_j.x, gene_j.y
                    ):
                        crossing_penalty += 100

        # 3. DISTANCE PENALTY (exponential - punish far labels)
        distance_penalty = 0.0
        for gene in chromosome.genes:
            spec = self.label_specs[gene.label_id]
            ideal_x = spec["x_peak"]
            ideal_y = spec["y_peak"] + 30 + (spec["height"] / 2)

            dx = gene.x - ideal_x
            dy = gene.y - ideal_y
            distance = math.hypot(dx, dy)

            # Exponential penalty
            distance_penalty += (distance**1.5) * 0.5

            # Strongly discourage unnecessary horizontal drift
            # (vertical movement is preferred over x-movement)
            distance_penalty += abs(dx) * 25.0

            # Penalize excessive vertical lift (labels drifting too far up)
            excess_y = gene.y - ideal_y
            if excess_y > 25:
                distance_penalty += (excess_y**2) * 3.0

        # 4. OUT OF BOUNDS PENALTY (massive)
        bounds_penalty = 0.0
        for i, gene in enumerate(chromosome.genes):
            bbox = bboxes[i]
            spec = self.label_specs[gene.label_id]

            if bbox.x0 < self.axes_bbox.x0 or bbox.x1 > self.axes_bbox.x1:
                bounds_penalty += 10000
            if bbox.y0 < self.axes_bbox.y0 or bbox.y1 > self.axes_bbox.y1:
                bounds_penalty += 10000

            if bbox.y0 < spec["y_peak"] + 20:
                bounds_penalty += 5000

            # Maximum distance constraint
            dx = gene.x - spec["x_peak"]
            dy = gene.y - (spec["y_peak"] + 30 + (spec["height"] / 2))
            dist = math.hypot(dx, dy)
            if dist > 300:
                bounds_penalty += (dist - 300) * 50

        return overlap_penalty + crossing_penalty + distance_penalty + bounds_penalty

    def tournament_selection(
        self, population: List[Chromosome], tournament_size: int = 3
    ) -> Chromosome:
        """Select parent using tournament selection.

        Inputs: `population`, `tournament_size`. Output: `Chromosome`.
        """
        tournament = self.rng.sample(population, min(len(population), tournament_size))
        return min(tournament, key=lambda c: c.fitness)

    def crossover(
        self, parent1: Chromosome, parent2: Chromosome
    ) -> Tuple[Chromosome, Chromosome]:
        """Return the crossover for `GeneticLabelPlacer`.

        Inputs: `parent1` (Chromosome), `parent2` (Chromosome). Output:
        `Tuple[Chromosome, Chromosome]`.
        """
        child1, child2 = parent1.copy(), parent2.copy()
        n = len(child1.genes)
        if n > 1:
            split = self.rng.randint(1, n - 1)
            child1.genes[split:], child2.genes[split:] = (
                child2.genes[split:],
                child1.genes[split:],
            )
        return child1, child2

    def mutate(self, chromosome: Chromosome) -> Chromosome:
        """Mutate by randomly adjusting positions.

        Inputs: `chromosome`. Output: `Chromosome`.
        """
        mutated = chromosome.copy()

        for gene in mutated.genes:
            if self.rng.random() < self.mutation_rate:
                spec = self.label_specs[gene.label_id]
                w = spec["width"]
                h = spec["height"]

                dx = self.rng.uniform(-30, 30)
                dy = self.rng.uniform(-20, 40)

                new_x = gene.x + dx
                new_y = gene.y + dy

                # Clamp to bounds
                min_x = self.axes_bbox.x0 + 10 + w / 2
                max_x = self.axes_bbox.x1 - 10 - w / 2
                min_y = spec["y_peak"] + 25 + h / 2
                max_y = self.axes_bbox.y1 - 10 - h / 2

                gene.x = max(min_x, min(max_x, new_x))
                gene.y = max(min_y, min(max_y, new_y))

        return mutated

    def _spread_rows(self, solution: Chromosome) -> None:
        """Inputs: clamped labels. Output: pack in energy order, starting above each peak."""
        axes = self.axes_bbox
        pitch = max(spec["height"] for spec in self.label_specs) + 4
        top = axes.y1 - 10 - pitch / 2
        left, right = axes.x0 + 10, axes.x1 - 10
        rows = max(1, int((axes.y1 - axes.y0 - 20) / pitch))
        ends = [left] * rows
        occupied = [0.0] * rows
        lanes: list[list[LabelGene]] = [[] for _ in range(rows)]
        for gene in sorted(solution.genes, key=lambda g: g.x):
            width = self.label_specs[gene.label_id]["width"] + 4
            lowest = min(rows - 1, max(0, int((top - gene.y) / pitch)))
            # Use another row before pushing a label far from its peak.
            row = min(
                range(lowest + 1),
                key=lambda i: (
                    occupied[i] + width > right - left,
                    (lowest - i) * pitch * 3 + max(0, ends[i] + width / 2 - gene.x),
                ),
            )
            occupied[row] += width
            gene.y = top - row * pitch
            gene.x = max(ends[row] + width / 2, gene.x)
            ends[row] = gene.x + width / 2
            lanes[row].append(gene)
        for lane, used in zip(lanes, occupied):
            # Balance rightward packing against an independent pass from the right.
            edge = right
            reverse = right
            for gene in reversed(lane):
                half = self.label_specs[gene.label_id]["width"] / 2 + 2
                target = self.label_specs[gene.label_id]["x_peak"]
                reverse = min(reverse - half, target)
                gene.x = min(
                    edge - half, max((gene.x + reverse) / 2, left + used - half)
                )
                used -= 2 * half
                reverse -= half
                edge = gene.x - half

    def evolve(self) -> Chromosome:
        """Inputs: measured peaks. Output: reproducible layout with bounded pair scoring."""
        initial = self.generate_initial_chromosome()
        if len(initial.genes) <= 1:
            initial.fitness = self.calculate_fitness(initial)
            return initial

        # Scoring tests every pair of peak leaders. Bound pair work even when
        # several peaks merge into the same label or the plot cap is raised.
        peaks = sum(map(len, self.peak_positions.values()))
        budget = 300_000 // max(1, peaks * peaks)
        if budget < 2:
            self._spread_rows(initial)
            return initial
        initial.fitness = self.calculate_fitness(initial)
        if initial.fitness == 0:
            return initial

        ordered = initial.copy()
        self._spread_rows(ordered)
        ordered.fitness = self.calculate_fitness(ordered)
        population = [initial, ordered]
        size = min(max(2, self.population_size), budget)
        for _ in range(size - 2):
            candidate = self.generate_random_chromosome()
            candidate.fitness = self.calculate_fitness(candidate)
            population.append(candidate)
        population.sort(key=lambda c: c.fitness)

        elite = max(1, min(self.elite_size, size))
        for _ in range(min(self.generations, budget // size - 1)):
            # Elites are retained unchanged, including their measured scores.
            next_generation = population[:elite]
            while len(next_generation) < size:
                parents = (
                    self.tournament_selection(population),
                    self.tournament_selection(population),
                )
                for child in self.crossover(*parents):
                    child = self.mutate(child)
                    child.fitness = self.calculate_fitness(child)
                    next_generation.append(child)
                    if len(next_generation) == size:
                        break
            population = sorted(next_generation, key=lambda c: c.fitness)
        return population[0]


def _clear_spectrum_trace(genes, specs, ax):
    """Inputs: candidate labels. Output: nudge boxes off the measured spectrum in display pixels."""
    from matplotlib.transforms import Bbox

    trace = ax.lines[0].get_path().transformed(ax.transData)
    occupied: list[Bbox] = []
    for gene in sorted(genes, key=lambda g: g.y, reverse=True):
        spec = specs[gene.label_id]
        width, height = spec["width"], spec["height"]
        x = gene.x - width / 2
        y = gene.y - height / 2
        box = Bbox.from_bounds(x, y, width, height)
        # Keep the peak anchor fixed. Prefer a short horizontal nudge to a
        # long leader crossing several rows of other labels.
        while y + height <= ax.bbox.y1:
            for offset in (0, -0.5, 0.5, -1, 1):
                trial = Bbox.from_bounds(x + offset * width, y, width, height)
                if trial.x0 < ax.bbox.x0 or trial.x1 > ax.bbox.x1:
                    continue
                if any(trial.overlaps(other) for other in occupied):
                    continue
                if not trace.intersects_bbox(trial, filled=False):
                    box = trial
                    break
            else:
                y += height + 2
                continue
            break
        gene.x, gene.y = box.get_points().mean(axis=0)
        occupied.append(box)


def genetic_label_placement(
    labels_data: List[Tuple[float, float, str]],
    axes_bbox: BBox,
    fig,
    ax,
    renderer,
) -> List[Tuple[float, float, str, float, float, List[float]]]:
    """Genetic algorithm for label placement.

    Inputs: `labels_data`, `axes_bbox`, `fig`, `ax`, `renderer`. Output:
    `List[Tuple[float, float, str, float, float, List[float]]]`.
    """
    if not labels_data:
        return []
    labels_data = list(islice(labels_data, _sem_edx_max_plot_labels()))
    if not labels_data:
        return []

    # Keep peaks with very different intensities separate even for one element.
    from collections import defaultdict

    symbol_groups = defaultdict(list)
    for energy, spectrum_y, symbol in labels_data:
        symbol_groups[symbol].append((energy, spectrum_y))

    merged_labels = []
    for symbol, peaks in symbol_groups.items():
        peaks.sort(key=lambda x: x[0])  # Sort by X
        groups = []
        current_group = [peaks[0]]
        signal_sum = peaks[0][1]

        for i in range(1, len(peaks)):
            x_close = peaks[i][0] - current_group[-1][0] < 0.5

            y_current_avg = signal_sum / len(current_group)
            y_diff_ratio = abs(peaks[i][1] - y_current_avg) / max(
                abs(peaks[i][1]), abs(y_current_avg), 1.0
            )
            y_similar = y_diff_ratio < 0.3  # Less than 30% difference

            if x_close and y_similar:
                current_group.append(peaks[i])
                signal_sum += peaks[i][1]
            else:
                groups.append(current_group)
                current_group = [peaks[i]]
                signal_sum = peaks[i][1]
        groups.append(current_group)

        for group in groups:
            energies = [p[0] for p in group]
            center_energy = sum(energies) / len(energies)
            max_y = max(p[1] for p in group)
            merged_labels.append((center_energy, max_y, symbol, energies))

    merged_labels.sort(key=lambda x: x[0])

    # Measure labels
    label_specs = []
    for idx, (center_energy, spectrum_y, symbol, peak_energies) in enumerate(
        merged_labels
    ):
        x_peak_disp, y_peak_disp = ax.transData.transform((center_energy, spectrum_y))

        temp = ax.text(
            0,
            0,
            symbol,
            fontsize=7.5,
            parse_math=False,
            bbox=dict(boxstyle="round,pad=0.35", facecolor="#b8f0b0"),
            ha="center",
            va="center",
            alpha=0,
        )
        temp.update_bbox_position_size(renderer)
        bbox = temp.get_bbox_patch().get_window_extent(renderer)
        temp.remove()

        label_specs.append(
            {
                "id": idx,
                "energy": center_energy,
                "spectrum_y": spectrum_y,
                "symbol": symbol,
                "peak_energies": peak_energies,
                "x_peak": x_peak_disp,
                "y_peak": y_peak_disp,
                "width": bbox.width + 3,
                "height": bbox.height + 3,
            }
        )

    # Run genetic algorithm
    ga = GeneticLabelPlacer(
        label_specs=label_specs,
        axes_bbox=axes_bbox,
        ax=ax,
        population_size=24,
        generations=32,
        mutation_rate=0.15,
        elite_size=3,
    )

    best_solution = ga.evolve()
    if ax.lines:
        _clear_spectrum_trace(best_solution.genes, label_specs, ax)

    # Convert to output format
    final_positions = []
    for gene in best_solution.genes:
        spec = label_specs[gene.label_id]
        final_positions.append(
            (
                spec["energy"],
                spec["spectrum_y"],
                spec["symbol"],
                gene.x,
                gene.y,
                spec["peak_energies"],
            )
        )

    return final_positions


def create_edx_spectrum_plot(
    txt_path: Path,
    output_path: Optional[Path] = None,
    *,
    output_stream: BinaryIO | None = None,
) -> Optional[Path]:
    """Create a PNG spectrum plot from parsed SEM-EDX text data.

    Inputs: `txt_path`, optional `output_path` and caller-owned binary
    `output_stream`. Output: the plot path, or None without spectrum data.
    A supplied stream is written without reopening or creating its path.
    """
    parsed = parse_emsa_file(txt_path)
    spectrum = list(parsed.get("spectrum") or [])[: _sem_edx_max_spectrum_points()]
    if not spectrum:
        logger.warning("No spectrum data available to plot for %s", txt_path.name)
        return None

    if output_path is None:
        output_path = txt_path.with_name(f"{txt_path.stem}_edx.png")
    if output_stream is None:
        output_path.parent.mkdir(parents=True, exist_ok=True)

    energies = [point[0] for point in spectrum]
    counts = [point[1] for point in spectrum]
    x_min = min(energies)
    x_max = max(energies)
    y_min = min(0.0, min(counts))
    y_max_data = max(0.0, max(counts))
    span = y_max_data - y_min or 1.0
    signal_label = _signal_unit(parsed) or "Signal"

    # Create figure with proper margins for axis labels
    fig, ax = plt.subplots(figsize=(8.5, 5.0), dpi=150)
    try:
        fig.patch.set_facecolor("#1f4d7a")
        ax.set_facecolor("#1f4d7a")

        spectrum_color = "#ffe600"
        label_text_color = "#0b3d1a"
        label_fill_color = "#b8f0b0"
        label_edge_color = "#ffffff"
        label_line_color = "#ffffff"

        # Plot spectrum
        ax.plot(energies, counts, color=spectrum_color, linewidth=1.4)
        ax.fill_between(energies, counts, 0, color=spectrum_color, alpha=0.38)
        if x_max > x_min:
            ax.set_xlim(x_min, x_max)
        ax.set_ylim(y_min - (span * 0.05 if y_min < 0 else 0), y_max_data + span * 0.23)

        from matplotlib.ticker import MaxNLocator

        ax.xaxis.set_major_locator(MaxNLocator(nbins=20))
        ax.yaxis.set_major_locator(MaxNLocator(nbins=10))
        ax.set_xlabel("keV", color="white", fontsize=10, labelpad=2)
        ax.set_ylabel(
            signal_label, color="white", fontsize=10, labelpad=2, parse_math=False
        )
        ax.tick_params(colors="white", labelsize=8, pad=2)

        for spine in ax.spines.values():
            spine.set_color("white")

        # Collect element labels
        element_labels = []
        for element in parsed.get("elements", []):
            try:
                energy = float(element.get("energy_kev"))
            except (TypeError, ValueError):
                continue
            symbol = element.get("symbol") or ""
            if not symbol:
                continue
            if energy < x_min or energy > x_max:
                continue
            element_labels.append((energy, symbol))
            if len(element_labels) >= _sem_edx_max_plot_labels():
                break

        # XY exports can run in either direction. Only the annotation index
        # needs ordered energies; preserve the acquired plot and table order.
        by_energy = (
            sorted(spectrum, key=lambda point: point[0]) if element_labels else []
        )
        labels_data = []
        for energy, symbol in element_labels:
            nearest = _nearest_spectrum_point(by_energy, energy)
            if nearest:
                _, spectrum_y = nearest
                labels_data.append((energy, spectrum_y, symbol))

        # Adjust subplot margins BEFORE calculating positions
        fig.subplots_adjust(left=0.08, right=0.98, top=0.97, bottom=0.10)

        # Initial rendering to get axes bbox
        fig.canvas.draw()
        renderer = fig.canvas.get_renderer()
        axes_bbox_raw = ax.get_window_extent(renderer=renderer)
        axes_bbox = BBox(
            axes_bbox_raw.x0, axes_bbox_raw.y0, axes_bbox_raw.x1, axes_bbox_raw.y1
        )

        # Run genetic algorithm for label placement
        final_positions = genetic_label_placement(
            labels_data, axes_bbox, fig, ax, renderer
        )

        # Draw labels and connector lines
        for (
            center_energy,
            spectrum_y,
            symbol,
            label_x,
            label_y,
            peak_energies,
        ) in final_positions:
            # Draw connector lines from EACH peak to the label
            for peak_energy in peak_energies:
                nearest = _nearest_spectrum_point(by_energy, peak_energy)
                if nearest:
                    peak_x, peak_y = nearest

                    ax.annotate(
                        "",
                        xy=(peak_x, peak_y),
                        xytext=(label_x, label_y),
                        xycoords="data",
                        textcoords="figure pixels",
                        arrowprops=dict(
                            arrowstyle="-",
                            color=label_line_color,
                            linewidth=0.6,
                            alpha=0.8,
                        ),
                    )

            # Draw the label box
            ax.annotate(
                symbol,
                xy=(center_energy, spectrum_y),
                xytext=(label_x, label_y),
                xycoords="data",
                textcoords="figure pixels",
                fontsize=7.5,
                zorder=4,
                parse_math=False,
                color=label_text_color,
                bbox=dict(
                    boxstyle="round,pad=0.35",
                    facecolor=label_fill_color,
                    edgecolor=label_edge_color,
                    linewidth=0.8,
                ),
                ha="center",
                va="center",
            )

        # Save the figure
        fig.savefig(
            output_path if output_stream is None else output_stream,
            format="png",
            facecolor=fig.get_facecolor(),
        )
    finally:
        plt.close(fig)

    logger.info("Created SEM EDX spectrum plot %s", output_path.name)
    return output_path


def _signal_unit(parsed: dict) -> str:
    """Inputs: EMSA headers. Output: optional short signal unit for plots and tables."""
    label = (parsed.get("metadata") or {}).get("YUNITS", "").strip()
    return label if len(label) <= 48 else ""


def build_spectrum_columns(
    image_id: int,
    spectrum: List[Tuple[float, float]],
    *,
    signal_unit: str = "",
) -> List[Any]:
    """Build the existing OMERO table schema including units in its descriptions.

    Inputs: image ID, calibrated data and signal unit. Output: typed columns.
    """
    from omero.grid import DoubleColumn, LongColumn

    columns = [
        LongColumn("Image", "", []),
        DoubleColumn("Energy_keV", "keV", []),
        DoubleColumn("Counts", signal_unit, []),
    ]

    for x, y in islice(spectrum, _sem_edx_max_spectrum_points()):
        columns[0].values.append(image_id)
        columns[1].values.append(x)
        columns[2].values.append(y)

    return columns


def create_spectrum_table(
    conn,
    image_id: int,
    spectrum: List[Tuple[float, float]],
    txt_filename: str,
    columns: Optional[List[Any]] = None,
) -> Optional[int]:
    """Create the spectrum table.

    Inputs: `conn` OMERO gateway connection, `image_id` (int) OMERO image ID, `spectrum`
    (List[Tuple[float, float]]), `txt_filename` (str), `columns` (Optional[List[Any]]).
    Output: `Optional[int]`.
    """
    if not spectrum:
        logger.info("No spectrum data to create table for image %d", image_id)
        return None

    logger.info(
        "SEM EDX spectrum received for image %d: %d data points (from %s)",
        image_id,
        len(spectrum),
        txt_filename,
    )

    try:
        image = conn.getObject("Image", image_id)
        if not image:
            logger.error("Image %d not found; cannot create SEM EDX table", image_id)
            return None

        parents = list(image.listParents())
        dataset = parents[0] if parents else None
        if dataset is None:
            logger.warning(
                "No dataset found for image %d; skipping SEM EDX table creation for %s",
                image_id,
                txt_filename,
            )
            return None

        dataset_object = getattr(dataset, "_obj", None)
        if dataset_object is None:
            logger.warning(
                "Dataset wrapper for image %d has no OMERO object; "
                "skipping SEM EDX table creation for %s",
                image_id,
                txt_filename,
            )
            return None

        if columns is None:
            columns = build_spectrum_columns(image_id, spectrum)

        resources = conn.c.sf.sharedResources()
        repository_id = resources.repositories().descriptions[0].getId().getValue()
        table_name = f"{Path(txt_filename).stem}.h5"
        table = resources.newTable(repository_id, table_name)

        if table is None:
            logger.error("Failed to create spectrum table for image %d", image_id)
            return None

        try:
            table.initialize([type(c)(c.name, c.description, []) for c in columns])
            table.addData(columns)
            orig_file_id = table.getOriginalFile().getId().getValue()
        finally:
            table.close()

        from omero.model import (
            DatasetAnnotationLinkI,
            FileAnnotationI,
            OriginalFileI,
        )
        from omero.rtypes import rstring

        ann = FileAnnotationI()
        ann.setFile(OriginalFileI(orig_file_id, False))
        ann.setNs(rstring("openmicroscopy.org/omero/client/table"))
        ann.setDescription(rstring(f"SEM EDX spectrum data from {txt_filename}"))

        ann = save_namespaced_object(conn.getUpdateService(), ann)

        link = DatasetAnnotationLinkI()
        link.setParent(dataset_object)
        link.setChild(ann)
        conn.getUpdateService().saveObject(link)

        logger.info(
            "Created spectrum table '%s' for image %d (%d rows)",
            table_name,
            image_id,
            len(spectrum),
        )
        return ann.getId().getValue()
    except Exception as exc:
        logger.error(
            "Failed to create spectrum table for image %d",
            image_id,
            exc_info=sanitized_exc_info(exc),
        )
        return None


def attach_sem_edx_tables(
    conn,
    image_id: int,
    txt_path: Path,
    persist_table: bool = True,
) -> Optional[int]:
    """Attach the selected calibrated spectrum to the image's dataset.

    Inputs: importing user's connection, image ID, text and table selection.
    Output: saved annotation ID, or None when disabled or unavailable.
    """
    if not persist_table:
        return None
    parsed = parse_emsa_file(txt_path)
    spectrum = parsed["spectrum"]
    if not spectrum:
        logger.warning("No spectrum data found for image %d", image_id)
        return None
    columns = build_spectrum_columns(
        image_id, spectrum, signal_unit=_signal_unit(parsed)
    )
    return create_spectrum_table(
        conn, image_id, spectrum, txt_path.name, columns=columns
    )
