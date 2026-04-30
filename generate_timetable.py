#!/usr/bin/env python3
"""
generate_timetable.py – Convert a CSV conference schedule into a standalone HTML timetable.

Usage:
    python3 generate_timetable.py <input.csv> [output.html] [options]

Options:
    --template PATH      HTML template to use (default: timetable_template.html
                         in the same directory as this script)
    --title TEXT         Page / header title (default: derived from CSV filename)
    --start-date YYYY-MM-DD
                         Date of the first day when the CSV Date column contains
                         day names (Monday, Tuesday, …).  Ignored when the CSV
                         already uses ISO dates (YYYY-MM-DD).
    --timezone TZ        IANA timezone of the conference (e.g. America/Montreal).
                         Adds TZID to iCal exports and converts times to UTC for
                         Google Calendar links.

CSV columns required:
    Date, Time, Place, Session, Session Type, Presentation, Focus, Award_Possible

    • Date field accepts either a day name ("Monday") or an ISO date ("2026-05-11").
      When ISO dates are used, --start-date is inferred automatically.
    • Presentation = "*"   → every presentation in that session is interesting
    • Focus        = "*"   → general / no specific focus
    • Focus        = "All" → all focus categories
    • Award_Possible = TRUE → session-level or presentation-level award eligibility
"""

import argparse
import csv
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

# ── Color configuration ───────────────────────────────────────────────────────

# Pool of visually distinct hues assigned round-robin to discovered focus values.
# Supports up to 10 unique non-neutral focuses; extend if needed.
HUE_POOL = [210, 28, 175, 285, 340, 45, 130, 260, 90, 195]

# Saturation used for real focuses and for neutral ones ("*", "All").
REAL_SAT    = 68
NEUTRAL_SAT = 12   # near-gray for wildcard / general focuses

# Neutral focus keys: rendered as near-gray regardless of hue pool
NEUTRAL_KEYS = {"*", "All"}

# Regex that matches an ISO date in the Date column (YYYY-MM-DD)
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# Lightness assigned per session type, from lightest (most informal / overview)
# to darkest (most selective / prestigious).  Types not listed here are appended
# after the known ones and share the remaining lightness range.
TYPE_ORDER = [
    "Educational",
    "Flash Presentation",
    "Plenary",
    "Power Pitch",
    "Poster",
    "Digital Poster",
    "Oral",
]
L_MAX = 84   # lightest type
L_MIN = 40   # darkest type


# ── CSV → JSON ────────────────────────────────────────────────────────────────

def _normalize(s: str) -> str:
    return " ".join(s.lower().split())


def parse_csv(path: Path) -> list[dict]:
    rows = []
    with open(path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            rows.append({k.strip(): v.strip() for k, v in row.items()})
    return rows


def build_sessions(rows: list[dict]) -> list[dict]:
    """Group CSV rows into session objects, merging rows with the same
    (date, time, place, session name, session type) case-insensitively."""

    groups: dict[tuple, list] = defaultdict(list)
    order: list[tuple] = []
    canonical: dict[tuple, tuple] = {}

    for row in rows:
        nkey = (
            row["Date"],
            _normalize(row["Time"]),
            _normalize(row["Place"]),
            _normalize(row["Session"]),
            _normalize(row["Session Type"]),
        )
        if nkey not in groups:
            order.append(nkey)
            canonical[nkey] = (
                row["Date"],
                row["Time"].strip(),
                row["Place"].strip(),
                row["Session"].strip(),
                row["Session Type"].strip(),
            )
        groups[nkey].append(row)

    sessions = []
    for nkey in order:
        entries = groups[nkey]
        date, time, place, name, stype = canonical[nkey]

        presentations: list[dict] = []
        all_interesting = False
        session_focus   = "*"
        session_award   = False

        for e in entries:
            title = e.get("Presentation", "").strip()
            focus = e.get("Focus", "*").strip() or "*"
            award = e.get("Award_Possible", "").strip().upper() == "TRUE"

            if title == "*":
                all_interesting = True
                session_focus   = focus
                if award:
                    session_award = True
            else:
                presentations.append({"title": title, "focus": focus, "award": award})
                if award:
                    session_award = True

        # If focus wasn't set by a wildcard row, infer from presentations.
        # If they share a single focus use it; if they span multiple, mark general.
        if session_focus in NEUTRAL_KEYS and presentations:
            real = [p["focus"] for p in presentations if p["focus"] not in NEUTRAL_KEYS]
            if real:
                distinct = set(real)
                session_focus = "*" if len(distinct) > 1 else next(iter(distinct))

        sessions.append({
            "date":          date,
            "time":          time,
            "place":         place,
            "name":          name,
            "type":          stype,
            "allInteresting": all_interesting,
            "focus":          session_focus,
            "sessionAward":   session_award,
            "presentations":  [] if all_interesting else presentations,
        })

    return sessions


# ── Color config ──────────────────────────────────────────────────────────────

def build_color_config(sessions: list[dict]) -> dict:
    """Dynamically assign hues to focus values and lightness to session types,
    based solely on what appears in the data."""

    # Collect focuses and types in order of first appearance
    seen_focuses: dict[str, None] = {}
    seen_types:   dict[str, None] = {}

    for s in sessions:
        seen_focuses.setdefault(s["focus"])
        seen_types.setdefault(s["type"])
        for p in s["presentations"]:
            seen_focuses.setdefault(p["focus"])

    all_focuses = list(seen_focuses)
    all_types   = list(seen_types)

    # Assign hues – neutral keys get hue=0 + low saturation
    focus_hues: dict[str, int] = {}
    focus_sat:  dict[str, int] = {}
    hue_idx = 0
    for f in all_focuses:
        if f in NEUTRAL_KEYS:
            focus_hues[f] = 0
            focus_sat[f]  = NEUTRAL_SAT
        else:
            focus_hues[f] = HUE_POOL[hue_idx % len(HUE_POOL)]
            focus_sat[f]  = REAL_SAT
            hue_idx += 1

    # Sort session types by canonical order; unknown types go to the end
    priority = {t: i for i, t in enumerate(TYPE_ORDER)}
    sorted_types = sorted(all_types, key=lambda t: (priority.get(t, 999), t))

    n = len(sorted_types)
    type_l: dict[str, int] = {}
    for i, t in enumerate(sorted_types):
        if n == 1:
            type_l[t] = (L_MAX + L_MIN) // 2
        else:
            type_l[t] = round(L_MAX - i * (L_MAX - L_MIN) / (n - 1))

    # Display names for focus values
    focus_names = {f: ("General" if f == "*" else f) for f in all_focuses}

    # Days in order of first appearance
    days = list(dict.fromkeys(s["date"] for s in sessions))

    # Neutral focuses are always shown even when a focus filter is active
    neutral_focuses = [f for f in all_focuses if f in NEUTRAL_KEYS]

    return {
        "focusHues":     focus_hues,
        "focusSat":      focus_sat,
        "typeL":         type_l,
        "focusNames":    focus_names,
        "days":          days,
        "neutralFocuses": neutral_focuses,
    }


# ── Template rendering ────────────────────────────────────────────────────────

PLACEHOLDER_DATA   = '"__SESSIONS_DATA__"'
PLACEHOLDER_CONFIG = '"__COLOR_CONFIG__"'
PLACEHOLDER_TITLE  = "__TITLE__"


def render_html(template: str, sessions: list[dict], config: dict, title: str) -> str:
    data_json   = json.dumps(sessions, ensure_ascii=False, separators=(",", ":"))
    config_json = json.dumps(config,   ensure_ascii=False, separators=(",", ":"))

    html = template
    html = html.replace(PLACEHOLDER_DATA,   data_json)
    html = html.replace(PLACEHOLDER_CONFIG, config_json)
    html = html.replace(PLACEHOLDER_TITLE,  title)
    return html


# ── CLI ───────────────────────────────────────────────────────────────────────

def _default_title(csv_path: Path) -> str:
    stem = csv_path.stem
    # Strip common suffixes like "- Monday", convert underscores/dashes to spaces
    stem = re.sub(r"\s*[-–]\s*\w+$", "", stem)
    return stem.replace("_", " ").strip() or stem


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Convert a CSV conference schedule to a standalone HTML timetable."
    )
    parser.add_argument("csv", help="Input CSV file")
    parser.add_argument("output", nargs="?", help="Output HTML file (default: <csv_stem>.html)")
    parser.add_argument(
        "--template",
        default=str(Path(__file__).parent / "timetable_template.html"),
        help="HTML template file (default: timetable_template.html beside this script)",
    )
    parser.add_argument("--title", default=None, help="Page title (default: derived from CSV name)")
    parser.add_argument(
        "--start-date",
        default=None,
        metavar="YYYY-MM-DD",
        help="Date of the first day when the CSV uses day names (Monday, …). "
             "Ignored when the CSV Date column already contains ISO dates.",
    )
    parser.add_argument(
        "--timezone",
        default=None,
        metavar="TZ",
        help="IANA timezone of the conference (e.g. America/Montreal). "
             "Adds TZID to iCal exports and converts times to UTC for Google Calendar.",
    )
    args = parser.parse_args(argv)

    csv_path = Path(args.csv)
    if not csv_path.exists():
        sys.exit(f"Error: CSV file not found: {csv_path}")

    template_path = Path(args.template)
    if not template_path.exists():
        sys.exit(f"Error: template not found: {template_path}")

    output_path = Path(args.output) if args.output else csv_path.with_suffix(".html")
    title = args.title or _default_title(csv_path)

    # Parse
    rows     = parse_csv(csv_path)
    sessions = build_sessions(rows)
    config   = build_color_config(sessions)

    # ── Date map and day labels ───────────────────────────────────────────────
    from datetime import date as _date, timedelta

    sample = config["days"][0] if config["days"] else ""
    using_iso_dates = bool(_ISO_DATE_RE.match(sample))

    if using_iso_dates:
        if args.start_date:
            print("Note: --start-date ignored (CSV already contains ISO dates).", file=sys.stderr)
        date_map  = {d: _date.fromisoformat(d).strftime("%Y%m%d") for d in config["days"]}
        day_labels = {d: _date.fromisoformat(d).strftime("%a %d %b") for d in config["days"]}
    elif args.start_date:
        start = _date.fromisoformat(args.start_date)
        date_map  = {d: (start + timedelta(days=i)).strftime("%Y%m%d")
                     for i, d in enumerate(config["days"])}
        day_labels = {d: d for d in config["days"]}
    else:
        date_map  = {}
        day_labels = {d: d for d in config["days"]}

    config["dateMap"]   = date_map
    config["dayLabels"] = day_labels

    # ── Timezone ──────────────────────────────────────────────────────────────
    if args.timezone and date_map:
        from zoneinfo import ZoneInfo
        from datetime import datetime
        tz = ZoneInfo(args.timezone)
        utc_offsets = {}
        for day, ds in date_map.items():
            dt = datetime(int(ds[:4]), int(ds[4:6]), int(ds[6:8]), 12, 0, tzinfo=tz)
            utc_offsets[day] = int(dt.utcoffset().total_seconds()) // 60
        config["timezone"]   = args.timezone
        config["utcOffsets"] = utc_offsets
    else:
        config["timezone"]   = None
        config["utcOffsets"] = {}

    # Render
    template = template_path.read_text(encoding="utf-8")
    html     = render_html(template, sessions, config, title)

    output_path.write_text(html, encoding="utf-8")
    print(f"Generated {output_path}  ({len(sessions)} sessions, {len(config['days'])} days)")


if __name__ == "__main__":
    main()
