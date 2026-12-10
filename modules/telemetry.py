"""[2] Telemetry simulation: drone position, altitude, speed, heading, battery and zone per timestamp."""
from __future__ import annotations

import math
import random
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import config
from modules.logger import get_logger
from modules.models import Frame, Telemetry

log = get_logger(__name__)

TS_FORMAT = "%H:%M:%S"
METRES_PER_DEG_LAT = 111_320.0
DAY_S = 24 * 3600


@dataclass
class TelemetryConfig:
    """Every knob of the simulation. Defaults come from config.py."""

    base_lat: float = config.SIM_BASE_LAT
    base_lon: float = config.SIM_BASE_LON
    start_time: str = config.SIM_START_TIME
    interval_s: int = config.SIM_INTERVAL_S
    num_records: int = config.SIM_NUM_RECORDS
    cruise_alt_m: float = config.SIM_CRUISE_ALT_M
    alt_jitter_m: float = config.SIM_ALT_JITTER_M
    pos_jitter_m: float = config.SIM_POS_JITTER_M
    battery_start: float = config.SIM_BATTERY_START
    battery_drain_per_min: float = config.SIM_BATTERY_DRAIN_PER_MIN
    frames_per_zone: int = config.SIM_FRAMES_PER_ZONE
    recharge_gap_s: int = config.SIM_RECHARGE_GAP_S
    route: list[str] = field(default_factory=lambda: list(config.ZONES))
    seed: int | None = config.SIM_SEED

    def __post_init__(self) -> None:
        parse_ts(self.start_time)  # raises on bad format
        min_alt, max_alt = config.SAFE_ALTITUDE_RANGE_M
        checks = {
            "interval_s must be > 0": self.interval_s > 0,
            "num_records must be > 0": self.num_records > 0,
            "frames_per_zone must be > 0": self.frames_per_zone > 0,
            "battery_start must be within 0-100": 0 <= self.battery_start <= 100,
            "battery_drain_per_min must be >= 0": self.battery_drain_per_min >= 0,
            f"cruise_alt_m must be within {min_alt}-{max_alt}": min_alt <= self.cruise_alt_m <= max_alt,
            "route must not be empty": bool(self.route),
        }
        for message, ok in checks.items():
            if not ok:
                raise ValueError(message)
        unknown = [z for z in self.route if z not in config.ZONE_OFFSETS_M]
        if unknown:
            raise ValueError(f"Unknown zones in route: {unknown}")


def parse_ts(ts: str) -> int:
    """'HH:MM:SS' -> seconds since midnight."""
    try:
        t = datetime.strptime(ts, TS_FORMAT)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Bad timestamp {ts!r}, expected HH:MM:SS") from exc
    return t.hour * 3600 + t.minute * 60 + t.second


def format_ts(seconds: int) -> str:
    """Seconds since midnight (may exceed one day) -> 'HH:MM:SS' (wraps past midnight)."""
    return (datetime(2000, 1, 1) + timedelta(seconds=seconds % DAY_S)).strftime(TS_FORMAT)


def elapsed_seconds(timestamps: list[str]) -> list[int]:
    """Seconds since the first timestamp. A jump back of more than 12 h means midnight passed;
    a smaller step back is an ordering error and raises ValueError."""
    out: list[int] = []
    day_offset, prev = 0, None
    for ts in timestamps:
        s = parse_ts(ts)
        if prev is not None and s + day_offset < prev:
            if prev - (s + day_offset) <= DAY_S // 2:
                raise ValueError(f"Timestamp {ts} is earlier than the previous one; frames must be in time order.")
            day_offset += DAY_S
        out.append(s + day_offset)
        prev = s + day_offset
    return [s - out[0] for s in out]


class TelemetrySimulator:
    """Simulates a docked drone patrolling the property zones in a fixed loop."""

    def __init__(self, cfg: TelemetryConfig | None = None) -> None:
        self.cfg = cfg or TelemetryConfig()
        self._rng = random.Random(self.cfg.seed)
        self._by_ts: dict[str, Telemetry] = {}

    def default_timestamps(self) -> list[str]:
        start = parse_ts(self.cfg.start_time)
        return [format_ts(start + i * self.cfg.interval_s) for i in range(self.cfg.num_records)]

    def zone_for_index(self, i: int) -> str:
        """Drone watches each zone for `frames_per_zone` frames, then moves to the next."""
        return self.cfg.route[(i // self.cfg.frames_per_zone) % len(self.cfg.route)]

    def _to_latlon(self, north_m: float, east_m: float) -> tuple[float, float]:
        lat = self.cfg.base_lat + north_m / METRES_PER_DEG_LAT
        lon = self.cfg.base_lon + east_m / (METRES_PER_DEG_LAT * math.cos(math.radians(self.cfg.base_lat)))
        return round(lat, 7), round(lon, 7)

    def generate(self, timestamps: list[str] | None = None, zones: list[str] | None = None) -> list[Telemetry]:
        """One record per timestamp (pass frame timestamps to align with video); defaults to the config clock.

        `zones` (optional) says where the drone is looking at each timestamp; otherwise the patrol route is used.
        A gap longer than `recharge_gap_s` starts a new mission: the drone was docked and is fully recharged.
        """
        timestamps = timestamps or self.default_timestamps()
        if zones is not None:
            if len(zones) != len(timestamps):
                raise ValueError("zones and timestamps must have the same length")
            unknown = sorted({z for z in zones if z not in config.ZONE_OFFSETS_M})
            if unknown:
                raise ValueError(f"Unknown zones: {unknown}")
        elapsed = elapsed_seconds(timestamps)
        min_alt, max_alt = config.SAFE_ALTITUDE_RANGE_M
        jit = self.cfg.pos_jitter_m

        records: list[Telemetry] = []
        prev_pos: tuple[float, float] | None = None
        heading = 0.0
        mission_start = 0
        for i, ts in enumerate(timestamps):
            if i > 0 and elapsed[i] - elapsed[i - 1] > self.cfg.recharge_gap_s:
                mission_start, prev_pos, heading = elapsed[i], None, 0.0
            zone = zones[i] if zones is not None else self.zone_for_index(i)
            zn, ze = config.ZONE_OFFSETS_M[zone]
            pos = (zn + self._rng.uniform(-jit, jit), ze + self._rng.uniform(-jit, jit))

            speed = 0.0
            if prev_pos is not None:
                dn, de = pos[0] - prev_pos[0], pos[1] - prev_pos[1]
                dist = math.hypot(dn, de)
                dt = max(elapsed[i] - elapsed[i - 1], 1)
                speed = dist / dt
                if dist > 0.5:  # keep last heading while hovering
                    heading = math.degrees(math.atan2(de, dn)) % 360

            altitude = min(max(self.cfg.cruise_alt_m + self._rng.uniform(-1, 1) * self.cfg.alt_jitter_m, min_alt), max_alt)
            flight_s = elapsed[i] - mission_start
            battery = max(self.cfg.battery_start - self.cfg.battery_drain_per_min * flight_s / 60, 0.0)
            lat, lon = self._to_latlon(*pos)

            records.append(Telemetry(
                ts=ts, lat=lat, lon=lon, altitude=round(altitude, 1), speed=round(speed, 2),
                heading=round(heading, 1), battery=round(battery, 1), zone=zone,
            ))
            prev_pos = pos

        self._by_ts = {r.ts: r for r in records}
        log.info("Generated %d telemetry records (%s -> %s)", len(records), timestamps[0], timestamps[-1])
        return records

    def for_frames(self, frames: Iterable[Frame], zones: list[str] | None = None) -> dict[int, Telemetry]:
        """Generate telemetry at exactly the frame timestamps; returns {frame_id: Telemetry}."""
        frames = list(frames)
        if not frames:
            raise ValueError("No frames to align telemetry with.")
        records = self.generate([f.ts for f in frames], zones)
        for frame, rec in zip(frames, records):
            rec.frame_id = frame.frame_id
        return {f.frame_id: r for f, r in zip(frames, records)}

    def get(self, ts: str) -> Telemetry:
        """Look up a generated record by timestamp."""
        try:
            return self._by_ts[ts]
        except KeyError as exc:
            raise KeyError(f"No telemetry for {ts}; call generate()/for_frames() first.") from exc


def to_dataframe(records: list[Telemetry]):
    """Telemetry list -> pandas DataFrame (for the dashboard and CSV export)."""
    import pandas as pd
    from dataclasses import asdict

    return pd.DataFrame([asdict(r) for r in records])
