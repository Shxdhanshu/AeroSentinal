"""[7] Database and frame indexing (SQLite).

Every row belongs to a session (one scenario run or one video), so several runs can live in one file.
Saves are upserts keyed on (session_id, id): running the same scenario twice updates rows instead
of duplicating them. All SQL uses ? parameters; table/column names are never built from input.

Frames are searchable by frame id, time (clock or ISO datetime, midnight-safe), object type,
location, event, and free text (FTS5 over descriptions).
"""
from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import config
from modules.logger import get_logger
from modules.models import Alert, Detection, Event, Frame, Telemetry, Track

log = get_logger(__name__)

SCHEMA_VERSION = 2  # bump when tables change; older files are rebuilt (all data is regenerable)
TABLES = ["frames_fts", "alerts", "event_frames", "events", "tracks", "detections", "telemetry", "frames", "sessions"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT PRIMARY KEY, source TEXT, start_date TEXT, created_at TEXT
);
CREATE TABLE IF NOT EXISTS frames (
    session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
    frame_id INTEGER NOT NULL,
    ts TEXT NOT NULL, abs_s INTEGER, dt TEXT, zone TEXT,
    description TEXT, image_path TEXT, source TEXT, frame_number INTEGER, video_time_s REAL,
    PRIMARY KEY (session_id, frame_id)
);
CREATE TABLE IF NOT EXISTS telemetry (
    session_id TEXT NOT NULL, frame_id INTEGER NOT NULL,
    ts TEXT, lat REAL, lon REAL, altitude REAL, speed REAL, heading REAL, battery REAL, zone TEXT,
    PRIMARY KEY (session_id, frame_id),
    FOREIGN KEY (session_id, frame_id) REFERENCES frames(session_id, frame_id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS detections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL, frame_id INTEGER NOT NULL, det_index INTEGER NOT NULL,
    label TEXT NOT NULL, color TEXT, make TEXT, model TEXT, action TEXT, confidence REAL,
    x1 INTEGER, y1 INTEGER, x2 INTEGER, y2 INTEGER, attributes TEXT,
    event_id INTEGER, track_id INTEGER,
    UNIQUE (session_id, frame_id, det_index),
    FOREIGN KEY (session_id, frame_id) REFERENCES frames(session_id, frame_id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS tracks (
    session_id TEXT NOT NULL, track_id INTEGER NOT NULL,
    label TEXT, signature TEXT, identity_evidence TEXT, attributes TEXT,
    first_seen_ts TEXT, last_seen_ts TEXT, sightings INTEGER, entry_count INTEGER, exit_count INTEGER,
    zones_visited TEXT,
    PRIMARY KEY (session_id, track_id)
);
CREATE TABLE IF NOT EXISTS events (
    session_id TEXT NOT NULL, event_id INTEGER NOT NULL, track_id INTEGER,
    label TEXT, zone TEXT, activity TEXT, status TEXT, close_reason TEXT,
    start_ts TEXT, end_ts TEXT, start_abs_s INTEGER, end_abs_s INTEGER, start_dt TEXT, end_dt TEXT,
    duration_s INTEGER, frame_count INTEGER, time_of_day TEXT, identity_evidence TEXT,
    attributes TEXT, actions TEXT,
    PRIMARY KEY (session_id, event_id)
);
CREATE TABLE IF NOT EXISTS event_frames (
    session_id TEXT NOT NULL, event_id INTEGER NOT NULL, frame_id INTEGER NOT NULL,
    PRIMARY KEY (session_id, event_id, frame_id)
);
CREATE TABLE IF NOT EXISTS alerts (
    session_id TEXT NOT NULL, alert_id INTEGER NOT NULL,
    ts TEXT, dt TEXT, abs_s INTEGER, category TEXT, severity TEXT, severity_rank INTEGER, location TEXT,
    event_id INTEGER, track_id INTEGER, frame_id INTEGER, title TEXT,
    explanation TEXT, recommended_action TEXT, evidence TEXT,
    status TEXT NOT NULL DEFAULT 'active', status_changed_at TEXT,
    PRIMARY KEY (session_id, alert_id)
);
CREATE VIRTUAL TABLE IF NOT EXISTS frames_fts USING fts5(session_id UNINDEXED, frame_id UNINDEXED, description);

CREATE INDEX IF NOT EXISTS idx_frames_ts ON frames(session_id, ts);
CREATE INDEX IF NOT EXISTS idx_frames_abs ON frames(session_id, abs_s);
CREATE INDEX IF NOT EXISTS idx_frames_dt ON frames(dt);
CREATE INDEX IF NOT EXISTS idx_frames_zone ON frames(session_id, zone);
CREATE INDEX IF NOT EXISTS idx_tel_zone ON telemetry(session_id, zone);
CREATE INDEX IF NOT EXISTS idx_det_label ON detections(session_id, label);
CREATE INDEX IF NOT EXISTS idx_det_frame ON detections(session_id, frame_id);
CREATE INDEX IF NOT EXISTS idx_det_event ON detections(session_id, event_id);
CREATE INDEX IF NOT EXISTS idx_det_track ON detections(session_id, track_id);
CREATE INDEX IF NOT EXISTS idx_events_track ON events(session_id, track_id);
CREATE INDEX IF NOT EXISTS idx_events_zone ON events(session_id, zone);
CREATE INDEX IF NOT EXISTS idx_events_start ON events(session_id, start_abs_s);
CREATE INDEX IF NOT EXISTS idx_events_activity ON events(session_id, activity);
CREATE INDEX IF NOT EXISTS idx_ef_frame ON event_frames(session_id, frame_id);
CREATE INDEX IF NOT EXISTS idx_alerts_status ON alerts(session_id, status, severity_rank);
CREATE INDEX IF NOT EXISTS idx_alerts_category ON alerts(session_id, category);
CREATE INDEX IF NOT EXISTS idx_alerts_event ON alerts(session_id, event_id);
"""

SEVERITY_RANK = {"LOW": 0, "MEDIUM": 1, "HIGH": 2, "CRITICAL": 3}
CLOCK_RE = re.compile(r"^\d{2}:\d{2}:\d{2}$")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _json(value: Any) -> str | None:
    return None if value is None else json.dumps(value, default=str)


class Database:
    def __init__(self, db_path: Path | str = config.DB_PATH) -> None:
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        try:
            self.conn = sqlite3.connect(self.db_path, check_same_thread=False, timeout=30)  # wait out a busy writer
        except sqlite3.Error as exc:
            log.error("Could not open database %s: %s", self.db_path, exc)
            raise
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        if self.db_path != ":memory:":
            self.conn.execute("PRAGMA journal_mode = WAL")  # safe concurrent reads from the dashboard
        self._depth = 0

    def __enter__(self) -> Database:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def close(self) -> None:
        self.conn.close()

    def __del__(self) -> None:  # discarded without close() (e.g. a cleared Streamlit cache): don't leak the file handle
        try:
            self.conn.close()
        except Exception:
            pass

    # --- schema & transactions ----------------------------------------------------------

    def init_schema(self) -> None:
        try:
            version = self.conn.execute("PRAGMA user_version").fetchone()[0]
            if version != SCHEMA_VERSION and self.table_names():
                log.warning("Database schema v%s is outdated (need v%s); rebuilding tables.", version, SCHEMA_VERSION)
                for table in TABLES + ["sessions_old"]:
                    self.conn.execute(f"DROP TABLE IF EXISTS {table}")  # fixed names, not user input
            self.conn.executescript(SCHEMA)
            self.conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            self.conn.commit()
            log.info("Database ready at %s", self.db_path)
        except sqlite3.Error as exc:
            log.error("Schema creation failed: %s", exc)
            raise

    def table_names(self) -> list[str]:
        rows = self.conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        return [r["name"] for r in rows]

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Group many saves into one commit; rolls everything back on error. Nestable."""
        self._depth += 1
        try:
            yield
            if self._depth == 1:
                self.conn.commit()
        except Exception:
            if self._depth == 1:
                self.conn.rollback()
            raise
        finally:
            self._depth -= 1

    def _rows(self, sql: str, params: tuple | list = ()) -> list[dict[str, Any]]:
        return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    # --- saving -------------------------------------------------------------------------

    def save_session(self, session_id: str, source: str = "simulated", start_date: str | None = None) -> None:
        with self.transaction():
            self.conn.execute(
                """INSERT INTO sessions (session_id, source, start_date, created_at) VALUES (?, ?, ?, ?)
                   ON CONFLICT(session_id) DO UPDATE SET source=excluded.source, start_date=excluded.start_date""",
                (session_id, source, start_date, _now()))

    def delete_session(self, session_id: str) -> None:
        """Remove a run completely (frames cascade; other tables cleared explicitly)."""
        with self.transaction():
            for table in ["frames_fts", "alerts", "event_frames", "events", "tracks", "detections", "telemetry", "frames"]:
                self.conn.execute(f"DELETE FROM {table} WHERE session_id = ?", (session_id,))
            self.conn.execute("DELETE FROM sessions WHERE session_id = ?", (session_id,))

    def save_frame(self, session_id: str, frame: Frame, telemetry: Telemetry | None = None,
                   abs_s: int | None = None, dt: str | None = None) -> None:
        zone = telemetry.zone if telemetry else None
        with self.transaction():
            self.conn.execute(
                """INSERT INTO frames (session_id, frame_id, ts, abs_s, dt, zone, description, image_path, source,
                                      frame_number, video_time_s)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(session_id, frame_id) DO UPDATE SET
                     ts=excluded.ts, abs_s=excluded.abs_s, dt=excluded.dt, zone=excluded.zone,
                     description=excluded.description, image_path=excluded.image_path, source=excluded.source,
                     frame_number=excluded.frame_number, video_time_s=excluded.video_time_s""",
                (session_id, frame.frame_id, frame.ts, abs_s, dt, zone, frame.description, frame.image_path,
                 frame.source, frame.frame_number, frame.video_time_s))
            self.conn.execute("DELETE FROM frames_fts WHERE session_id = ? AND frame_id = ?", (session_id, frame.frame_id))
            if frame.description:
                self.conn.execute("INSERT INTO frames_fts (session_id, frame_id, description) VALUES (?, ?, ?)",
                                  (session_id, frame.frame_id, frame.description))
            if telemetry is not None:
                self.save_telemetry(session_id, frame.frame_id, telemetry)

    def save_telemetry(self, session_id: str, frame_id: int, t: Telemetry) -> None:
        with self.transaction():
            self.conn.execute(
                """INSERT INTO telemetry (session_id, frame_id, ts, lat, lon, altitude, speed, heading, battery, zone)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(session_id, frame_id) DO UPDATE SET
                     ts=excluded.ts, lat=excluded.lat, lon=excluded.lon, altitude=excluded.altitude,
                     speed=excluded.speed, heading=excluded.heading, battery=excluded.battery, zone=excluded.zone""",
                (session_id, frame_id, t.ts, t.lat, t.lon, t.altitude, t.speed, t.heading, t.battery, t.zone))
            self.conn.execute("UPDATE frames SET zone = ? WHERE session_id = ? AND frame_id = ?",
                              (t.zone, session_id, frame_id))

    def save_detections(self, session_id: str, frame_id: int, detections: list[Detection]) -> None:
        """Replaces the frame's detections, so saving the same frame twice never duplicates them."""
        with self.transaction():
            self.conn.execute("DELETE FROM detections WHERE session_id = ? AND frame_id = ?", (session_id, frame_id))
            for i, d in enumerate(detections):
                a = d.attributes
                x1, y1, x2, y2 = d.bbox if d.bbox else (None, None, None, None)
                self.conn.execute(
                    """INSERT INTO detections (session_id, frame_id, det_index, label, color, make, model, action,
                                              confidence, x1, y1, x2, y2, attributes, track_id)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (session_id, frame_id, i, d.label, a.get("color"), a.get("make"), a.get("model"), a.get("action"),
                     d.confidence, x1, y1, x2, y2, _json(a), d.track_id))

    def save_track(self, session_id: str, track: Track) -> None:
        d = track.to_dict()
        with self.transaction():
            self.conn.execute(
                """INSERT INTO tracks (session_id, track_id, label, signature, identity_evidence, attributes,
                                       first_seen_ts, last_seen_ts, sightings, entry_count, exit_count, zones_visited)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(session_id, track_id) DO UPDATE SET
                     label=excluded.label, signature=excluded.signature, identity_evidence=excluded.identity_evidence,
                     attributes=excluded.attributes, first_seen_ts=excluded.first_seen_ts,
                     last_seen_ts=excluded.last_seen_ts, sightings=excluded.sightings,
                     entry_count=excluded.entry_count, exit_count=excluded.exit_count,
                     zones_visited=excluded.zones_visited""",
                (session_id, d["track_id"], d["label"], d["signature"], d["identity_evidence"], _json(d["attributes"]),
                 d["first_seen_ts"], d["last_seen_ts"], d["sightings"], d["entry_count"], d["exit_count"],
                 _json(d["zones_visited"])))

    def save_event(self, session_id: str, event: Event) -> None:
        """Upserts the event, links it to its frames, and tags the matching detections."""
        d = event.to_dict()
        with self.transaction():
            self.conn.execute(
                """INSERT INTO events (session_id, event_id, track_id, label, zone, activity, status, close_reason,
                                       start_ts, end_ts, start_abs_s, end_abs_s, start_dt, end_dt, duration_s,
                                       frame_count, time_of_day, identity_evidence, attributes, actions)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(session_id, event_id) DO UPDATE SET
                     track_id=excluded.track_id, label=excluded.label, zone=excluded.zone, activity=excluded.activity,
                     status=excluded.status, close_reason=excluded.close_reason, start_ts=excluded.start_ts,
                     end_ts=excluded.end_ts, start_abs_s=excluded.start_abs_s, end_abs_s=excluded.end_abs_s,
                     start_dt=excluded.start_dt, end_dt=excluded.end_dt, duration_s=excluded.duration_s,
                     frame_count=excluded.frame_count, time_of_day=excluded.time_of_day,
                     identity_evidence=excluded.identity_evidence, attributes=excluded.attributes,
                     actions=excluded.actions""",
                (session_id, d["event_id"], d["track_id"], d["label"], d["zone"], d["activity"], d["status"],
                 d["close_reason"], d["start_ts"], d["end_ts"], event.start_s, event.end_s, d["start_dt"],
                 d["end_dt"], d["duration_s"], d["frame_count"], d["time_of_day"], d["identity_evidence"],
                 _json(d["attributes"]), _json(d["actions"])))
            for obs in event.observations:
                self.conn.execute(
                    "INSERT OR IGNORE INTO event_frames (session_id, event_id, frame_id) VALUES (?, ?, ?)",
                    (session_id, event.event_id, obs.frame_id))
                if obs.det_index is not None:
                    self.conn.execute(
                        "UPDATE detections SET event_id = ?, track_id = ? "
                        "WHERE session_id = ? AND frame_id = ? AND det_index = ?",
                        (event.event_id, event.track_id, session_id, obs.frame_id, obs.det_index))

    def save_alert(self, session_id: str, alert: Alert) -> None:
        """Upsert; an existing alert keeps its status (an acknowledged alert stays acknowledged on re-run)."""
        d = alert.to_dict()
        with self.transaction():
            self.conn.execute(
                """INSERT INTO alerts (session_id, alert_id, ts, dt, abs_s, category, severity, severity_rank, location,
                                       event_id, track_id, frame_id, title, explanation, recommended_action, evidence)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(session_id, alert_id) DO UPDATE SET
                     ts=excluded.ts, dt=excluded.dt, abs_s=excluded.abs_s, category=excluded.category,
                     severity=excluded.severity, severity_rank=excluded.severity_rank, location=excluded.location,
                     event_id=excluded.event_id, track_id=excluded.track_id, frame_id=excluded.frame_id,
                     title=excluded.title, explanation=excluded.explanation,
                     recommended_action=excluded.recommended_action, evidence=excluded.evidence""",
                (session_id, d["alert_id"], d["ts"], d["dt"], d["evidence"].get("abs_s"), d["category"],
                 d["severity"], SEVERITY_RANK[d["severity"]], d["location"], d["event_id"], d["track_id"],
                 d["frame_id"], d["title"], d["explanation"], d["recommended_action"], _json(d["evidence"])))

    def set_alert_status(self, session_id: str, alert_id: int, status: str) -> bool:
        if status not in ("active", "acknowledged", "resolved"):
            raise ValueError(f"Unknown alert status: {status!r}")
        with self.transaction():
            cur = self.conn.execute(
                "UPDATE alerts SET status = ?, status_changed_at = ? WHERE session_id = ? AND alert_id = ?",
                (status, _now(), session_id, alert_id))
        return cur.rowcount == 1

    # --- frame queries ------------------------------------------------------------------

    def _frame_rows(self, where: str, params: list, join: str = "") -> list[dict[str, Any]]:
        sql = (f"SELECT DISTINCT f.* FROM frames f {join} WHERE {where} "
               "ORDER BY f.session_id, COALESCE(f.abs_s, 0), f.frame_id")
        return self._rows(sql, params)

    @staticmethod
    def _session_clause(session_id: str | None, alias: str = "f") -> tuple[str, list]:
        return (f"{alias}.session_id = ?", [session_id]) if session_id else ("1 = 1", [])

    def get_frame(self, frame_id: int, session_id: str) -> dict[str, Any] | None:
        """One frame with its telemetry, detections, events and alerts."""
        rows = self._rows("SELECT * FROM frames WHERE session_id = ? AND frame_id = ?", (session_id, frame_id))
        if not rows:
            return None
        frame = rows[0]
        tel = self._rows("SELECT * FROM telemetry WHERE session_id = ? AND frame_id = ?", (session_id, frame_id))
        frame["telemetry"] = tel[0] if tel else None
        frame["detections"] = self._rows(
            "SELECT * FROM detections WHERE session_id = ? AND frame_id = ? ORDER BY det_index", (session_id, frame_id))
        frame["event_ids"] = [r["event_id"] for r in self._rows(
            "SELECT event_id FROM event_frames WHERE session_id = ? AND frame_id = ? ORDER BY event_id",
            (session_id, frame_id))]
        frame["alerts"] = self._rows(
            "SELECT * FROM alerts WHERE session_id = ? AND frame_id = ? ORDER BY alert_id", (session_id, frame_id))
        return frame

    def frames_by_object(self, label: str, session_id: str | None = None, color: str | None = None) -> list[dict]:
        where, params = self._session_clause(session_id)
        where += " AND d.label = ?"
        params.append(label.lower())
        if color:
            where += " AND d.color = ?"
            params.append(color.lower())
        return self._frame_rows(where, params, "JOIN detections d ON d.session_id = f.session_id AND d.frame_id = f.frame_id")

    @staticmethod
    def _time_clause(start: str, end: str, alias: str = "f") -> tuple[str, list]:
        """Inclusive range. ISO datetimes are exact across days; clock times (HH:MM:SS) wrap past
        midnight when end < start (e.g. 23:55:00 -> 00:10:00)."""
        if CLOCK_RE.match(start) and CLOCK_RE.match(end):
            if start <= end:
                return f" AND {alias}.ts BETWEEN ? AND ?", [start, end]
            return f" AND ({alias}.ts >= ? OR {alias}.ts <= ?)", [start, end]
        try:
            datetime.fromisoformat(start), datetime.fromisoformat(end)
        except ValueError as exc:
            raise ValueError("Use HH:MM:SS or ISO datetimes (YYYY-MM-DDTHH:MM:SS)") from exc
        return f" AND {alias}.dt BETWEEN ? AND ?", [start, end]

    def frames_between(self, start: str, end: str, session_id: str | None = None) -> list[dict]:
        """Frames in a time range (see _time_clause for formats)."""
        where, params = self._session_clause(session_id)
        clause, extra = self._time_clause(start, end)
        return self._frame_rows(where + clause, params + extra)

    def frames_by_location(self, zone: str, session_id: str | None = None) -> list[dict]:
        where, params = self._session_clause(session_id)
        return self._frame_rows(where + " AND f.zone = ?", params + [zone])

    def frames_for_event(self, event_id: int, session_id: str) -> list[dict]:
        return self._frame_rows(
            "f.session_id = ? AND ef.event_id = ?", [session_id, event_id],
            "JOIN event_frames ef ON ef.session_id = f.session_id AND ef.frame_id = f.frame_id")

    def search_text(self, query: str, session_id: str | None = None, limit: int = 50) -> list[dict]:
        """Free-text search over frame descriptions. Words are quoted, so input cannot break FTS syntax."""
        words = re.findall(r"\w+", query)
        if not words:
            return []
        match = " ".join(f'"{w}"' for w in words)
        sql = ("SELECT f.* FROM frames_fts x JOIN frames f ON f.session_id = x.session_id AND f.frame_id = x.frame_id "
               "WHERE frames_fts MATCH ?" + (" AND x.session_id = ?" if session_id else "") +
               " ORDER BY rank LIMIT ?")
        params: list = [match] + ([session_id] if session_id else []) + [limit]
        return self._rows(sql, params)

    # --- event / alert queries ----------------------------------------------------------

    def event_history(self, session_id: str | None = None, track_id: int | None = None, label: str | None = None,
                      zone: str | None = None, activity: str | None = None) -> list[dict]:
        where, params = self._session_clause(session_id, "e")
        for column, value in (("track_id", track_id), ("label", label), ("zone", zone), ("activity", activity)):
            if value is not None:
                where += f" AND e.{column} = ?"  # column names come from this fixed list only
                params.append(value)
        rows = self._rows(f"SELECT e.* FROM events e WHERE {where} ORDER BY e.session_id, e.start_abs_s, e.event_id", params)
        for r in rows:
            r["attributes"], r["actions"] = json.loads(r["attributes"] or "{}"), json.loads(r["actions"] or "[]")
        return rows

    def events_for_frame(self, frame_id: int, session_id: str) -> list[dict]:
        return self._rows(
            "SELECT e.* FROM events e JOIN event_frames ef ON ef.session_id = e.session_id AND ef.event_id = e.event_id "
            "WHERE ef.session_id = ? AND ef.frame_id = ? ORDER BY e.event_id", (session_id, frame_id))

    def events_between(self, start: str, end: str, session_id: str) -> list[dict]:
        """Events with at least one frame in the time range."""
        clause, extra = self._time_clause(start, end)
        rows = self._rows(
            "SELECT DISTINCT e.* FROM events e "
            "JOIN event_frames ef ON ef.session_id = e.session_id AND ef.event_id = e.event_id "
            "JOIN frames f ON f.session_id = ef.session_id AND f.frame_id = ef.frame_id "
            f"WHERE e.session_id = ?{clause} ORDER BY e.start_abs_s, e.event_id", [session_id] + extra)
        for r in rows:
            r["attributes"], r["actions"] = json.loads(r["attributes"] or "{}"), json.loads(r["actions"] or "[]")
        return rows

    def alerts_between(self, start: str, end: str, session_id: str) -> list[dict]:
        clause, extra = self._time_clause(start, end, "a")
        return self._rows(f"SELECT a.* FROM alerts a WHERE a.session_id = ?{clause} ORDER BY a.abs_s, a.alert_id",
                          [session_id] + extra)

    def telemetry(self, session_id: str, start: str | None = None, end: str | None = None,
                  frame_id: int | None = None) -> list[dict]:
        """Drone telemetry rows in frame order, optionally for one frame or a time range."""
        sql = ("SELECT t.*, f.dt, f.abs_s FROM telemetry t JOIN frames f "
               "ON f.session_id = t.session_id AND f.frame_id = t.frame_id WHERE t.session_id = ?")
        params: list = [session_id]
        if frame_id is not None:
            sql, params = sql + " AND t.frame_id = ?", params + [frame_id]
        if bool(start) != bool(end):
            raise ValueError("Give both start and end for a time range")
        if start and end:
            clause, extra = self._time_clause(start, end)
            sql, params = sql + clause, params + extra
        return self._rows(sql + " ORDER BY f.abs_s, t.frame_id", params)

    def label_counts(self, session_id: str) -> dict[str, int]:
        """Detections per object type (raw detections, not unique objects)."""
        rows = self._rows("SELECT label, COUNT(*) AS n FROM detections WHERE session_id = ? GROUP BY label ORDER BY n DESC",
                          (session_id,))
        return {r["label"]: r["n"] for r in rows}

    def objects_by_frame(self, session_id: str) -> dict[int, str]:
        """frame_id -> 'person, truck' (for result tables)."""
        rows = self.conn.execute(
            "SELECT frame_id, group_concat(label, ', ') FROM "
            "(SELECT frame_id, label FROM detections WHERE session_id = ? ORDER BY frame_id, det_index) "
            "GROUP BY frame_id", (session_id,))
        return {fid: labels for fid, labels in rows}

    def detection_colors(self, session_id: str, label: str | None = None) -> list[str]:
        sql, params = "SELECT DISTINCT color FROM detections WHERE session_id = ? AND color IS NOT NULL", [session_id]
        if label:
            sql, params = sql + " AND label = ?", params + [label]
        return [r[0] for r in self.conn.execute(sql + " ORDER BY color", params)]

    def get_tracks(self, session_id: str, label: str | None = None) -> list[dict]:
        sql, params = "SELECT * FROM tracks WHERE session_id = ?", [session_id]
        if label:
            sql, params = sql + " AND label = ?", params + [label]
        rows = self._rows(sql + " ORDER BY track_id", params)
        for r in rows:
            r["attributes"], r["zones_visited"] = json.loads(r["attributes"] or "{}"), json.loads(r["zones_visited"] or "[]")
        return rows

    def active_alerts(self, session_id: str | None = None, min_severity: str = "LOW") -> list[dict]:
        """Unacknowledged alerts, most severe first, then newest first."""
        if min_severity not in SEVERITY_RANK:
            raise ValueError(f"Unknown severity: {min_severity!r}")
        where, params = self._session_clause(session_id, "a")
        rows = self._rows(
            f"SELECT a.* FROM alerts a WHERE {where} AND a.status = 'active' AND a.severity_rank >= ? "
            "ORDER BY a.severity_rank DESC, a.abs_s DESC, a.alert_id DESC", params + [SEVERITY_RANK[min_severity]])
        for r in rows:
            r["evidence"] = json.loads(r["evidence"] or "{}")
        return rows

    def alerts(self, session_id: str | None = None, category: str | None = None) -> list[dict]:
        where, params = self._session_clause(session_id, "a")
        if category:
            where, params = where + " AND a.category = ?", params + [category]
        return self._rows(f"SELECT a.* FROM alerts a WHERE {where} ORDER BY a.session_id, a.alert_id", params)

    def sessions(self) -> list[dict]:
        return self._rows("SELECT * FROM sessions ORDER BY created_at, session_id")

    def counts(self, session_id: str) -> dict[str, int]:
        out = {}
        for table in ["frames", "telemetry", "detections", "events", "tracks", "alerts"]:
            out[table] = self.conn.execute(f"SELECT COUNT(*) FROM {table} WHERE session_id = ?", (session_id,)).fetchone()[0]
        return out
