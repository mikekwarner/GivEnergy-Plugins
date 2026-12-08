"""Glowmarkt (Bright) Gas plugin backend — fetches 30-min smart meter gas data and feeds Total Costs."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

GLOWMARKT_API_BASE = "https://api.glowmarkt.com/api/v0-1"
GLOWMARKT_APP_ID = "b0f1b774-a586-4f72-9edd-27ead8aa7a8d"
MAX_PT30M_DAYS_PER_REQ = 10

_PLUGIN_DIR: Path = Path(__file__).resolve().parent
_SYNC_LOCK = asyncio.Lock()
_SYNC_TASK: asyncio.Task[Any] | None = None
_TOKEN_CACHE: dict[str, Any] = {"token": "", "exp": 0, "username": ""}


class GasConfigUpdate(BaseModel):
    username: str = Field(default="")
    password: str = Field(default="")
    unit_rate_p: float = Field(default=6.24, ge=0.0, le=500.0)
    standing_charge_p: float = Field(default=31.65, ge=0.0, le=500.0)
    sync_interval_min: int = Field(default=60, ge=15, le=1440)


class BackfillRequest(BaseModel):
    days: int = Field(default=90, ge=1, le=365)


class GasTariffHistoryAdd(BaseModel):
    name: str = Field(default="Gas Tariff", min_length=1, max_length=80)
    effective_from: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    unit_rate_p: float = Field(..., ge=0.0, le=500.0)
    standing_charge_p: float = Field(..., ge=0.0, le=500.0)


class GasCompareCandidate(BaseModel):
    id: str = Field(default="custom")
    name: str = Field(default="Custom Gas Quote", min_length=1, max_length=80)
    unit_rate_p: float = Field(..., ge=0.0, le=500.0)
    standing_charge_p: float = Field(..., ge=0.0, le=500.0)
    product_code: str = Field(default="")
    tariff_code: str = Field(default="")
    is_tracker: bool = Field(default=False)
    is_variable: bool = Field(default=False)


class GasCompareRequest(BaseModel):
    days: int = Field(default=30, ge=0, le=3650)
    region: str = Field(default="")
    candidates: list[GasCompareCandidate] = Field(default_factory=list)
    compare_all: bool = Field(default=False)


OCTOPUS_API_BASE = "https://api.octopus.energy/v1"
UK_GSP_REGIONS: dict[str, str] = {
    "A": "Eastern England",
    "B": "East Midlands",
    "C": "London",
    "D": "North Wales, Merseyside & Cheshire",
    "E": "West Midlands",
    "F": "North East England",
    "G": "North West England",
    "H": "Southern England",
    "J": "South East England",
    "K": "South Wales",
    "L": "South West England",
    "M": "Yorkshire",
    "N": "Southern Scotland",
    "P": "Northern Scotland",
}
_OCTOPUS_GAS_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}


def _octopus_get_json(url: str, timeout: float = 10.0) -> Any:
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _fetch_octopus_gas_products(gsp_region: str, force_refresh: bool = False) -> list[dict[str, Any]]:
    """Fetch live Octopus Energy gas products for a GSP region from the public API."""
    reg = (gsp_region or "C").strip().upper().lstrip("_")
    if reg not in UK_GSP_REGIONS:
        reg = "C"

    now = time.monotonic()
    cached = _OCTOPUS_GAS_CACHE.get(reg)
    if not force_refresh and cached is not None and (now - cached[0]) < 21600:
        return cached[1]

    listing = _octopus_get_json(f"{OCTOPUS_API_BASE}/products/?is_business=false&brand=OCTOPUS_ENERGY", timeout=10.0)
    raw_prods = listing.get("results", []) if isinstance(listing, dict) else []
    codes = [str(p["code"]) for p in raw_prods if isinstance(p, dict) and p.get("code")]

    def _fetch_detail(code: str) -> dict[str, Any] | None:
        if "PREPAY" in code.upper():
            return None
        try:
            d = _octopus_get_json(f"{OCTOPUS_API_BASE}/products/{urllib.parse.quote(code)}/", timeout=8.0)
            if not isinstance(d, dict):
                return None
            gas_map = d.get("single_register_gas_tariffs") or {}
            reg_info = gas_map.get(f"_{reg}") or {}
            dd = reg_info.get("direct_debit_monthly") or reg_info.get("varying") or {}
            if not isinstance(dd, dict):
                return None
            tcode = dd.get("code")
            rate = dd.get("standard_unit_rate_inc_vat")
            sc = dd.get("standing_charge_inc_vat")
            if not tcode or not isinstance(rate, (int, float)) or not isinstance(sc, (int, float)):
                return None
            return {
                "id": code,
                "product_code": code,
                "tariff_code": str(tcode),
                "name": str(d.get("display_name") or code),
                "supplier": "Octopus Energy",
                "unit_rate_p": round(float(rate), 4),
                "standing_charge_p": round(float(sc), 4),
                "is_tracker": bool(d.get("is_tracker")),
                "is_variable": bool(d.get("is_variable")),
                "available_from": str(d.get("available_from") or "")[:10],
            }
        except Exception:
            return None

    out: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        for item in pool.map(_fetch_detail, codes):
            if item is not None:
                out.append(item)

    out.sort(key=lambda x: (not x["is_tracker"], not x["is_variable"], x["name"]))
    _OCTOPUS_GAS_CACHE[reg] = (now, out)
    return out


def _fetch_octopus_gas_history_rates(
    product_code: str,
    tariff_code: str,
    start_date: str,
    end_date: str,
) -> tuple[dict[str, float], dict[str, float]]:
    """Fetch historical daily unit rates and standing charges (incl. VAT) from Octopus public API."""
    p_from = f"{start_date}T00:00:00Z"
    p_to = f"{end_date}T23:59:59Z"
    base = (
        f"{OCTOPUS_API_BASE}/products/{urllib.parse.quote(product_code)}"
        f"/gas-tariffs/{urllib.parse.quote(tariff_code)}"
    )
    qs = urllib.parse.urlencode({"period_from": p_from, "period_to": p_to, "page_size": 500})

    unit_slots: list[dict[str, Any]] = []
    sc_slots: list[dict[str, Any]] = []
    try:
        u_res = _octopus_get_json(f"{base}/standard-unit-rates/?{qs}", timeout=10.0)
        unit_slots = u_res.get("results", []) if isinstance(u_res, dict) else []
    except Exception:
        unit_slots = []
    try:
        s_res = _octopus_get_json(f"{base}/standing-charges/?{qs}", timeout=10.0)
        sc_slots = s_res.get("results", []) if isinstance(s_res, dict) else []
    except Exception:
        sc_slots = []

    def _parse_ts(s: str | None) -> float | None:
        if not s:
            return None
        try:
            return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
        except Exception:
            return None

    def _map_daily(slots: list[dict[str, Any]]) -> dict[str, float]:
        parsed = []
        for sl in slots:
            if not isinstance(sl, dict) or not isinstance(sl.get("value_inc_vat"), (int, float)):
                continue
            vf = _parse_ts(sl.get("valid_from")) or 0.0
            vt = _parse_ts(sl.get("valid_to")) or float("inf")
            parsed.append((vf, vt, float(sl["value_inc_vat"])))

        by_date: dict[str, float] = {}
        cur = datetime.strptime(start_date, "%Y-%m-%d")
        end_dt = datetime.strptime(end_date, "%Y-%m-%d")
        while cur <= end_dt:
            ds = cur.strftime("%Y-%m-%d")
            mid_ep = cur.replace(hour=12, tzinfo=timezone.utc).timestamp()
            for vf, vt, val in parsed:
                if vf <= mid_ep < vt:
                    by_date[ds] = val
                    break
            cur += timedelta(days=1)
        return by_date

    return _map_daily(unit_slots), _map_daily(sc_slots)


def _default_cfg() -> dict[str, Any]:
    return {
        "username": "",
        "password": "",
        "unit_rate_p": 6.24,
        "standing_charge_p": 31.65,
        "sync_interval_min": 60,
        "resource_id": "",
        "cost_resource_id": "",
        "tariff_history": [],
        "saved_gas_comparisons": [],
    }


def _load_cfg(cfg_path: Path) -> dict[str, Any]:
    cfg = _default_cfg()
    if cfg_path.is_file():
        try:
            raw = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                if isinstance(raw.get("username"), str):
                    cfg["username"] = raw["username"].strip()
                if isinstance(raw.get("password"), str):
                    cfg["password"] = raw["password"]
                if isinstance(raw.get("unit_rate_p"), (int, float)):
                    cfg["unit_rate_p"] = max(0.0, float(raw["unit_rate_p"]))
                if isinstance(raw.get("standing_charge_p"), (int, float)):
                    cfg["standing_charge_p"] = max(0.0, float(raw["standing_charge_p"]))
                if isinstance(raw.get("sync_interval_min"), int):
                    cfg["sync_interval_min"] = max(15, min(1440, raw["sync_interval_min"]))
                if isinstance(raw.get("resource_id"), str):
                    cfg["resource_id"] = raw["resource_id"].strip()
                if isinstance(raw.get("cost_resource_id"), str):
                    cfg["cost_resource_id"] = raw["cost_resource_id"].strip()
                if isinstance(raw.get("tariff_history"), list):
                    hist: list[dict[str, Any]] = []
                    for item in raw["tariff_history"]:
                        if not isinstance(item, dict) or not item.get("effective_from"):
                            continue
                        hist.append(
                            {
                                "id": str(item.get("id") or uuid.uuid4().hex[:8]),
                                "name": str(item.get("name") or "Gas Tariff").strip(),
                                "effective_from": str(item["effective_from"]).strip(),
                                "unit_rate_p": max(0.0, float(item.get("unit_rate_p") or 0.0)),
                                "standing_charge_p": max(0.0, float(item.get("standing_charge_p") or 0.0)),
                            }
                        )
                    hist.sort(key=lambda x: x["effective_from"])
                    cfg["tariff_history"] = hist
                if isinstance(raw.get("saved_gas_comparisons"), list):
                    saved_cmp: list[dict[str, Any]] = []
                    for item in raw["saved_gas_comparisons"]:
                        if not isinstance(item, dict) or not item.get("name"):
                            continue
                        saved_cmp.append(
                            {
                                "id": str(item.get("id") or f"custom_{uuid.uuid4().hex[:8]}"),
                                "name": str(item["name"]).strip(),
                                "supplier": str(item.get("supplier") or "Custom"),
                                "unit_rate_p": max(0.0, float(item.get("unit_rate_p") or 0.0)),
                                "standing_charge_p": max(0.0, float(item.get("standing_charge_p") or 0.0)),
                            }
                        )
                    cfg["saved_gas_comparisons"] = saved_cmp
        except Exception:
            pass
    return cfg


def _get_effective_gas_tariff(cfg: dict[str, Any], date_str: str) -> tuple[float, float, str]:
    """Return (unit_rate_p, standing_charge_p, tariff_name) active on date_str."""
    hist = cfg.get("tariff_history") or []
    if not hist:
        return float(cfg.get("unit_rate_p", 6.24)), float(cfg.get("standing_charge_p", 31.65)), "Current Gas Tariff"
    sorted_hist = sorted(hist, key=lambda x: str(x.get("effective_from") or ""))
    chosen = sorted_hist[0]
    for entry in sorted_hist:
        if str(entry.get("effective_from") or "") <= date_str:
            chosen = entry
        else:
            break
    return (
        float(chosen.get("unit_rate_p", cfg.get("unit_rate_p", 6.24))),
        float(chosen.get("standing_charge_p", cfg.get("standing_charge_p", 31.65))),
        str(chosen.get("name") or "Gas Tariff"),
    )


def _sync_active_tariff_from_history(cfg: dict[str, Any]) -> None:
    today_str = datetime.now().strftime("%Y-%m-%d")
    rate_p, sc_p, _ = _get_effective_gas_tariff(cfg, today_str)
    cfg["unit_rate_p"] = rate_p
    cfg["standing_charge_p"] = sc_p


def _save_cfg(cfg_path: Path, cfg: dict[str, Any]) -> None:
    cfg_path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")


@contextmanager
def _open_db(db_path: Path):
    conn = sqlite3.connect(str(db_path), timeout=15.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _init_db(db_path: Path) -> None:
    with _open_db(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS gas_readings_30m (
                epoch INTEGER PRIMARY KEY,
                date_str TEXT NOT NULL,
                kwh REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_gas_30m_date ON gas_readings_30m(date_str);

            CREATE TABLE IF NOT EXISTS gas_daily (
                date_str TEXT PRIMARY KEY,
                kwh REAL NOT NULL,
                updated_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS sync_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            """
        )


def _set_meta(db_path: Path, updates: dict[str, str]) -> None:
    with _open_db(db_path) as conn:
        for k, v in updates.items():
            conn.execute(
                "INSERT INTO sync_meta(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (k, str(v)),
            )


def _get_meta(db_path: Path) -> dict[str, str]:
    if not db_path.is_file():
        return {}
    with _open_db(db_path) as conn:
        rows = conn.execute("SELECT key, value FROM sync_meta").fetchall()
        return {str(r["key"]): str(r["value"]) for r in rows}


def _upsert_readings(db_path: Path, readings: list[tuple[int, float]]) -> int:
    """Insert or update 30-min readings and roll up affected daily totals."""
    if not readings:
        return 0
    now_ep = int(time.time())
    affected_dates: set[str] = set()
    rows: list[tuple[int, str, float]] = []
    for ep, kwh in readings:
        ds = datetime.fromtimestamp(ep).strftime("%Y-%m-%d")
        affected_dates.add(ds)
        rows.append((int(ep), ds, round(max(0.0, float(kwh)), 5)))

    with _open_db(db_path) as conn:
        conn.executemany(
            "INSERT INTO gas_readings_30m(epoch, date_str, kwh) VALUES(?, ?, ?) "
            "ON CONFLICT(epoch) DO UPDATE SET date_str=excluded.date_str, kwh=excluded.kwh",
            rows,
        )
        for ds in affected_dates:
            row = conn.execute(
                "SELECT COALESCE(SUM(kwh), 0.0) AS total_kwh FROM gas_readings_30m WHERE date_str = ?",
                (ds,),
            ).fetchone()
            tot = round(float(row["total_kwh"] if row else 0.0), 4)
            conn.execute(
                "INSERT INTO gas_daily(date_str, kwh, updated_at) VALUES(?, ?, ?) "
                "ON CONFLICT(date_str) DO UPDATE SET kwh=excluded.kwh, updated_at=excluded.updated_at",
                (ds, tot, now_ep),
            )
    return len(rows)


def _http_json(
    url: str,
    method: str = "GET",
    body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 15.0,
) -> Any:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req_headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "applicationId": GLOWMARKT_APP_ID,
    }
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _authenticate(username: str, password: str, force: bool = False) -> str:
    now = int(time.time())
    if (
        not force
        and _TOKEN_CACHE["token"]
        and _TOKEN_CACHE["username"] == username
        and int(_TOKEN_CACHE["exp"]) > now + 300
    ):
        return str(_TOKEN_CACHE["token"])

    if not username or not password:
        raise ValueError("Glowmarkt Bright username and password are required")

    res = _http_json(
        f"{GLOWMARKT_API_BASE}/auth",
        method="POST",
        body={"username": username, "password": password},
    )
    if not isinstance(res, dict) or not res.get("valid") or not res.get("token"):
        raise ValueError("Glowmarkt authentication failed (invalid credentials)")

    token = str(res["token"])
    exp = int(res.get("exp") or (now + 6 * 86400))
    _TOKEN_CACHE.update({"token": token, "exp": exp, "username": username})
    return token


def _authed_get(path: str, username: str, password: str) -> Any:
    token = _authenticate(username, password)
    url = f"{GLOWMARKT_API_BASE}{path}"
    try:
        return _http_json(url, method="GET", headers={"token": token})
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            token = _authenticate(username, password, force=True)
            return _http_json(url, method="GET", headers={"token": token})
        raise


def _discover_gas_resources(username: str, password: str) -> tuple[str, str]:
    """Return (gas_consumption_resource_id, gas_cost_resource_id)."""
    ves = _authed_get("/virtualentity", username, password)
    if not isinstance(ves, list) or not ves:
        raise ValueError("No Glowmarkt virtual entities found on this account")

    gas_id = ""
    gas_cost_id = ""
    for ve in ves:
        if not isinstance(ve, dict):
            continue
        ve_id = ve.get("veId")
        if not ve_id:
            continue
        resources = _authed_get(f"/virtualentity/{ve_id}/resources", username, password)
        if not isinstance(resources, list):
            res_list = resources.get("resources", []) if isinstance(resources, dict) else []
        else:
            res_list = resources
        for r in res_list:
            if not isinstance(r, dict):
                continue
            cls = str(r.get("classifier") or "").lower()
            rid = str(r.get("resourceId") or "")
            if cls == "gas.consumption" and rid and not gas_id:
                gas_id = rid
            elif cls in ("gas.consumption.cost", "gas.cost") and rid and not gas_cost_id:
                gas_cost_id = rid
        if gas_id:
            break

    if not gas_id:
        raise ValueError("No gas.consumption resource found on Glowmarkt account")
    return gas_id, gas_cost_id


def _fetch_readings_chunk(
    resource_id: str,
    start_dt_utc: datetime,
    end_dt_utc: datetime,
    username: str,
    password: str,
) -> list[tuple[int, float]]:
    """Fetch <= 10 days of PT30M readings from Glowmarkt."""
    params = urllib.parse.urlencode(
        {
            "from": start_dt_utc.strftime("%Y-%m-%dT%H:%M:%S"),
            "to": end_dt_utc.strftime("%Y-%m-%dT%H:%M:%S"),
            "period": "PT30M",
            "function": "sum",
            "offset": "0",
        }
    )
    res = _authed_get(f"/resource/{resource_id}/readings?{params}", username, password)
    raw_data = res.get("data", []) if isinstance(res, dict) else []
    out: list[tuple[int, float]] = []
    for item in raw_data:
        if not isinstance(item, (list, tuple)) or len(item) < 2:
            continue
        ep, val = item[0], item[1]
        if isinstance(ep, (int, float)) and isinstance(val, (int, float)):
            out.append((int(ep), float(val)))
    return out


def _sync_days_sync(cfg_path: Path, db_path: Path, days: int) -> dict[str, Any]:
    """Synchronously fetch `days` of 30-min gas data in <=10-day chunks and store in SQLite."""
    _init_db(db_path)
    cfg = _load_cfg(cfg_path)
    username = cfg["username"]
    password = cfg["password"]
    if not username or not password:
        raise ValueError("Bright credentials are not configured")

    resource_id = cfg["resource_id"]
    cost_resource_id = cfg["cost_resource_id"]
    if not resource_id:
        resource_id, cost_resource_id = _discover_gas_resources(username, password)
        cfg["resource_id"] = resource_id
        cfg["cost_resource_id"] = cost_resource_id
        _save_cfg(cfg_path, cfg)

    end_utc = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    start_utc = (end_utc - timedelta(days=days)).replace(hour=0, minute=0, second=0, microsecond=0)

    total_points = 0
    chunks = 0
    cursor = start_utc
    while cursor < end_utc:
        chunk_end = min(end_utc, cursor + timedelta(days=MAX_PT30M_DAYS_PER_REQ))
        pts = _fetch_readings_chunk(resource_id, cursor, chunk_end, username, password)
        total_points += _upsert_readings(db_path, pts)
        chunks += 1
        cursor = chunk_end

    with _open_db(db_path) as conn:
        row = conn.execute("SELECT MAX(date_str) AS max_d FROM gas_daily WHERE kwh > 0").fetchone()
        latest_date = str(row["max_d"]) if row and row["max_d"] else ""

    now_ep = str(int(time.time()))
    _set_meta(
        db_path,
        {
            "last_sync_epoch": now_ep,
            "last_sync_ok": "1",
            "last_error": "",
            "latest_date_str": latest_date,
        },
    )
    return {"ok": True, "points": total_points, "chunks": chunks, "latest_date_str": latest_date}


def _fetch_glowmarkt_tariff_sync(cfg_path: Path) -> dict[str, Any]:
    cfg = _load_cfg(cfg_path)
    username = cfg["username"]
    password = cfg["password"]
    if not username or not password:
        raise ValueError("Bright credentials are not configured")

    resource_id = cfg["resource_id"]
    cost_id = cfg["cost_resource_id"]
    if not resource_id or not cost_id:
        resource_id, cost_id = _discover_gas_resources(username, password)
        cfg["resource_id"] = resource_id
        cfg["cost_resource_id"] = cost_id
        _save_cfg(cfg_path, cfg)

    target_id = cost_id or resource_id
    res = _authed_get(f"/resource/{target_id}/tariff", username, password)
    data = res.get("data", []) if isinstance(res, dict) else []
    unit_rate_p = None
    standing_p = None
    for entry in data if isinstance(data, list) else [res]:
        if not isinstance(entry, dict):
            continue
        cur = entry.get("currentRates") or entry
        if isinstance(cur, dict):
            if isinstance(cur.get("rate"), (int, float)):
                unit_rate_p = float(cur["rate"])
            if isinstance(cur.get("standingCharge"), (int, float)):
                standing_p = float(cur["standingCharge"])
    return {"unit_rate_p": unit_rate_p, "standing_charge_p": standing_p}


async def _run_sync(days: int) -> dict[str, Any]:
    cfg_path = _PLUGIN_DIR / "config.json"
    db_path = _PLUGIN_DIR / "gas_data.db"
    async with _SYNC_LOCK:
        try:
            return await asyncio.to_thread(_sync_days_sync, cfg_path, db_path, days)
        except Exception as exc:
            _init_db(db_path)
            _set_meta(
                db_path,
                {
                    "last_sync_epoch": str(int(time.time())),
                    "last_sync_ok": "0",
                    "last_error": str(exc),
                },
            )
            raise


async def _sync_loop() -> None:
    cfg_path = _PLUGIN_DIR / "config.json"
    db_path = _PLUGIN_DIR / "gas_data.db"
    _init_db(db_path)

    # Short delay so FastAPI startup finishes immediately
    await asyncio.sleep(2.0)

    while True:
        cfg = _load_cfg(cfg_path)
        interval_s = max(15, int(cfg.get("sync_interval_min", 60))) * 60
        if cfg["username"] and cfg["password"]:
            try:
                with _open_db(db_path) as conn:
                    cnt_row = conn.execute("SELECT COUNT(*) AS c FROM gas_readings_30m").fetchone()
                    is_empty = int(cnt_row["c"] if cnt_row else 0) == 0
                days_to_fetch = 30 if is_empty else 5
                await _run_sync(days_to_fetch)
            except Exception:
                pass
        await asyncio.sleep(interval_s)


async def start(_ctx: Any = None) -> None:
    global _SYNC_TASK
    _init_db(_PLUGIN_DIR / "gas_data.db")
    if _SYNC_TASK is None or _SYNC_TASK.done():
        _SYNC_TASK = asyncio.create_task(_sync_loop())


async def stop(_ctx: Any = None) -> None:
    global _SYNC_TASK
    if _SYNC_TASK is not None and not _SYNC_TASK.done():
        _SYNC_TASK.cancel()
        try:
            await _SYNC_TASK
        except asyncio.CancelledError:
            pass
    _SYNC_TASK = None


async def health(_ctx: Any = None) -> dict[str, Any]:
    cfg = _load_cfg(_PLUGIN_DIR / "config.json")
    if not cfg["username"] or not cfg["password"]:
        return {"ok": False, "detail": "Bright credentials not configured"}
    meta = _get_meta(_PLUGIN_DIR / "gas_data.db")
    if meta.get("last_sync_ok") == "0" and meta.get("last_error"):
        return {"ok": False, "detail": f"Sync error: {meta['last_error']}"}
    latest = meta.get("latest_date_str") or "none yet"
    return {"ok": True, "detail": f"Connected (latest reading: {latest})"}


def _get_daily_costs_sync(
    cfg_path: Path,
    db_path: Path,
    start_date: str | None = None,
    end_date: str | None = None,
    limit: int = 90,
) -> dict[str, Any]:
    _init_db(db_path)
    cfg = _load_cfg(cfg_path)
    unit_rate_p = float(cfg["unit_rate_p"])
    standing_p = float(cfg["standing_charge_p"])

    clauses: list[str] = []
    params: list[Any] = []
    if start_date:
        clauses.append("date_str >= ?")
        params.append(start_date)
    if end_date:
        clauses.append("date_str <= ?")
        params.append(end_date)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with _open_db(db_path) as conn:
        rows = conn.execute(
            f"SELECT date_str, kwh FROM gas_daily {where_sql} ORDER BY date_str DESC LIMIT ?",
            (*params, limit),
        ).fetchall()

    days_out: list[dict[str, Any]] = []
    for r in rows:
        ds = str(r["date_str"])
        kwh = round(float(r["kwh"] or 0.0), 3)
        r_rate_p, r_sc_p, _ = _get_effective_gas_tariff(cfg, ds)
        unit_cost_gbp = (kwh * r_rate_p) / 100.0
        sc_gbp = r_sc_p / 100.0
        total_gbp = round(unit_cost_gbp + sc_gbp, 4)
        days_out.append(
            {
                "date_str": ds,
                "cost_gbp": total_gbp,
                "kwh": kwh,
            }
        )

    return {
        "label": "Gas",
        "additive_to_total": True,
        "days": days_out,
    }


async def get_daily_costs(
    _ctx: Any = None,
    start_date: str | None = None,
    end_date: str | None = None,
) -> dict[str, Any]:
    """Expose daily Gas costs to GivEnergy's Total Costs tab (additive_to_total=True)."""
    return await asyncio.to_thread(
        _get_daily_costs_sync,
        _PLUGIN_DIR / "config.json",
        _PLUGIN_DIR / "gas_data.db",
        start_date,
        end_date,
        90,
    )


def register(router: APIRouter, plugin_dir: Path) -> None:
    global _PLUGIN_DIR
    _PLUGIN_DIR = plugin_dir
    cfg_path = plugin_dir / "config.json"
    db_path = plugin_dir / "gas_data.db"
    _init_db(db_path)

    @router.get("/config")
    async def get_config() -> dict[str, Any]:
        cfg = _load_cfg(cfg_path)
        return {
            "ok": True,
            "username": cfg["username"],
            "has_password": bool(cfg["password"]),
            "unit_rate_p": cfg["unit_rate_p"],
            "standing_charge_p": cfg["standing_charge_p"],
            "sync_interval_min": cfg["sync_interval_min"],
            "resource_id": cfg["resource_id"],
            "tariff_history": cfg["tariff_history"],
        }

    @router.post("/config")
    async def update_config(payload: GasConfigUpdate) -> dict[str, Any]:
        cfg = _load_cfg(cfg_path)
        new_user = payload.username.strip()
        if new_user != cfg["username"]:
            cfg["resource_id"] = ""
            cfg["cost_resource_id"] = ""
            _TOKEN_CACHE.update({"token": "", "exp": 0, "username": ""})
        cfg["username"] = new_user
        if payload.password:
            cfg["password"] = payload.password
            _TOKEN_CACHE.update({"token": "", "exp": 0, "username": ""})
        cfg["unit_rate_p"] = float(payload.unit_rate_p)
        cfg["standing_charge_p"] = float(payload.standing_charge_p)
        cfg["sync_interval_min"] = int(payload.sync_interval_min)
        if not cfg["tariff_history"]:
            cfg["tariff_history"] = [
                {
                    "id": uuid.uuid4().hex[:8],
                    "name": "Initial Gas Tariff",
                    "effective_from": "2025-01-01",
                    "unit_rate_p": cfg["unit_rate_p"],
                    "standing_charge_p": cfg["standing_charge_p"],
                }
            ]
        _save_cfg(cfg_path, cfg)
        return {
            "ok": True,
            "username": cfg["username"],
            "has_password": bool(cfg["password"]),
            "unit_rate_p": cfg["unit_rate_p"],
            "standing_charge_p": cfg["standing_charge_p"],
            "sync_interval_min": cfg["sync_interval_min"],
            "resource_id": cfg["resource_id"],
            "tariff_history": cfg["tariff_history"],
        }

    @router.post("/test-connection")
    async def test_connection() -> dict[str, Any]:
        cfg = _load_cfg(cfg_path)
        try:
            gas_id, cost_id = await asyncio.to_thread(_discover_gas_resources, cfg["username"], cfg["password"])
            cfg["resource_id"] = gas_id
            cfg["cost_resource_id"] = cost_id
            _save_cfg(cfg_path, cfg)
            return {"ok": True, "resource_id": gas_id, "cost_resource_id": cost_id}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/fetch-tariff")
    async def fetch_tariff() -> dict[str, Any]:
        try:
            res = await asyncio.to_thread(_fetch_glowmarkt_tariff_sync, cfg_path)
            return {"ok": True, **res}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/backfill")
    async def backfill(payload: BackfillRequest) -> dict[str, Any]:
        try:
            return await _run_sync(payload.days)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/summary")
    async def get_summary(request: Request) -> dict[str, Any]:
        cfg = _load_cfg(cfg_path)
        meta = _get_meta(db_path)
        ctx = getattr(request.app.state, "ctx", None)
        currency_symbol = "£"
        if ctx is not None and getattr(ctx, "tariff_config", None) is not None:
            currency_symbol = str(getattr(ctx.tariff_config, "currency_symbol", "£") or "£")

        unit_rate_p = float(cfg["unit_rate_p"])
        standing_p = float(cfg["standing_charge_p"])

        with _open_db(db_path) as conn:
            latest_row = conn.execute(
                "SELECT date_str, kwh FROM gas_daily ORDER BY date_str DESC LIMIT 1"
            ).fetchone()
            rows_30 = conn.execute(
                "SELECT date_str, kwh FROM gas_daily ORDER BY date_str DESC LIMIT 30"
            ).fetchall()

        latest_date = str(latest_row["date_str"]) if latest_row else ""
        latest_kwh = round(float(latest_row["kwh"]), 3) if latest_row else 0.0
        if latest_row:
            l_rate, l_sc, _ = _get_effective_gas_tariff(cfg, latest_date)
            latest_cost = round((latest_kwh * l_rate + l_sc) / 100.0, 2)
        else:
            latest_cost = 0.0

        def _row_cost(r: Any) -> float:
            r_rate, r_sc, _ = _get_effective_gas_tariff(cfg, str(r["date_str"]))
            return (float(r["kwh"]) * r_rate + r_sc) / 100.0

        kwh_7d = round(sum(float(r["kwh"]) for r in rows_30[:7]), 2)
        cost_7d = round(sum(_row_cost(r) for r in rows_30[:7]), 2)
        kwh_30d = round(sum(float(r["kwh"]) for r in rows_30), 2)
        cost_30d = round(sum(_row_cost(r) for r in rows_30), 2)

        return {
            "ok": True,
            "configured": bool(cfg["username"] and cfg["password"]),
            "currency_symbol": currency_symbol,
            "unit_rate_p": unit_rate_p,
            "standing_charge_p": standing_p,
            "latest_date_str": latest_date,
            "latest_kwh": latest_kwh,
            "latest_cost_gbp": latest_cost,
            "kwh_7d": kwh_7d,
            "cost_7d_gbp": cost_7d,
            "kwh_30d": kwh_30d,
            "cost_30d_gbp": cost_30d,
            "days_stored": len(rows_30),
            "last_sync_epoch": int(meta["last_sync_epoch"]) if meta.get("last_sync_epoch") else None,
            "last_sync_ok": meta.get("last_sync_ok") != "0",
            "last_error": meta.get("last_error") or None,
        }

    @router.get("/history")
    async def get_history(
        request: Request,
        mode: str = Query(default="intraday"),
        date: str | None = Query(default=None),
        days: int = Query(default=7, ge=1, le=90),
        limit: int = Query(default=30, ge=1, le=365),
    ) -> dict[str, Any]:
        cfg = _load_cfg(cfg_path)
        ctx = getattr(request.app.state, "ctx", None)
        currency_symbol = "£"
        if ctx is not None and getattr(ctx, "tariff_config", None) is not None:
            currency_symbol = str(getattr(ctx.tariff_config, "currency_symbol", "£") or "£")

        unit_rate_p = float(cfg["unit_rate_p"])
        standing_p = float(cfg["standing_charge_p"])

        series: list[dict[str, Any]] = []
        active_date = (date or "").strip() or None
        start_date_out: str | None = None
        end_date_out: str | None = None

        with _open_db(db_path) as conn:
            if not active_date:
                max_row = conn.execute("SELECT MAX(date_str) AS d FROM gas_daily").fetchone()
                active_date = str(max_row["d"]) if max_row and max_row["d"] else datetime.now().strftime("%Y-%m-%d")
            try:
                anchor_dt = datetime.strptime(active_date, "%Y-%m-%d")
            except ValueError:
                active_date = datetime.now().strftime("%Y-%m-%d")
                anchor_dt = datetime.strptime(active_date, "%Y-%m-%d")

            if mode == "daily":
                start_d = (anchor_dt - timedelta(days=limit - 1)).strftime("%Y-%m-%d")
                start_date_out, end_date_out = start_d, active_date
                rows = conn.execute(
                    "SELECT date_str, kwh FROM gas_daily WHERE date_str >= ? AND date_str <= ? ORDER BY date_str ASC",
                    (start_d, active_date),
                ).fetchall()
                series = [
                    {"date_str": str(r["date_str"]), "kwh": round(float(r["kwh"]), 3)}
                    for r in rows
                ]
                ledger_rows = list(reversed(rows))
            elif mode == "range":
                start_d = (anchor_dt - timedelta(days=days - 1)).strftime("%Y-%m-%d")
                start_date_out, end_date_out = start_d, active_date
                rows = conn.execute(
                    "SELECT epoch, date_str, kwh FROM gas_readings_30m "
                    "WHERE date_str >= ? AND date_str <= ? ORDER BY epoch ASC",
                    (start_d, active_date),
                ).fetchall()
                series = [
                    {"epoch": int(r["epoch"]), "date_str": str(r["date_str"]), "kwh": round(float(r["kwh"]), 4)}
                    for r in rows
                ]
                ledger_rows = conn.execute(
                    "SELECT date_str, kwh FROM gas_daily "
                    "WHERE date_str >= ? AND date_str <= ? ORDER BY date_str DESC",
                    (start_d, active_date),
                ).fetchall()
            else:
                start_date_out, end_date_out = active_date, active_date
                rows = conn.execute(
                    "SELECT epoch, date_str, kwh FROM gas_readings_30m WHERE date_str = ? ORDER BY epoch ASC",
                    (active_date,),
                ).fetchall()
                series = [
                    {"epoch": int(r["epoch"]), "date_str": str(r["date_str"]), "kwh": round(float(r["kwh"]), 4)}
                    for r in rows
                ]
                ledger_start = (anchor_dt - timedelta(days=29)).strftime("%Y-%m-%d")
                ledger_rows = conn.execute(
                    "SELECT date_str, kwh FROM gas_daily "
                    "WHERE date_str >= ? AND date_str <= ? ORDER BY date_str DESC",
                    (ledger_start, active_date),
                ).fetchall()

        ledger_days: list[dict[str, Any]] = []
        for r in ledger_rows:
            ds = str(r["date_str"])
            kwh = round(float(r["kwh"] or 0.0), 3)
            r_rate_p, r_sc_p, r_name = _get_effective_gas_tariff(cfg, ds)
            unit_cost = round((kwh * r_rate_p) / 100.0, 4)
            sc_cost = round(r_sc_p / 100.0, 4)
            ledger_days.append(
                {
                    "date_str": ds,
                    "kwh": kwh,
                    "unit_rate_p": r_rate_p,
                    "standing_charge_p": r_sc_p,
                    "tariff_name": r_name,
                    "unit_cost_gbp": unit_cost,
                    "standing_charge_gbp": sc_cost,
                    "total_cost_gbp": round(unit_cost + sc_cost, 4),
                }
            )

        return {
            "ok": True,
            "mode": mode,
            "date": active_date,
            "start_date": start_date_out,
            "end_date": end_date_out,
            "series": series,
            "cost_ledger": {
                "currency_symbol": currency_symbol,
                "unit_rate_p": unit_rate_p,
                "standing_charge_p": standing_p,
                "days": ledger_days,
            },
        }

    @router.get("/tariff-history")
    async def list_tariff_history() -> dict[str, Any]:
        cfg = _load_cfg(cfg_path)
        return {"ok": True, "tariff_history": cfg["tariff_history"]}

    @router.post("/tariff-history")
    async def add_tariff_history(payload: GasTariffHistoryAdd) -> dict[str, Any]:
        cfg = _load_cfg(cfg_path)
        hist = list(cfg.get("tariff_history") or [])
        if not hist:
            hist.append(
                {
                    "id": uuid.uuid4().hex[:8],
                    "name": "Initial Gas Tariff",
                    "effective_from": "2025-01-01",
                    "unit_rate_p": float(cfg["unit_rate_p"]),
                    "standing_charge_p": float(cfg["standing_charge_p"]),
                }
            )
        hist = [h for h in hist if h.get("effective_from") != payload.effective_from]
        hist.append(
            {
                "id": uuid.uuid4().hex[:8],
                "name": payload.name.strip(),
                "effective_from": payload.effective_from,
                "unit_rate_p": round(float(payload.unit_rate_p), 4),
                "standing_charge_p": round(float(payload.standing_charge_p), 4),
            }
        )
        hist.sort(key=lambda x: str(x["effective_from"]))
        cfg["tariff_history"] = hist
        _sync_active_tariff_from_history(cfg)
        _save_cfg(cfg_path, cfg)
        return {
            "ok": True,
            "tariff_history": cfg["tariff_history"],
            "unit_rate_p": cfg["unit_rate_p"],
            "standing_charge_p": cfg["standing_charge_p"],
        }

    @router.delete("/tariff-history/{entry_id}")
    async def delete_tariff_history(entry_id: str) -> dict[str, Any]:
        cfg = _load_cfg(cfg_path)
        hist = list(cfg.get("tariff_history") or [])
        if len(hist) <= 1:
            raise HTTPException(status_code=400, detail="Cannot remove the only tariff history entry")
        new_hist = [h for h in hist if h.get("id") != entry_id]
        if len(new_hist) == len(hist):
            raise HTTPException(status_code=404, detail="Tariff history entry not found")
        cfg["tariff_history"] = new_hist
        _sync_active_tariff_from_history(cfg)
        _save_cfg(cfg_path, cfg)
        return {
            "ok": True,
            "tariff_history": cfg["tariff_history"],
            "unit_rate_p": cfg["unit_rate_p"],
            "standing_charge_p": cfg["standing_charge_p"],
        }

    @router.get("/tariff-compare/presets")
    async def get_compare_presets(
        request: Request,
        region: str = Query(default=""),
        refresh: bool = Query(default=False),
    ) -> dict[str, Any]:
        cfg = _load_cfg(cfg_path)
        ctx = getattr(request.app.state, "ctx", None)
        default_reg = "C"
        if ctx is not None and getattr(ctx, "tariff_config", None) is not None:
            default_reg = str(getattr(ctx.tariff_config, "gsp_region", "C") or "C")
        reg = (region or default_reg).strip().upper().lstrip("_")
        if reg not in UK_GSP_REGIONS:
            reg = "C"

        api_error = None
        try:
            presets = await asyncio.to_thread(_fetch_octopus_gas_products, reg, refresh)
        except Exception as exc:
            presets = []
            api_error = f"Could not fetch live Octopus Gas tariffs: {exc}"

        return {
            "ok": True,
            "gsp_region": reg,
            "regions": UK_GSP_REGIONS,
            "presets": presets,
            "saved": cfg["saved_gas_comparisons"],
            "api_error": api_error,
        }

    @router.post("/tariff-compare/saved")
    async def save_compare_preset(payload: GasCompareCandidate) -> dict[str, Any]:
        cfg = _load_cfg(cfg_path)
        saved = list(cfg.get("saved_gas_comparisons") or [])
        saved.append(
            {
                "id": f"custom_{uuid.uuid4().hex[:8]}",
                "name": payload.name.strip(),
                "supplier": "Custom",
                "unit_rate_p": round(float(payload.unit_rate_p), 4),
                "standing_charge_p": round(float(payload.standing_charge_p), 4),
            }
        )
        cfg["saved_gas_comparisons"] = saved
        _save_cfg(cfg_path, cfg)
        return {"ok": True, "saved": saved}

    @router.delete("/tariff-compare/saved/{item_id}")
    async def delete_compare_preset(item_id: str) -> dict[str, Any]:
        cfg = _load_cfg(cfg_path)
        saved = [s for s in (cfg.get("saved_gas_comparisons") or []) if s.get("id") != item_id]
        cfg["saved_gas_comparisons"] = saved
        _save_cfg(cfg_path, cfg)
        return {"ok": True, "saved": saved}

    @router.post("/tariff-compare")
    async def compare_tariffs(payload: GasCompareRequest, request: Request) -> dict[str, Any]:
        cfg = _load_cfg(cfg_path)
        ctx = getattr(request.app.state, "ctx", None)
        default_reg = "C"
        if ctx is not None and getattr(ctx, "tariff_config", None) is not None:
            default_reg = str(getattr(ctx.tariff_config, "gsp_region", "C") or "C")
        reg = (payload.region or default_reg).strip().upper().lstrip("_")
        if reg not in UK_GSP_REGIONS:
            reg = "C"

        with _open_db(db_path) as conn:
            if payload.days and payload.days > 0:
                max_row = conn.execute("SELECT MAX(date_str) AS d FROM gas_daily").fetchone()
                end_d = str(max_row["d"]) if max_row and max_row["d"] else datetime.now().strftime("%Y-%m-%d")
                end_dt = datetime.strptime(end_d, "%Y-%m-%d")
                start_d = (end_dt - timedelta(days=payload.days - 1)).strftime("%Y-%m-%d")
                rows = conn.execute(
                    "SELECT date_str, kwh FROM gas_daily WHERE date_str >= ? AND date_str <= ? ORDER BY date_str ASC",
                    (start_d, end_d),
                ).fetchall()
            else:
                rows = conn.execute("SELECT date_str, kwh FROM gas_daily ORDER BY date_str ASC").fetchall()

        if not rows:
            return {"ok": False, "error": "No historic gas data cached yet. Run Backfill History first."}

        num_days = len(rows)
        total_kwh = sum(float(r["kwh"] or 0.0) for r in rows)
        actual_start = str(rows[0]["date_str"])
        actual_end = str(rows[-1]["date_str"])

        base_unit_gbp = 0.0
        base_sc_gbp = 0.0
        for r in rows:
            ds = str(r["date_str"])
            kwh = float(r["kwh"] or 0.0)
            r_rate, r_sc, _ = _get_effective_gas_tariff(cfg, ds)
            base_unit_gbp += (kwh * r_rate) / 100.0
            base_sc_gbp += r_sc / 100.0
        base_total_gbp = base_unit_gbp + base_sc_gbp

        candidates: list[dict[str, Any]] = []
        if payload.compare_all:
            try:
                live_prods = await asyncio.to_thread(_fetch_octopus_gas_products, reg, False)
                candidates.extend(live_prods)
            except Exception:
                pass
            candidates.extend(cfg.get("saved_gas_comparisons") or [])
        else:
            for c in payload.candidates:
                candidates.append(c.model_dump())

        results: list[dict[str, Any]] = [
            {
                "id": "current",
                "name": "Current / Applied Tariffs",
                "unit_rate_p": cfg["unit_rate_p"],
                "standing_charge_p": cfg["standing_charge_p"],
                "unit_cost_gbp": round(base_unit_gbp, 2),
                "standing_gbp": round(base_sc_gbp, 2),
                "total_cost_gbp": round(base_total_gbp, 2),
                "avg_per_day_gbp": round(base_total_gbp / num_days, 2),
                "diff_gbp": 0.0,
                "est_annual_diff_gbp": 0.0,
                "is_baseline": True,
            }
        ]

        skipped: list[str] = []
        for c in candidates:
            pcode = str(c.get("product_code") or "").strip()
            tcode = str(c.get("tariff_code") or "").strip()
            needs_historic = bool(c.get("is_tracker") or c.get("is_variable"))
            if pcode and tcode and needs_historic:
                u_map, sc_map = await asyncio.to_thread(
                    _fetch_octopus_gas_history_rates, pcode, tcode, actual_start, actual_end
                )
                if not all(str(r["date_str"]) in u_map and str(r["date_str"]) in sc_map for r in rows):
                    skipped.append(str(c.get("name") or pcode))
                    continue
                u_gbp = sum((float(r["kwh"] or 0.0) * u_map[str(r["date_str"])]) / 100.0 for r in rows)
                sc_gbp = sum(sc_map[str(r["date_str"])] / 100.0 for r in rows)
                u_p = sum(u_map[str(r["date_str"])] for r in rows) / num_days
                sc_p = sum(sc_map[str(r["date_str"])] for r in rows) / num_days
            else:
                u_p = float(c["unit_rate_p"])
                sc_p = float(c["standing_charge_p"])
                u_gbp = (total_kwh * u_p) / 100.0
                sc_gbp = (num_days * sc_p) / 100.0

            tot_gbp = u_gbp + sc_gbp
            diff = tot_gbp - base_total_gbp
            ann_diff = (diff / num_days) * 365.0
            results.append(
                {
                    "id": str(c.get("id") or "custom"),
                    "name": str(c.get("name") or "Gas Tariff"),
                    "unit_rate_p": round(u_p, 4),
                    "standing_charge_p": round(sc_p, 4),
                    "unit_cost_gbp": round(u_gbp, 2),
                    "standing_gbp": round(sc_gbp, 2),
                    "total_cost_gbp": round(tot_gbp, 2),
                    "avg_per_day_gbp": round(tot_gbp / num_days, 2),
                    "diff_gbp": round(diff, 2),
                    "est_annual_diff_gbp": round(ann_diff, 2),
                    "is_baseline": False,
                }
            )

        return {
            "ok": True,
            "days": num_days,
            "total_kwh": round(total_kwh, 2),
            "start_date": actual_start,
            "end_date": actual_end,
            "results": results,
            "skipped": skipped,
        }
