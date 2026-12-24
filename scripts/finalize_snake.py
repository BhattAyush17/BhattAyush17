#!/usr/bin/env python3
"""
finalize_snake.py

Post-process the Platane/snk contribution snake SVG.

This script:
1. removes the progress bar rects and their CSS/keyframes
2. adds month labels along the top
3. adds a "Less -> More" legend
4. adds a monochrome terminal HUD (PASS / NODES / SILENCE + live cell ticker)
   synced via pure CSS @keyframes to the snake animation duration
5. tightens the viewBox to the content

It is idempotent: running it twice on the same file is safe.

Usage:
    python3 scripts/finalize_snake.py [path-to-svg]
"""

from __future__ import annotations

import calendar
import logging
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

DEFAULT_SVG = Path("assets/snake/github-contribution-grid-snake-dark.svg")

# Geometry of the snk grid.
CELL_PITCH = 16
CELL_X_OFFSET = 2
CELL_Y_OFFSET = 2
GRID_TOP = 2
GRID_BOTTOM = 110  # 7 rows * 16px + 12px cell

# Overlay geometry.
HUD_HEADER_Y = -20
MONTH_BASELINE_Y = -5
VIEWBOX_TOP = -34
LEGEND_SQUARE_Y = 123
LEGEND_BASELINE_Y = 133
VIEWBOX_BOTTOM = 144

MARKER_START = "<!-- snake-overlay-start -->"
MARKER_END = "<!-- snake-overlay-end -->"

MONTH_NAMES = [calendar.month_abbr[i] for i in range(1, 13)]

log = logging.getLogger("finalize_snake")


# ============================================================================
# REMOVAL
# ============================================================================

def strip_progress_bar(svg: str) -> str:
    """Remove the snk progress bar (``u`` rects + CSS + keyframes)."""

    svg = re.sub(r'\s*<rect class="u\s+[^"]*"[^>]*/>', "", svg)
    svg = re.sub(r"@keyframes u\d+\{(?:[^{}]|\{[^{}]*\})*\}", "", svg)
    svg = re.sub(r"\.u\.u\d+\{[^}]*\}", "", svg)
    svg = re.sub(r"(?<![\w.])\.u\{[^}]*\}", "", svg)

    def drop_if_below_grid(match: re.Match[str]) -> str:
        y = float(match.group(1))
        return "" if y > GRID_BOTTOM + 6 else match.group(0)

    svg = re.sub(
        r'\s*<rect(?![^>]*class="(?:c|s)[\s"])[^>]*\sy="(-?[0-9.]+)"[^>]*/>',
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
# PARSING & GEOMETRY
# ============================================================================

def parse_duration(svg: str) -> float:
    """Extract the snake animation duration in seconds (default 18s)."""

    match = re.search(r"animation\s*:[^;]*?(\d+(?:\.\d+)?)s", svg)
    if match:
        return float(match.group(1))
    match = re.search(r"animation-duration\s*:\s*(\d+(?:\.\d+)?)s", svg)
    return float(match.group(1)) if match else 18.0


def cell_columns(svg: str) -> list[float]:
    """X positions of the contribution cells, left to right."""

    xs = {
        float(match.group(1))
        for match in re.finditer(
            r'<rect class="c[^"]*"[^>]*\sx="([0-9.]+)"',
            svg,
        )
    }
    return sorted(xs)


def parse_cells(
    svg: str,
    columns: list[float],
    today: date,
) -> tuple[list[dict], int, int]:
    """
    Parse contribution cells and estimate their eat time from snk keyframes.
    Returns (events, total_cells, silence_pct).
    """

    col_index = {round(x, 1): i for i, x in enumerate(columns)}
    days_since_sunday = (today.weekday() + 1) % 7
    last_sunday = today - timedelta(days=days_since_sunday)
    first_sunday = last_sunday - timedelta(days=7 * (len(columns) - 1))

    # Map each .cX class name to its first keyframe transition percentage.
    eat_pct: dict[str, float] = {}
    for kf in re.finditer(r"@keyframes (c\d+)\{([^}]+(?:\{[^}]*\}[^}]*)*)\}", svg):
        cls_name = kf.group(1)
        body = kf.group(2)
        stops = [float(s) for s in re.findall(r"(\d+(?:\.\d+)?)%\s*\{", body)]
        non_zero = [s for s in stops if 0.0 < s < 100.0]
        if non_zero:
            eat_pct[cls_name] = min(non_zero)

    # Also map CSS class -> initial color level (c0..c4).
    cell_level: dict[str, int] = {}
    for m in re.finditer(r"\.(c\d+)\{[^}]*fill\s*:\s*var\(--c(\d)\)", svg):
        cell_level[m.group(1)] = int(m.group(2))

    total_cells = 0
    empty_cells = 0
    events: list[dict] = []

    for m in re.finditer(
        r'<rect class="c\s+([^"]+)"[^>]*\sx="([0-9.]+)"[^>]*\sy="([0-9.]+)"',
        svg,
    ):
        classes = m.group(1).split()
        x = float(m.group(2))
        y = float(m.group(3))
        total_cells += 1

        col = col_index.get(round(x, 1))
        row = int(round((y - CELL_Y_OFFSET) / CELL_PITCH))
        if col is None or not (0 <= row <= 6):
            continue

        lvl = 0
        pct = None
        for cls in classes:
            if cls in cell_level:
                lvl = max(lvl, cell_level[cls])
            if cls in eat_pct and pct is None:
                pct = eat_pct[cls]

        if lvl == 0:
            empty_cells += 1
        elif pct is not None:
            cell_date = first_sunday + timedelta(days=col * 7 + row)
            events.append({"pct": pct, "date": cell_date.isoformat(), "lvl": lvl})

    events.sort(key=lambda e: e["pct"])
    silence_pct = int(round((empty_cells / total_cells) * 100)) if total_cells else 0
    return events, total_cells, silence_pct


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

def build_overlay(
    svg: str,
    columns: list[float],
    right: float,
) -> str:

    today = datetime.now(timezone.utc).date()
    duration = parse_duration(svg)
    positions = month_positions(columns, today)
    events, total_cells, silence_pct = parse_cells(svg, columns, today)

    # Sample up to 24 evenly spaced events so the CSS stays compact.
    max_samples = 24
    if len(events) > max_samples:
        step = len(events) / max_samples
        sampled = [events[int(i * step)] for i in range(max_samples)]
    else:
        sampled = events

    parts: list[str] = [MARKER_START]

    # ------------------------------------------------------------------
    # CSS Keyframes for the live HUD ticker
    # ------------------------------------------------------------------
    css_lines: list[str] = [
        '<style class="snake-hud-style">',
        ".hud-frame { opacity: 0; }",
    ]

    if sampled:
        for idx, ev in enumerate(sampled):
            start = ev["pct"]
            end = sampled[idx + 1]["pct"] if idx + 1 < len(sampled) else 94.0
            if end <= start:
                end = min(94.0, start + 1.0)
            s_off = max(0.0, start - 0.05)
            e_off = min(99.9, end - 0.05)
            css_lines.append(
                f"@keyframes hud-f-{idx}{{"
                f"0%,{s_off:.2f}%{{opacity:0}}"
                f"{start:.2f}%,{e_off:.2f}%{{opacity:1}}"
                f"{end:.2f}%,100%{{opacity:0}}}}"
            )
            css_lines.append(
                f".hud-f-{idx}{{animation:hud-f-{idx} {duration:.2f}s linear infinite;}}"
            )

        # Reset state at the tail of the loop
        css_lines.append(
            "@keyframes hud-reset{0%,93.9%{opacity:0}94%,99.5%{opacity:1}100%{opacity:0}}"
        )
        css_lines.append(
            f".hud-reset{{animation:hud-reset {duration:.2f}s linear infinite;}}"
        )
    else:
        css_lines.append(".hud-reset{opacity:1;}")

    css_lines.append("</style>")
    parts.extend(css_lines)

    # ------------------------------------------------------------------
    # Top HUD Header Bar
    # ------------------------------------------------------------------
    parts.append(
        '<g class="snake-hud-header" '
        'font-family="JetBrains Mono, ui-monospace, SFMono-Regular, Menlo, monospace" '
        'font-size="9.5">'
    )
    parts.append(
        f'<text x="{CELL_X_OFFSET}" y="{HUD_HEADER_Y}" fill="#6e7681">'
        "$ git log --graph --oneline --all</text>"
    )
    parts.append(
        f'<text x="{right:.1f}" y="{HUD_HEADER_Y}" text-anchor="end" fill="#8b949e">'
        f'PASS: 01  |  NODES: {len(events):03d}/{total_cells:03d}  |  '
        f'SILENCE: {silence_pct}%</text>'
    )
    parts.append("</g>")

    # ------------------------------------------------------------------
    # Month labels
    # ------------------------------------------------------------------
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

    # ------------------------------------------------------------------
    # Bottom-Left Live Ticker
    # ------------------------------------------------------------------
    parts.append(
        '<g class="snake-hud-ticker" '
        'font-family="JetBrains Mono, ui-monospace, SFMono-Regular, Menlo, monospace" '
        'font-size="9.5">'
    )
    parts.append(
        f'<rect x="{CELL_X_OFFSET}" y="{LEGEND_SQUARE_Y - 3}" width="250" height="18" '
        f'rx="3" fill="#0d1117" stroke="#30363d" stroke-width="1" />'
    )

    for idx, ev in enumerate(sampled):
        parts.append(f'<g class="hud-frame hud-f-{idx}">')
        parts.append(
            f'<text x="{CELL_X_OFFSET + 8}" y="{LEGEND_BASELINE_Y}" fill="#e6edf3">'
            f'&gt; {ev["date"]}  ::  lvl {ev["lvl"]}</text>'
        )
        if ev["lvl"] >= 4:
            parts.append(
                f'<rect x="{CELL_X_OFFSET + 186}" y="{LEGEND_SQUARE_Y - 0.5}" '
                f'width="54" height="13" rx="2" fill="#e6edf3" />'
            )
            parts.append(
                f'<text x="{CELL_X_OFFSET + 213}" y="{LEGEND_BASELINE_Y - 0.5}" '
                f'text-anchor="middle" font-size="8" font-weight="700" '
                f'fill="#0d1117">PEAK HIT</text>'
            )
        parts.append("</g>")

    parts.append(
        f'<text class="hud-frame hud-reset" x="{CELL_X_OFFSET + 8}" '
        f'y="{LEGEND_BASELINE_Y}" fill="#8b949e">'
        '&gt; BUFFER EMPTY — REINDEXING...</text>'
    )
    parts.append("</g>")

    # ------------------------------------------------------------------
    # Less -> More legend
    # ------------------------------------------------------------------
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
