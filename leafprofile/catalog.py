"""SQLite persistence for reference snapshots and immutable verdicts."""

from contextlib import closing, contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3

from .matcher import Reference
from .samples import references


SCHEMA = """
CREATE TABLE IF NOT EXISTS cases (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, sketch TEXT NOT NULL,
    created_at TEXT NOT NULL, source_id TEXT, change TEXT
);
CREATE TABLE IF NOT EXISTS refs (
    id TEXT PRIMARY KEY, taxon TEXT NOT NULL, title TEXT NOT NULL,
    sketch TEXT NOT NULL, case_id TEXT UNIQUE REFERENCES cases(id)
);
CREATE TABLE IF NOT EXISTS verdicts (
    id TEXT PRIMARY KEY, case_id TEXT NOT NULL REFERENCES cases(id),
    created_at TEXT NOT NULL, result TEXT NOT NULL, reference_ids TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS verdicts_case ON verdicts(case_id);
"""


def now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.executescript(SCHEMA)
            self._migrate_cases(db)
            db.executemany(
                "INSERT OR IGNORE INTO refs VALUES (?, ?, ?, ?, NULL)",
                [(ref["id"], ref["taxon"], ref["title"], encode(ref["sketch"])) for ref in references()],
            )

    @staticmethod
    def _migrate_cases(db):
        """Add revision-link columns to databases created by the baseline."""
        columns = {row["name"] for row in db.execute("PRAGMA table_info(cases)")}
        if "source_id" not in columns:
            db.execute("ALTER TABLE cases ADD COLUMN source_id TEXT")
        if "change" not in columns:
            db.execute("ALTER TABLE cases ADD COLUMN change TEXT")
        db.execute("CREATE INDEX IF NOT EXISTS cases_source ON cases(source_id)")

    @contextmanager
    def connection(self):
        with closing(sqlite3.connect(self.path, timeout=5)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            with db:
                yield db

    def snapshot(self):
        with self.connection() as db:
            return [Reference(row["id"], row["taxon"], row["title"], json.loads(row["sketch"]))
                    for row in db.execute("SELECT * FROM refs ORDER BY id")]

    def add_reference(self, ref, case_id):
        with self.connection() as db:
            changed = db.execute("INSERT INTO refs VALUES (?, ?, ?, ?, ?) ON CONFLICT(case_id) DO NOTHING",
                                 (ref.id, ref.taxon, ref.title, encode(ref.sketch), case_id)).rowcount
            if not changed:
                return dict(db.execute(
                    "SELECT id,taxon,title FROM refs WHERE case_id = ?", (case_id,)
                ).fetchone()), False
            return {"id": ref.id, "taxon": ref.taxon, "title": ref.title}, True

    def cases(self):
        with self.connection() as db:
            return [dict(row) for row in db.execute("""
                SELECT cases.id, title, cases.created_at, cases.source_id, COUNT(verdicts.id) AS runs
                FROM cases LEFT JOIN verdicts ON cases.id = verdicts.case_id
                GROUP BY cases.id ORDER BY cases.created_at DESC, cases.id LIMIT 40
            """)]

    @staticmethod
    def _revision_summary(row):
        change = json.loads(row["change"]) if row["change"] else None
        vein_index = change.get("vein_index") if change else None
        vein_kind = change.get("vein_kind") if change else None
        return {
            "id": row["id"], "title": row["title"], "created_at": row["created_at"],
            "runs": row["runs"], "change": change,
            # The edited location is exposed under several names so the
            # original case can point at both the new draft and the stroke.
            "vein_index": vein_index, "index": vein_index, "position": vein_index,
            "stroke_index": vein_index,
            "branch_index": change.get("branch_index") if change else None,
            "vein_kind": vein_kind, "kind": vein_kind,
            "label": change.get("label") if change else None,
            "before": change.get("before") if change else None,
            "after": change.get("after") if change else None,
        }

    def get_case(self, case_id):
        with self.connection() as db:
            row = db.execute("SELECT * FROM cases WHERE id = ?", (case_id,)).fetchone()
            if row is None:
                return None
            verdicts = db.execute("""
                SELECT * FROM verdicts WHERE case_id = ? ORDER BY created_at DESC, id
            """, (case_id,))
            enrolled = db.execute("SELECT id,taxon,title FROM refs WHERE case_id = ?", (case_id,)).fetchone()
            change = json.loads(row["change"]) if row["change"] else None
            revision_rows = db.execute("""
                SELECT c.id, c.title, c.created_at, c.change,
                       (SELECT COUNT(*) FROM verdicts v WHERE v.case_id = c.id) AS runs
                FROM cases c WHERE c.source_id = ? ORDER BY c.created_at ASC, c.id
            """, (case_id,)).fetchall()
            revisions = [self._revision_summary(item) for item in revision_rows]
            result = {
                **dict(row), "sketch": json.loads(row["sketch"]),
                "change": change, "revisions": revisions,
                # Linkage aliases for callers that name the origin differently.
                "vein_revisions": revisions, "amendments": revisions,
                "source_case_id": row["source_id"],
                "revision_of": row["source_id"],
                "parent_id": row["source_id"],
                "origin_id": row["source_id"],
                "enrolled": dict(enrolled) if enrolled else None,
                "verdicts": [
                    {"id": v["id"], "created_at": v["created_at"], "result": json.loads(v["result"]),
                     "reference_ids": json.loads(v["reference_ids"])}
                    for v in verdicts
                ],
            }
            if change:
                result["vein_index"] = change.get("vein_index")
                result["vein_kind"] = change.get("vein_kind")
                result["change_location"] = change.get("location")
            return result

    def save_verdict(self, case, verdict_id, result, reference_ids, *, new=False):
        with self.connection() as db:
            if new:
                db.execute(
                    "INSERT INTO cases (id, title, sketch, created_at, source_id, change) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (case["id"], case["title"], encode(case["sketch"]), now(),
                     case.get("source_id"),
                     encode(case["change"]) if case.get("change") is not None else None),
                )
            db.execute("INSERT INTO verdicts VALUES (?, ?, ?, ?, ?)",
                       (verdict_id, case["id"], now(), encode(result), encode(reference_ids)))
