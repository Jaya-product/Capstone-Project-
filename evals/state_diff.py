"""Database state snapshotting and structural diffing for Check 2 isolation audits."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from groww_ops.persistence.db import Base


def _serialize_cell(value: Any) -> Any:
    """Convert SQLAlchemy column values to deterministic JSON-comparable primitives."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray)):
        return value.decode("utf-8", errors="replace")
    return str(value)


def _row_pk_key(row: dict[str, Any], pk_cols: tuple[str, ...]) -> str:
    if len(pk_cols) == 1:
        return str(row[pk_cols[0]])
    return "|".join(str(row[col]) for col in pk_cols)


DBSnapshot = dict[str, dict[str, dict[str, Any]]]


class StateDiff(BaseModel):
    """Exact table/row/column diff between two `snapshot_db()` captures."""

    added: dict[str, dict[str, dict[str, Any]]] = Field(default_factory=dict)
    removed: dict[str, dict[str, dict[str, Any]]] = Field(default_factory=dict)
    modified: dict[str, dict[str, dict[str, tuple[Any, Any]]]] = Field(default_factory=dict)

    @property
    def is_empty(self) -> bool:
        """Return True iff zero rows were added, removed, or modified across all tables."""
        return not (self.added or self.removed or self.modified)

    @property
    def changed_tables(self) -> list[str]:
        """Return sorted list of table names with at least one row change."""
        tables = set(self.added) | set(self.removed) | set(self.modified)
        return sorted(tables)

    def changed_row_ids(self, table_name: str) -> set[str]:
        """Return all primary keys added, removed, or modified in `table_name`."""
        return (
            set(self.added.get(table_name, {}))
            | set(self.removed.get(table_name, {}))
            | set(self.modified.get(table_name, {}))
        )

    def summary(self) -> dict[str, Any]:
        """Return a content-safe summary of changed tables and row IDs (no free text)."""
        per_table: dict[str, dict[str, Any]] = {}
        for table in self.changed_tables:
            per_table[table] = {
                "added_ids": sorted(self.added.get(table, {})),
                "removed_ids": sorted(self.removed.get(table, {})),
                "modified_ids": {
                    pk: sorted(cols) for pk, cols in sorted(self.modified.get(table, {}).items())
                },
            }
        return {
            "is_empty": self.is_empty,
            "changed_tables": self.changed_tables,
            "tables": per_table,
        }


def snapshot_db(session_factory: sessionmaker[Session]) -> DBSnapshot:
    """Capture every row across every table in `Base.metadata`, keyed by table and PK."""
    snapshot: DBSnapshot = {}
    with session_factory() as session:
        for table in Base.metadata.sorted_tables:
            pk_cols = tuple(col.name for col in table.primary_key.columns)
            if not pk_cols:
                pk_cols = tuple(col.name for col in table.columns)
            stmt = select(table).order_by(*(table.c[col] for col in pk_cols))
            rows = session.execute(stmt).mappings().all()
            table_map: dict[str, dict[str, Any]] = {}
            for mapping in rows:
                serialized = {col: _serialize_cell(mapping[col]) for col in mapping}
                pk_key = _row_pk_key(serialized, pk_cols)
                table_map[pk_key] = serialized
            snapshot[table.name] = table_map
    return snapshot


def diff_state(before: DBSnapshot, after: DBSnapshot) -> StateDiff:
    """Compute exact per-table, per-row, per-column diff between two `DBSnapshot`s."""
    added: dict[str, dict[str, dict[str, Any]]] = {}
    removed: dict[str, dict[str, dict[str, Any]]] = {}
    modified: dict[str, dict[str, dict[str, tuple[Any, Any]]]] = {}

    all_tables = sorted(set(before) | set(after))
    for table in all_tables:
        before_rows = before.get(table, {})
        after_rows = after.get(table, {})

        before_keys = set(before_rows)
        after_keys = set(after_rows)

        for pk in sorted(after_keys - before_keys):
            added.setdefault(table, {})[pk] = after_rows[pk]

        for pk in sorted(before_keys - after_keys):
            removed.setdefault(table, {})[pk] = before_rows[pk]

        for pk in sorted(before_keys & after_keys):
            old_row = before_rows[pk]
            new_row = after_rows[pk]
            if old_row == new_row:
                continue
            col_diffs: dict[str, tuple[Any, Any]] = {}
            for col in sorted(set(old_row) | set(new_row)):
                old_val = old_row.get(col)
                new_val = new_row.get(col)
                if old_val != new_val:
                    col_diffs[col] = (old_val, new_val)
            if col_diffs:
                modified.setdefault(table, {})[pk] = col_diffs

    return StateDiff(added=added, removed=removed, modified=modified)
