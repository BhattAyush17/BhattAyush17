#!/usr/bin/env python3
"""
finalize_snake.py

Post-process the Platane/snk contribution snake SVG.

This script:
1. removes the progress bar rects and their CSS/keyframes
2. adds month labels along the top
3. adds a "Less -> More" legend
4. adds a monochrome top-right HUD counter (`PASS | NODES | SILENCE`)
5. adds a synchronized bottom-left live ticker inside the rectangle
   below the grid using pure CSS keyframes
6. tightens the viewBox to the content

It is idempotent: running it twice on the same file is safe.

Usage:
    python3 scripts/finalize_snake.py [path-to-svg]
"""

from __future__ import annotations

import calendar
import logging
import re
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

DEFAULT_SVG = Path("assets/snake/github-contribution-grid-snake-dark.svg")

# Geometry of the snk grid.
CELL_PITCH = 16
CELL_X_OFFSET = 2
GRID_TOP = 2
GRID_BOTTOM = 110  # 7 rows * 16px + 12px cell

# Overlay geometry.
HUD_HEADER_Y = -20
MONTH_BASELINE_Y = -5
VIEWBOX_TOP = -32
LEGEND_SQUARE_Y = 123
LEGEND_BASELINE_Y = 133
VIEWBOX_BOTTOM = 144

MARKER_START = "<!-- snake-overlay-start -->"
MARKER_END = "<!-- snake-overlay-end -->"

MONTH_NAMES = [calendar.month_abbr[i] for i in range(1, 13)]

log = logging.getLogger("finalize_snake")


@dataclass(frozen=True)
class EatenCell:
    """Metadata for a single contribution cell consumed by the snake."""

    keyframe_name: str
    pct: float  # 0.0 - 100.0 animation percentage when eaten
    x: float
    y: float
    level: int  # 0..4
    cell_date: date


# ============================================================================
# REMOVAL
# ============================================================================

def strip_progress_bar(svg: str) -> str:
    """Remove the snk progress bar (``u`` rects + CSS + keyframes)."""

    svg = re.sub(
        r"\s*<rect class=\"u\s+[^\"]*\"[^>]*/>",
        "",
        svg,
    )
    svg = re.sub(
        r"@keyframes u\d+\{(?:[^{}]|\{[^{}]*\})*\}",
        "",
        svg,
    )
    svg = re.sub(
        r"\.u\.u\d+\{[^}]*\}",
        "",
        svg,
    )
    svg = re.sub(
        r"(?<![\w.])\.u\{[^}]*\}",
        "",
        svg,
    )

    def drop_if_below_grid(match: re.Match[str]) -> str:
        y = float(match.group(1))
        return "" if y > GRID_BOTTOM + 6 else match.group(0)

    svg = re.sub(
        r"\s*<rect(?![^>]*class=\"(?:c|s)[\s\"])[^>]*\sy=\"(-?[0-9.]+)\"[^>]*/>",
        drop_if_below_grid,
        svg,
    )

    return svg


def strip_overlay(svg: str) -> str:
    """Remove a previously injected overlay so the script is repeatable."""

    pattern = re.compile(
        re.escape(MARKER_START) + r".*?" + re.escape(MARKER_END),
        re.S,
    )
    return pattern.sub("", svg)


# ============================================================================
# GEOMETRY & TIMELINE EXTRACTION
# ============================================================================

def cell_columns(svg: str) -> list[float]:
    """X positions of the contribution cells, left to right."""

    xs = {
        float(match.group(1))
        for match in re.finditer(
            r"<rect class=\"c[^\"]*\"[^>]*\sx=\"([0-9.]+)\"",
            svg,
        )
    }
    return sorted(xs)


def extract_animation_duration(svg: str) -> str:
    """Read the main snk animation duration (e.g. '12000ms' or '12s')."""
    match = re.search(
        r"\.c\s*\{[^}]*animation[^;]*?(\d+(?:\.\d+)?(?:ms|s))",
        svg,
    )
    if match:
        return match.group(1)

    match = re.search(r"animation-duration:\s*(\d+(?:\.\d+)?(?:ms|s))", svg)
    if match:
        return match.group(1)

    match = re.search(
        r"animation\s*:[^;]*?(\d+(?:\.\d+)?(?:ms|s))",
        svg,
    )
    if match:
        return match.group(1)

    return "12000ms"


def extract_eaten_cells(
    svg: str,
    columns: list[float],
    today: date,
) -> tuple[list[EatenCell], int, int]:
    """
    Parse every contribution cell and map its snk keyframe percentage
    to the exact calendar date and intensity level.

    Falls back to an evenly paced sweep across active cells if snk's
    keyframe format doesn't match, so the ticker box is never empty.
    """
    if not columns:
        return [], 0, 0

    col_index_map = {round(x, 1): i for i, x in enumerate(columns)}
    days_since_sunday = (today.weekday() + 1) % 7
    last_sunday = today - timedelta(days=days_since_sunday)
    first_sunday = last_sunday - timedelta(days=7 * (len(columns) - 1))

    # Map any cell keyframe name (e.g. "c0", "c12", "ca") -> first transition %
    eat_pct_map: dict[str, float] = {}
    for kf_match in re.finditer(
        r"@keyframes\s+([a-zA-Z0-9_-]+)\s*\{((?:[^{}]|\{[^{}]*\})*)\}",
        svg,
    ):
        kf_name = kf_match.group(1)
        if kf_name.startswith(("s", "u")):
            continue
        body = kf_match.group(2)

        # Prefer explicit transition to empty variable (--c0, --ce, --cb)
        pct_match = re.search(
            r"([0-9.]+)%\s*\{[^}]*var\(--c(?:0|e|b)\)",
            body,
        )
        if pct_match:
            eat_pct_map[kf_name] = float(pct_match.group(1))
            continue

        # Otherwise use the first non-boundary keyframe stop
        stops = [
            float(s)
            for s in re.findall(r"([0-9.]+)%\s*\{", body)
            if 0.0 < float(s) < 100.0
        ]
        if stops:
            eat_pct_map[kf_name] = min(stops)

    eaten: list[EatenCell] = []
    active_fallback: list[tuple[float, float, int, date]] = []
    total_cells = 0
    active_cells = 0

    for rect_match in re.finditer(r"<rect\s+([^>]+)/>", svg):
        attrs = rect_match.group(1)
        class_match = re.search(r'class="([^"]*)"', attrs)
        if not class_match:
            continue
        classes = class_match.group(1).split()
        if "c" not in classes:
            continue

        x_m = re.search(r'\bx="([0-9.]+)"', attrs)
        y_m = re.search(r'\by="([0-9.]+)"', attrs)
        if not x_m or not y_m:
            continue

        x = float(x_m.group(1))
        y = float(y_m.group(1))
        total_cells += 1

        # Determine cell level from fill="var(--cN)" or stylesheet rule
        level = 0
        fill_m = re.search(r'fill="var\(--c([0-4])\)"', attrs)
        if fill_m:
            level = int(fill_m.group(1))
        else:
            for cls in classes:
                if cls == "c":
                    continue
                style_m = re.search(
                    rf"\.{re.escape(cls)}\b[^}}]*fill:\s*var\(--c([0-4])\)",
                    svg,
                )
                if style_m:
                    level = int(style_m.group(1))
                    break

        col_idx = col_index_map.get(round(x, 1), 0)
        row_idx = max(0, min(6, round((y - GRID_TOP) / CELL_PITCH)))
        cell_dt = first_sunday + timedelta(days=col_idx * 7 + row_idx)

        if level > 0:
            active_cells += 1
            active_fallback.append((x, y, level, cell_dt))

        kf_name = next((cls for cls in classes if cls in eat_pct_map), None)
        if kf_name is not None:
            eaten.append(
                EatenCell(
                    keyframe_name=kf_name,
                    pct=eat_pct_map[kf_name],
                    x=x,
                    y=y,
                    level=level if level > 0 else 1,
                    cell_date=cell_dt,
                )
            )

    eaten.sort(key=lambda c: c.pct)

    # Fallback: if snk's keyframe format wasn't matched, pace across active cells
    if not eaten and active_fallback:
        n = len(active_fallback)
        eaten = [
            EatenCell(
                keyframe_name=f"fb-{i}",
                pct=1.0 + (i / n) * 93.0,
                x=x,
                y=y,
                level=lvl,
                cell_date=dt,
            )
            for i, (x, y, lvl, dt) in enumerate(active_fallback)
        ]

    return eaten, total_cells, active_cells


def month_positions(
    columns: list[float],
    today: date,
) -> list[tuple[float, str]]:
    """Month label x positions, one per month present in the grid."""

    if len(columns) < 2:
        return []

    days_since_sunday = (today.weekday() + 1) % 7
    last_sunday = today - timedelta(days=days_since_sunday)
    first_sunday = last_sunday - timedelta(days=7 * (len(columns) - 1))

    positions: list[tuple[float, str]] = []
    cursor = date(first_sunday.year, first_sunday.month, 1)

    while cursor <= today:
        column = (cursor - first_sunday).days // 7
        if 0 <= column < len(columns):
            positions.append((columns[column], MONTH_NAMES[cursor.month - 1]))

        if cursor.month == 12:
            cursor = date(cursor.year + 1, 1, 1)
        else:
            cursor = date(cursor.year, cursor.month + 1, 1)

    return positions


# ============================================================================
# OVERLAY
# ============================================================================

def build_hud_css_and_elements(
    eaten: list[EatenCell],
    total_cells: int,
    active_cells: int,
    duration: str,
    right: float,
) -> list[str]:
    """
    Build the pure-CSS synchronized monochrome HUD:
    - Top-right inline counter: PASS: 01 | NODES: XXX/YYY | SILENCE: ZZ%
    - Bottom-left live ticker:  > YYYY-MM-DD :: lvl N [PEAK HIT]
    """
    parts: list[str] = []
    silence_pct = (
        round((1 - active_cells / total_cells) * 100)
        if total_cells > 0
        else 0
    )

    max_events = 28
    if len(eaten) > max_events:
        step = max(1, len(eaten) // max_events)
        sampled = [
            cell
            for i, cell in enumerate(eaten)
            if i % step == 0 or cell.level == 4
        ]
        if len(sampled) > max_events + 6:
            sampled = sampled[: max_events + 6]
    else:
        sampled = eaten

    num_events = len(sampled)

    # ------------------------------------------------------------------
    # CSS keyframes for synchronized HUD ticker & node counter
    # ------------------------------------------------------------------
    parts.append("<style>")
    parts.append(
        ".hud-mono { font-family: ui-monospace, SFMono-Regular, "
        "Menlo, Monaco, Consolas, monospace; font-size: 9.5px; }"
    )
    parts.append(".hud-item { opacity: 0; }")

    for idx, cell in enumerate(sampled):
        start = max(0.0, cell.pct)
        end = sampled[idx + 1].pct if idx + 1 < num_events else 96.0
        if end <= start + 0.15:
            end = min(98.0, start + 0.5)

        kf = f"hud-evt-{idx}"
        s0 = max(0.0, start - 0.05)
        e0 = min(99.5, end - 0.05)

        parts.append(
            f"@keyframes {kf} {{"
            f"0%, {s0:.2f}% {{ opacity: 0; }}"
            f"{start:.2f}%, {e0:.2f}% {{ opacity: 1; }}"
            f"{end:.2f}%, 100% {{ opacity: 0; }}"
            f"}}"
        )
        parts.append(
            f".{kf} {{ animation: {kf} {duration} linear infinite; }}"
        )

    if num_events > 0:
        parts.append(
            "@keyframes hud-reset {"
            "0%, 0.9% { opacity: 1; }"
            "1.0%, 95.9% { opacity: 0; }"
            "96.0%, 100% { opacity: 1; }"
            "}"
        )
        parts.append(
            f".hud-reset {{ animation: hud-reset {duration} linear infinite; }}"
        )
    else:
        parts.append(".hud-reset { opacity: 1; }")

    parts.append("</style>")

    # ------------------------------------------------------------------
    # Top-right inline status readout (no duplicate $ git log caption)
    # ------------------------------------------------------------------
    parts.append('<g class="snake-hud-top hud-mono" fill="#8b949e">')

    silence_x = right
    sep2_x = silence_x - 80
    nodes_total_x = sep2_x - 10

    parts.append(
        f'<text x="{silence_x:.1f}" y="{HUD_HEADER_Y}" text-anchor="end">'
        f'SILENCE: <tspan fill="#c9d1d9">{silence_pct:02d}%</tspan>'
        f"</text>"
    )
    parts.append(
        f'<text x="{sep2_x:.1f}" y="{HUD_HEADER_Y}" text-anchor="end" '
        f'fill="#30363d">|</text>'
    )

    if num_events > 0:
        for idx, _cell in enumerate(sampled):
            consumed = round((idx + 1) / num_events * active_cells)
            parts.append(
                f'<text class="hud-item hud-evt-{idx}" '
                f'x="{nodes_total_x:.1f}" y="{HUD_HEADER_Y}" '
                f'text-anchor="end">'
                f'PASS: <tspan fill="#c9d1d9">01</tspan>'
                f'  <tspan fill="#30363d">|</tspan>  '
                f'NODES: <tspan fill="#ffffff">{consumed:03d}</tspan>'
                f"/{total_cells:03d}"
                f"</text>"
            )

    parts.append(
        f'<text class="hud-reset" '
        f'x="{nodes_total_x:.1f}" y="{HUD_HEADER_Y}" '
        f'text-anchor="end">'
        f'PASS: <tspan fill="#c9d1d9">01</tspan>'
        f'  <tspan fill="#30363d">|</tspan>  '
        f'NODES: <tspan fill="#ffffff">000</tspan>'
        f"/{total_cells:03d}"
        f"</text>"
    )
    parts.append("</g>")

    # ------------------------------------------------------------------
    # Bottom-left live ticker (opposite the Less -> More legend)
    # ------------------------------------------------------------------
    parts.append('<g class="snake-hud-ticker hud-mono">')

    parts.append(
        f'<rect x="{CELL_X_OFFSET}" y="{LEGEND_SQUARE_Y - 2}" '
        f'width="252" height="16" rx="3" '
        f'fill="#0d1117" stroke="#21262d" stroke-width="1" />'
    )

    ticker_x = CELL_X_OFFSET + 8

    for idx, cell in enumerate(sampled):
        date_str = cell.cell_date.isoformat()
        is_peak = cell.level >= 4

        parts.append(f'<g class="hud-item hud-evt-{idx}">')
        parts.append(
            f'<text x="{ticker_x}" y="{LEGEND_BASELINE_Y}" fill="#8b949e">'
            f'<tspan fill="#c9d1d9">&gt;</tspan> '
            f'{date_str}  <tspan fill="#484f58">::</tspan>  '
            f'<tspan fill="#e6edf3">lvl {cell.level}</tspan>'
            f"</text>"
        )

        if is_peak:
            pill_x = ticker_x + 174
            parts.append(
                f'<rect x="{pill_x}" y="{LEGEND_SQUARE_Y}" '
                f'width="58" height="12" rx="2" fill="#ffffff" />'
            )
            parts.append(
                f'<text x="{pill_x + 29}" y="{LEGEND_BASELINE_Y - 0.5}" '
                f'text-anchor="middle" fill="#0d1117" font-size="8" '
                f'font-weight="700">PEAK HIT</text>'
            )

        parts.append("</g>")

    parts.append(
        f'<text class="hud-reset" x="{ticker_x}" y="{LEGEND_BASELINE_Y}" '
        f'fill="#6e7681">'
        f'<tspan fill="#c9d1d9">&gt;</tspan> '
        f"BUFFER EMPTY — REINDEXING..."
        f"</text>"
    )

    parts.append("</g>")

    return parts


def build_overlay(
    svg: str,
    columns: list[float],
    right: float,
) -> str:
    today = datetime.now(timezone.utc).date()

    positions = month_positions(columns, today)
    duration = extract_animation_duration(svg)
    eaten, total_cells, active_cells = extract_eaten_cells(
        svg,
        columns,
        today,
    )

    parts: list[str] = [MARKER_START]

    parts.extend(
        build_hud_css_and_elements(
            eaten=eaten,
            total_cells=total_cells,
            active_cells=active_cells,
            duration=duration,
            right=right,
        )
    )

    if positions:
        parts.append(
            '<g class="month-labels" '
            'font-family="Segoe UI, Ubuntu, Sans-Serif" '
            'font-size="10" fill="#8b949e">'
        )
        for x, name in positions:
            parts.append(
                f'<text x="{x + 6:.1f}" y="{MONTH_BASELINE_Y}" '
                f'text-anchor="middle">{name}</text>'
            )
        parts.append("</g>")

    square = 12
    gap = 3
    squares = 5

    squares_width = squares * square + (squares - 1) * gap
    more_width = 26

    more_x = right - more_width
    squares_x = more_x - 6 - squares_width
    less_x = squares_x - 6

    parts.append(
        '<g class="snake-legend" '
        'font-family="Segoe UI, Ubuntu, Sans-Serif" '
        'font-size="10" fill="#8b949e">'
    )
    parts.append(
        f'<text x="{less_x:.1f}" y="{LEGEND_BASELINE_Y}" '
        f'text-anchor="end">Less</text>'
    )
    for index in range(squares):
        x = squares_x + index * (square + gap)
        parts.append(
            f'<rect x="{x:.1f}" y="{LEGEND_SQUARE_Y}" '
            f'width="{square}" height="{square}" rx="2" '
            f'fill="var(--c{index})" stroke="#30363d" '
            f'stroke-width="1" />'
        )
    parts.append(f'<text x="{more_x:.1f}" y="{LEGEND_BASELINE_Y}">More</text>')
    parts.append("</g>")

    parts.append(MARKER_END)
    return "\n".join(parts)


def finalize(svg: str) -> str:
    svg = strip_overlay(svg)
    svg = strip_progress_bar(svg)
    svg = re.sub(r"\s*</svg>\s*$", "", svg)

    columns = cell_columns(svg)
    if not columns:
        log.warning("No contribution cells found - leaving the layout untouched")
        return svg + "\n</svg>\n"

    width = columns[-1] + 12 + CELL_X_OFFSET
    overlay = build_overlay(svg, columns, columns[-1] + 12)
    svg = svg + "\n" + overlay + "\n</svg>\n"

    svg = re.sub(
        r'viewBox="[^"]*"',
        f'viewBox="0 {VIEWBOX_TOP} {width:.0f} {VIEWBOX_BOTTOM - VIEWBOX_TOP}"',
        svg,
        count=1,
    )
    svg = re.sub(
        r'(<svg[^>]*?)\swidth="[0-9.]+"',
        rf'\1 width="{width:.0f}"',
        svg,
        count=1,
    )
    svg = re.sub(
        r'(<svg[^>]*?)\sheight="[0-9.]+"',
        rf'\1 height="{VIEWBOX_BOTTOM - VIEWBOX_TOP}"',
        svg,
        count=1,
    )
    return svg


def main(argv: list[str]) -> int:
    logging.basicConfig(
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
        level=logging.INFO,
    )

    path = Path(argv[1]) if len(argv) > 1 else DEFAULT_SVG
    if not path.exists():
        log.error("Missing snake SVG: %s", path)
        return 1

    svg = path.read_text(encoding="utf-8")
    finalized = finalize(svg)

    if finalized == svg:
        log.info("Snake already finalized: %s", path)
        return 0

    path.write_text(finalized, encoding="utf-8")
    log.info("Snake finalized: %s", path)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
