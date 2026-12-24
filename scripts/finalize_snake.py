#!/usr/bin/env python3
"""
finalize_snake.py

Post-process the Platane/snk contribution snake SVG.

This script:
1. removes the progress bar rects and their CSS/keyframes
2. adds month labels along the top
3. adds a "Less -> More" legend
4. adds a crisp, non-overlapping bottom-left live ticker synced to the
   snake's exact animation cycle using CSS `step-end` (zero cross-fade blur):
       YYYY-MM-DD  ::  <count or lvl N>
5. tightens the viewBox to the content

Usage:
    python3 scripts/finalize_snake.py [path-to-svg] [optional-contributions.json]

Optional contributions JSON format:
    {
        "2026-11-18": 7,
        "2026-12-03": 12
    }
"""

from __future__ import annotations

import calendar
import json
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

# Overlay geometry (tightened back to top month labels).
MONTH_BASELINE_Y = -5
VIEWBOX_TOP = -18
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
    level: int  # 1..4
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
    """Read the exact snk animation duration (e.g. '12000ms' or '18s')."""

    for pattern in (
        r"\.c\s*\{[^}]*animation[^;]*?(\d+(?:\.\d+)?(?:ms|s))",
        r"\.s\s*\{[^}]*animation[^;]*?(\d+(?:\.\d+)?(?:ms|s))",
        r"animation-duration:\s*(\d+(?:\.\d+)?(?:ms|s))",
        r"animation\s*:[^;]*?(\d+(?:\.\d+)?(?:ms|s))",
    ):
        match = re.search(pattern, svg)
        if match:
            return match.group(1)

    return "12000ms"


def extract_eaten_cells(
    svg: str,
    columns: list[float],
    today: date,
) -> list[EatenCell]:
    """
    Parse every contribution cell and map its snk keyframe percentage
    to the exact calendar date and intensity level.
    """
    if not columns:
        return []

    col_index_map = {round(x, 1): i for i, x in enumerate(columns)}
    days_since_sunday = (today.weekday() + 1) % 7
    last_sunday = today - timedelta(days=days_since_sunday)
    first_sunday = last_sunday - timedelta(days=7 * (len(columns) - 1))

    # Map any cell keyframe name (e.g. "c0", "c12") -> exact % when eaten
    eat_pct_map: dict[str, float] = {}
    for kf_match in re.finditer(
        r"@keyframes\s+([a-zA-Z0-9_-]+)\s*\{((?:[^{}]|\{[^{}]*\})*)\}",
        svg,
    ):
        kf_name = kf_match.group(1)
        if kf_name.startswith(("s", "u")):
            continue
        body = kf_match.group(2)

        pct_match = re.search(
            r"([0-9.]+)%\s*\{[^}]*var\(--c(?:0|e|b)\)",
            body,
        )
        if pct_match:
            eat_pct_map[kf_name] = float(pct_match.group(1))
            continue

        stops = [
            float(s)
            for s in re.findall(r"([0-9.]+)%\s*\{", body)
            if 0.0 < float(s) < 100.0
        ]
        if stops:
            eat_pct_map[kf_name] = min(stops)

    eaten: list[EatenCell] = []
    active_fallback: list[tuple[float, float, int, date]] = []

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
                pct=1.0 + (i / n) * 95.0,
                x=x,
                y=y,
                level=lvl,
                cell_date=dt,
            )
            for i, (x, y, lvl, dt) in enumerate(active_fallback)
        ]

    # Deduplicate cells eaten at the exact same timestamp so two texts
    # never occupy the same frame and blur together.
    deduped: list[EatenCell] = []
    for cell in eaten:
        if deduped and abs(cell.pct - deduped[-1].pct) < 0.05:
            # Keep the higher-intensity cell for that instant.
            if cell.level >= deduped[-1].level:
                deduped[-1] = cell
            continue
        deduped.append(cell)

    return deduped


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

def build_ticker(
    eaten: list[EatenCell],
    duration: str,
    counts_by_date: dict[str, int] | None = None,
) -> list[str]:
    """
    Build the crisp, non-overlapping bottom-left ticker using `step-end`:
        YYYY-MM-DD  ::  7 commits   (when counts_by_date JSON is provided)
        YYYY-MM-DD  ::  lvl 4       (fallback when only the SVG is available)
    """
    parts: list[str] = []
    events = eaten
    num_events = len(events)

    parts.append("<style>")
    parts.append(
        ".hud-mono { font-family: ui-monospace, SFMono-Regular, "
        "Menlo, Monaco, Consolas, monospace; font-size: 9.5px; }"
    )
    parts.append(".hud-item { opacity: 0; }")

    for idx, cell in enumerate(events):
        start = max(0.0, cell.pct)
        end = events[idx + 1].pct if idx + 1 < num_events else 100.0
        if end <= start:
            continue

        kf = f"hud-evt-{idx}"
        # `step-end` guarantees instant 0 <-> 1 opacity switching with
        # zero cross-fade blending between consecutive dates.
        if start == 0.0:
            parts.append(
                f"@keyframes {kf} {{"
                f"0% {{ opacity: 1; }}"
                f"{end:.3f}% {{ opacity: 0; }}"
                f"100% {{ opacity: 0; }}"
                f"}}"
            )
        else:
            parts.append(
                f"@keyframes {kf} {{"
                f"0% {{ opacity: 0; }}"
                f"{start:.3f}% {{ opacity: 1; }}"
                f"{end:.3f}% {{ opacity: 0; }}"
                f"100% {{ opacity: 0; }}"
                f"}}"
            )

        parts.append(
            f".{kf} {{ animation: {kf} {duration} step-end infinite; }}"
        )

    parts.append("</style>")

    # Bottom-left box opposite the Less -> More legend
    box_width = 186 if counts_by_date else 156
    parts.append('<g class="snake-hud-ticker hud-mono">')
    parts.append(
        f'<rect x="{CELL_X_OFFSET}" y="{LEGEND_SQUARE_Y - 2}" '
        f'width="{box_width}" height="16" rx="3" '
        f'fill="#0d1117" stroke="#21262d" stroke-width="1" />'
    )

    ticker_x = CELL_X_OFFSET + 10

    for idx, cell in enumerate(events):
        date_str = cell.cell_date.isoformat()
        if counts_by_date and date_str in counts_by_date:
            c = counts_by_date[date_str]
            label = f"{c} commit" if c == 1 else f"{c} commits"
        else:
            label = f"lvl {cell.level}"

        parts.append(
            f'<text class="hud-item hud-evt-{idx}" '
            f'x="{ticker_x}" y="{LEGEND_BASELINE_Y}" fill="#c9d1d9">'
            f'{date_str}  <tspan fill="#484f58">::</tspan>  {label}'
            f"</text>"
        )

    parts.append("</g>")
    return parts


def build_overlay(
    svg: str,
    columns: list[float],
    right: float,
    counts_by_date: dict[str, int] | None = None,
) -> str:
    today = datetime.now(timezone.utc).date()

    positions = month_positions(columns, today)
    duration = extract_animation_duration(svg)
    eaten = extract_eaten_cells(svg, columns, today)

    parts: list[str] = [MARKER_START]
    parts.extend(
        build_ticker(
            eaten=eaten,
            duration=duration,
            counts_by_date=counts_by_date,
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


def finalize(
    svg: str,
    counts_by_date: dict[str, int] | None = None,
) -> str:
    svg = strip_overlay(svg)
    svg = strip_progress_bar(svg)
    svg = re.sub(r"\s*</svg>\s*$", "", svg)

    columns = cell_columns(svg)
    if not columns:
        log.warning("No contribution cells found - leaving the layout untouched")
        return svg + "\n</svg>\n"

    width = columns[-1] + 12 + CELL_X_OFFSET
    overlay = build_overlay(
        svg,
        columns,
        columns[-1] + 12,
        counts_by_date=counts_by_date,
    )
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

    counts_by_date: dict[str, int] | None = None
    if len(argv) > 2:
        counts_path = Path(argv[2])
        if counts_path.exists():
            raw = json.loads(counts_path.read_text(encoding="utf-8"))
            counts_by_date = {str(k): int(v) for k, v in raw.items()}
            log.info("Loaded %d daily contribution counts from %s", len(counts_by_date), counts_path)
        else:
            log.warning("Counts JSON not found (%s) — falling back to lvl N", counts_path)

    svg = path.read_text(encoding="utf-8")
    finalized = finalize(svg, counts_by_date=counts_by_date)

    if finalized == svg:
        log.info("Snake already finalized: %s", path)
        return 0

    path.write_text(finalized, encoding="utf-8")
    log.info("Snake finalized: %s", path)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
