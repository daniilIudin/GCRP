"""Equal phase weights for the diagram, independent of time and request retries."""

from __future__ import annotations

from contextlib import closing
from math import ceil
from pathlib import Path
import sqlite3


def _fraction(done, total):
    return max(0., min(1., done / total)) if total > 0 else 0.


def table_fraction(table):
    # One initial count, the original pages, one final count. A cached or
    # retried request never adds a unit. Empty tables still need both counts.
    if table is None or table.total is None:
        return 0.
    if table.original_page_size and table.total:
        # A smaller recovery page must not change the weight of the two COUNTs.
        original = ceil(table.total / table.original_page_size)
        return (1 + original * _fraction(table.received, table.total)) / (original + 2)
    if table.packages is not None:
        received, pages = table.packages
        return (1 + min(received, pages)) / (pages + 2)
    if not table.total:
        return .5
    return (1 + _fraction(table.received, table.total)) / 3


def delivery_steps(config, datasets):
    products = config.get("delivery") or ()
    scope = datasets.get("delivery_scope") or {}
    if not products or not scope.get("batch_size"):
        return None
    size, count = scope["batch_size"], scope["input_source_count"]
    total = ((count + size - 1) // size) * len(products)
    # Each flagged-empty slice accounts for all products in that slice.
    done = len(datasets.get("delivery", {})) + len(scope.get("empty_flag_batches", {})) * len(products)
    return min(done, total), total


def download_fraction(progress, config, datasets):
    """Give each planned TAP table, optional delivery and image step one unit."""
    tables = progress.tap_tables or progress.partial_tables
    if tables and tables[1]:
        done, total = tables
        if progress.table:
            done += table_fraction(progress.table)
        elif progress.parallel_packages:
            done += sum(_fraction(n, m) for _, n, m in progress.parallel_packages)
        elif progress.packages:
            done += _fraction(*progress.packages)
        done = min(done, total)
    else:
        # Legacy checkpoints sometimes give just one count or a batch plan.
        total = 1
        done = table_fraction(progress.table)
        if progress.supplemental_packages:
            done = _fraction(*progress.supplemental_packages)
        elif progress.packages:
            done = _fraction(*progress.packages)
    if config.get("delivery"):
        total += 1
        if progress.delivery:
            n, m = progress.delivery
            done += _fraction(n, m) if m else 1
    if config.get("images"):
        total += 1
        done += datasets.get("images", {}).get("status") == "complete_for_image_metadata_snapshot"
    return _fraction(done, total)


def phase_fractions(progress, config, datasets):
    raw = (download_fraction(progress, config, datasets),
           _fraction(progress.preparation_steps or 0, 3),
           # Only the saved final run state confirms the last step.
           _fraction(min(progress.analysis_steps or 0, 2), 3))
    return tuple(1. if state == "complete" else 0. if state == "pending" else value
                 for state, value in zip(progress.phases, raw))


def retained_fractions(root: Path, run_id, fractions):
    """Keep the highest displayed checkpoint per run across tabs and retries.

    This small UI cache is separate from the science database and exports.
    A busy or read-only cache must not impede viewing the actual measurements.
    """
    if not run_id or fractions == (1., 1., 1.):
        return fractions
    path = root / "display_progress.sqlite"
    if not any(fractions) and not path.exists():
        return fractions
    try:
        with closing(sqlite3.connect(path, timeout=.25)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS progress (
                run_id TEXT PRIMARY KEY, download REAL, preparation REAL, analysis REAL)""")
            query = "SELECT download, preparation, analysis FROM progress WHERE run_id=?"
            previous = db.execute(query, (run_id,)).fetchone() or (0., 0., 0.)
            if all(old >= new for old, new in zip(previous, fractions)):
                return previous
            db.execute("""INSERT INTO progress VALUES (?,?,?,?) ON CONFLICT(run_id) DO UPDATE SET
                download=max(download,excluded.download),
                preparation=max(preparation,excluded.preparation),
                analysis=max(analysis,excluded.analysis)""", (run_id, *fractions))
            return db.execute(query, (run_id,)).fetchone()
    except sqlite3.Error:
        return fractions
