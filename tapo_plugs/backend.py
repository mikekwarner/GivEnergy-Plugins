"""Tapo Plugs plugin backend — bridges Tapo Plug Monitoring into GivEnergy Local Control."""

from __future__ import annotations

import asyncio
import json
import os
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field


class TapoPluginConfigUpdate(BaseModel):
    tapo_url: str = Field(..., min_length=1)
    poll_interval_s: int = Field(default=5, ge=2, le=120)


class PowerToggleRequest(BaseModel):
    on: bool


def _load_cfg(cfg_path: Path) -> dict[str, Any]:
    default_url = os.environ.get("TAPO_MONITOR_URL", "http://127.0.0.1:8000").strip()
    cfg: dict[str, Any] = {"tapo_url": default_url, "poll_interval_s": 5}
    if cfg_path.is_file():
        try:
            raw = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                if isinstance(raw.get("tapo_url"), str) and raw["tapo_url"].strip():
                    cfg["tapo_url"] = raw["tapo_url"].strip().rstrip("/")
                if isinstance(raw.get("poll_interval_s"), int):
                    cfg["poll_interval_s"] = max(2, min(120, raw["poll_interval_s"]))
        except Exception:
            pass
    return cfg


def _save_cfg(cfg_path: Path, cfg: dict[str, Any]) -> None:
    cfg_path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")


def _http_json(url: str, method: str = "GET", body: dict[str, Any] | None = None, timeout: float = 4.0) -> Any:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


_HTTP_CACHE: dict[str, tuple[float, Any]] = {}


def _cached_http_json(url: str, ttl_s: float = 30.0, timeout: float = 4.0) -> Any:
    now = time.monotonic()
    hit = _HTTP_CACHE.get(url)
    if hit is not None and (now - hit[0]) < ttl_s:
        return hit[1]
    data = _http_json(url, "GET", None, timeout)
    _HTTP_CACHE[url] = (now, data)
    return data


def _enrich_cost_ledger_days(
    days_list: list[dict[str, Any]],
    range_series: list[dict[str, Any]],
    ctx: Any,
    fallback_rate_p: float,
) -> list[dict[str, Any]]:
    """Compute slot-weighted electricity cost per plug per day when a TOU tariff is active."""
    if not days_list:
        return []

    tc = getattr(ctx, "tariff_config", None) if ctx is not None else None
    tcache = getattr(ctx, "tariff_cache", None) if ctx is not None else None
    get_eff = None
    slot_rate_fn = None
    if tc is not None and tcache is not None:
        try:
            from givenergy_web.tariffs import _slot_rate_for_epoch, get_effective_tariff_for_date

            get_eff = get_effective_tariff_for_date
            slot_rate_fn = _slot_rate_for_epoch
        except Exception:
            pass

    by_date_pts: dict[str, list[dict[str, Any]]] = {}
    for pt in range_series:
        if isinstance(pt, dict) and pt.get("date_str"):
            by_date_pts.setdefault(str(pt["date_str"]), []).append(pt)

    slots_cache: dict[str, list[Any]] = {}
    enriched: list[dict[str, Any]] = []
    for d in days_list:
        if not isinstance(d, dict) or not d.get("date_str"):
            continue
        date_str = str(d["date_str"])
        per_dev = d.get("per_device") or {}
        imp_tariff = None
        imp_slots: list[Any] = []

        if get_eff is not None and tc is not None:
            try:
                imp_tariff, _, _ = get_eff(tc, date_str)
                if imp_tariff.mode == "octopus_api" and imp_tariff.octopus_tariff_code:
                    code = imp_tariff.octopus_tariff_code
                    if code not in slots_cache:
                        s_ep = int(datetime.strptime(date_str, "%Y-%m-%d").timestamp())
                        e_ep = int((datetime.strptime(date_str, "%Y-%m-%d") + timedelta(days=1)).timestamp())
                        slots_cache[code] = tcache.get_slots(code, s_ep, e_ep)
                    imp_slots = slots_cache[code]
            except Exception:
                imp_tariff = None

        plug_weighted_rate: dict[str, float] = {}
        if imp_tariff is not None and imp_tariff.mode != "flat" and slot_rate_fn is not None:
            pts = sorted(by_date_pts.get(date_str, []), key=lambda x: int(x.get("epoch") or 0))
            if pts:
                plug_wh_sum: dict[str, float] = {}
                plug_cost_sum: dict[str, float] = {}
                for idx, pt in enumerate(pts):
                    ep = int(pt.get("epoch") or 0)
                    dt_h = (int(pts[idx + 1]["epoch"]) - ep) / 3600.0 if idx + 1 < len(pts) else (1.0 / 60.0)
                    dt_h = max(1.0 / 120.0, min(0.25, dt_h))
                    rate_p, _ = slot_rate_fn(imp_tariff, ep, imp_slots)
                    for dev_id, info in (pt.get("per_device") or {}).items():
                        pw = float(info.get("power_w") or 0.0) if isinstance(info, dict) else 0.0
                        if pw > 0:
                            kwh_step = (pw * dt_h) / 1000.0
                            plug_wh_sum[dev_id] = plug_wh_sum.get(dev_id, 0.0) + kwh_step
                            plug_cost_sum[dev_id] = plug_cost_sum.get(dev_id, 0.0) + (kwh_step * rate_p)
                for dev_id, kwh_s in plug_wh_sum.items():
                    if kwh_s > 0:
                        plug_weighted_rate[dev_id] = plug_cost_sum[dev_id] / kwh_s

        out_devs: dict[str, dict[str, Any]] = {}
        for dev_id, info in per_dev.items():
            if not isinstance(info, dict):
                continue
            ewh = float(info.get("energy_wh") or 0.0)
            kwh = ewh / 1000.0
            if imp_tariff is not None and imp_tariff.mode == "flat":
                eff_rate = float(getattr(imp_tariff, "flat_rate_p", fallback_rate_p) or fallback_rate_p)
            else:
                eff_rate = plug_weighted_rate.get(dev_id, fallback_rate_p)
            out_devs[dev_id] = {
                "name": str(info.get("name") or dev_id),
                "energy_wh": ewh,
                "cost_gbp": round((kwh * eff_rate) / 100.0, 4),
            }

        enriched.append(
            {
                "date_str": date_str,
                "total_energy_wh": float(d.get("total_energy_wh") or 0.0),
                "peak_power_w": float(d.get("peak_power_w") or 0.0),
                "per_device": out_devs,
            }
        )
    return enriched


_PLUGIN_DIR: Path = Path(__file__).resolve().parent


async def health(_ctx: Any = None) -> dict[str, Any]:
    """Report Tapo Plug Monitoring sidecar reachability for Settings -> External Plugins."""
    cfg = _load_cfg(_PLUGIN_DIR / "config.json")
    base_url = cfg["tapo_url"].rstrip("/")
    try:
        data = await asyncio.to_thread(_http_json, f"{base_url}/api/devices", "GET", None, 2.5)
        devs = data.get("devices", []) if isinstance(data, dict) else []
        online = sum(1 for d in devs if isinstance(d, dict) and d.get("online"))
        return {"ok": True, "detail": f"{online}/{len(devs)} plugs online ({base_url})"}
    except Exception as exc:
        return {"ok": False, "detail": f"Sidecar unreachable at {base_url}: {exc}"}


async def get_historic_series(start_epoch: int, end_epoch: int) -> list[dict[str, Any]]:
    """Provide Tapo plug Watt series to GivEnergy Historic Analytics."""
    cfg = _load_cfg(_PLUGIN_DIR / "config.json")
    base_url = cfg["tapo_url"].rstrip("/")
    span_days = max(1, min(90, int((end_epoch - start_epoch) / 86400) + 1))
    try:
        data = await asyncio.to_thread(
            _cached_http_json, f"{base_url}/api/history/range?days={span_days}", 30.0, 4.0
        )
    except Exception:
        return []

    raw_series = data.get("series", []) if isinstance(data, dict) else []
    points = [
        {"epoch": int(pt["epoch"]), "w": float(pt.get("total_power_w") or 0.0)}
        for pt in raw_series
        if isinstance(pt, dict)
        and isinstance(pt.get("epoch"), (int, float))
        and start_epoch - 300 <= int(pt["epoch"]) <= end_epoch + 300
    ]
    if not points:
        return []
    return [{"id": "tapo_total", "label": "Tapo Plugs", "color": "#38BDF8", "points": points}]


async def get_daily_energy(_start_date: str | None = None, _end_date: str | None = None) -> list[dict[str, Any]]:
    """Provide daily Tapo plug kWh totals & per-plug breakdown to GivEnergy Costs."""
    cfg = _load_cfg(_PLUGIN_DIR / "config.json")
    base_url = cfg["tapo_url"].rstrip("/")
    try:
        data = await asyncio.to_thread(_cached_http_json, f"{base_url}/api/history/daily?limit=30", 30.0, 4.0)
    except Exception:
        return []

    days = data.get("days", []) if isinstance(data, dict) else []
    out: list[dict[str, Any]] = []
    for d in days:
        if not isinstance(d, dict) or not d.get("date_str"):
            continue
        items: list[dict[str, Any]] = []
        per_dev = d.get("per_device") or {}
        if isinstance(per_dev, dict):
            for dev_id, info in per_dev.items():
                if not isinstance(info, dict):
                    continue
                kwh = round(float(info.get("energy_wh") or 0.0) / 1000.0, 3)
                items.append({"id": str(dev_id), "label": str(info.get("name") or dev_id), "kwh": kwh})
        if not items:
            kwh = round(float(d.get("total_energy_wh") or 0.0) / 1000.0, 3)
            items.append({"id": "tapo_total", "label": "Tapo Plugs", "kwh": kwh})
        out.append({"date_str": str(d["date_str"]), "items": items})
    return out


async def get_daily_costs(
    ctx: Any = None,
    _start_date: str | None = None,
    _end_date: str | None = None,
) -> dict[str, Any]:
    """Expose daily Tapo plug costs to GivEnergy's Total Costs tab (subset of electricity)."""
    cfg = _load_cfg(_PLUGIN_DIR / "config.json")
    base_url = cfg["tapo_url"].rstrip("/")
    try:
        d_res = await asyncio.to_thread(_cached_http_json, f"{base_url}/api/history/daily?limit=30", 30.0, 4.0)
        daily_30 = d_res.get("days", []) if isinstance(d_res, dict) else []
    except Exception:
        daily_30 = []

    fallback_rate_p = 0.0
    is_tou = False
    if ctx is not None and getattr(ctx, "tariff_config", None) is not None:
        try:
            from givenergy_web.tariffs import get_current_rates

            rates = await asyncio.to_thread(get_current_rates, ctx.tariff_config, ctx.tariff_cache)
            fallback_rate_p = float(rates.get("import_rate_p") or 0.0)
            is_tou = getattr(ctx.tariff_config.import_tariff, "mode", "flat") != "flat"
        except Exception:
            pass

    range_for_tou: list[dict[str, Any]] = []
    if is_tou and daily_30:
        try:
            r_res = await asyncio.to_thread(_cached_http_json, f"{base_url}/api/history/range?days=30", 60.0, 4.0)
            if isinstance(r_res, dict):
                range_for_tou = r_res.get("series", [])
        except Exception:
            pass

    enriched = await asyncio.to_thread(_enrich_cost_ledger_days, daily_30, range_for_tou, ctx, fallback_rate_p)
    out_days = []
    for d in enriched:
        per_dev = d.get("per_device") or {}
        day_cost = sum(float(v.get("cost_gbp") or 0.0) for v in per_dev.values() if isinstance(v, dict))
        day_kwh = float(d.get("total_energy_wh") or 0.0) / 1000.0
        out_days.append(
            {
                "date_str": d["date_str"],
                "cost_gbp": round(day_cost, 4),
                "kwh": round(day_kwh, 3),
            }
        )

    return {
        "label": "Tapo Plugs",
        "additive_to_total": False,
        "days": out_days,
    }


def register(router: APIRouter, plugin_dir: Path) -> None:
    global _PLUGIN_DIR
    _PLUGIN_DIR = plugin_dir
    cfg_path = plugin_dir / "config.json"

    @router.get("/config")
    async def get_config() -> dict[str, Any]:
        return {"ok": True, **_load_cfg(cfg_path)}

    @router.post("/config")
    async def update_config(payload: TapoPluginConfigUpdate) -> dict[str, Any]:
        cfg = {
            "tapo_url": payload.tapo_url.strip().rstrip("/"),
            "poll_interval_s": payload.poll_interval_s,
        }
        _save_cfg(cfg_path, cfg)
        return {"ok": True, **cfg}

    @router.get("/summary")
    async def get_summary() -> dict[str, Any]:
        cfg = _load_cfg(cfg_path)
        base_url = cfg["tapo_url"].rstrip("/")
        try:
            data = await asyncio.to_thread(_http_json, f"{base_url}/api/devices", "GET", None, 4.0)
        except Exception as exc:
            return {
                "ok": False,
                "error": f"Cannot reach Tapo Monitor at {base_url}: {exc}",
                "tapo_url": base_url,
                "poll_interval_s": cfg["poll_interval_s"],
                "total_power_w": 0.0,
                "today_energy_wh": 0.0,
                "online_count": 0,
                "devices": [],
            }

        devices = data.get("devices") if isinstance(data, dict) else []
        if not isinstance(devices, list):
            devices = []

        total_power_w = 0.0
        today_energy_wh = 0.0
        online_count = 0
        for d in devices:
            if not isinstance(d, dict):
                continue
            if d.get("online"):
                online_count += 1
            pw = d.get("power_w")
            if isinstance(pw, (int, float)):
                total_power_w += float(pw)
            ewh = d.get("today_energy_wh")
            if isinstance(ewh, (int, float)):
                today_energy_wh += float(ewh)

        return {
            "ok": True,
            "error": None,
            "tapo_url": base_url,
            "poll_interval_s": cfg["poll_interval_s"],
            "total_power_w": round(total_power_w, 1),
            "today_energy_wh": round(today_energy_wh, 1),
            "online_count": online_count,
            "devices": devices,
        }

    @router.post("/devices/{device_id}/power")
    async def toggle_device_power(device_id: str, payload: PowerToggleRequest) -> dict[str, Any]:
        cfg = _load_cfg(cfg_path)
        base_url = cfg["tapo_url"].rstrip("/")
        try:
            res = await asyncio.to_thread(
                _http_json,
                f"{base_url}/api/devices/{device_id}/power",
                "POST",
                {"on": payload.on},
                5.0,
            )
            return {"ok": True, **(res if isinstance(res, dict) else {})}
        except urllib.error.HTTPError as exc:
            raise HTTPException(status_code=exc.code, detail=f"Tapo Monitor error: {exc.reason}") from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Tapo Monitor unreachable: {exc}") from exc

    @router.get("/history")
    async def get_history(
        request: Request,
        mode: str = Query(default="intraday"),
        date: str | None = Query(default=None),
        days: int = Query(default=7, ge=1, le=90),
        limit: int = Query(default=30, ge=1, le=365),
    ) -> dict[str, Any]:
        cfg = _load_cfg(cfg_path)
        base_url = cfg["tapo_url"].rstrip("/")
        ctx = getattr(request.app.state, "ctx", None)

        if mode == "daily":
            tapo_path = f"/api/history/daily?limit={limit}"
        elif mode == "range":
            tapo_path = f"/api/history/range?days={days}"
        else:
            tapo_path = f"/api/history/intraday{f'?date={date}' if date else ''}"

        try:
            tapo_data = await asyncio.to_thread(_cached_http_json, f"{base_url}{tapo_path}", 20.0, 4.0)
        except Exception as exc:
            return {"ok": False, "error": f"Cannot reach Tapo Monitor history at {base_url}: {exc}", "mode": mode}

        daily_plugs: list[dict[str, Any]] = []
        daily_30: list[dict[str, Any]] = []
        if mode == "daily":
            daily_plugs = tapo_data.get("days", []) if isinstance(tapo_data, dict) else []
            daily_30 = daily_plugs
        else:
            try:
                d_res = await asyncio.to_thread(_cached_http_json, f"{base_url}/api/history/daily?limit=30", 30.0, 3.0)
                if isinstance(d_res, dict):
                    daily_30 = d_res.get("days", [])
                    daily_plugs = daily_30[:7]
            except Exception:
                pass

        import_rate_p = 0.0
        currency_symbol = "£"
        import_label = ""
        is_tou = False
        if ctx is not None and getattr(ctx, "tariff_config", None) is not None:
            try:
                from givenergy_web.tariffs import get_current_rates

                rates = await asyncio.to_thread(get_current_rates, ctx.tariff_config, ctx.tariff_cache)
                import_rate_p = float(rates.get("import_rate_p") or 0.0)
                currency_symbol = str(rates.get("currency_symbol") or "£")
                import_label = str(rates.get("import_label") or "")
                is_tou = getattr(ctx.tariff_config.import_tariff, "mode", "flat") != "flat"
            except Exception:
                pass

        range_for_tou: list[dict[str, Any]] = []
        if is_tou and daily_30:
            try:
                r_res = await asyncio.to_thread(_cached_http_json, f"{base_url}/api/history/range?days=30", 60.0, 4.0)
                if isinstance(r_res, dict):
                    range_for_tou = r_res.get("series", [])
            except Exception:
                pass

        enriched_days = await asyncio.to_thread(
            _enrich_cost_ledger_days, daily_30, range_for_tou, ctx, import_rate_p
        )

        giv_items: list[dict[str, Any]] = []
        if ctx is not None and getattr(ctx, "db", None) is not None:
            try:
                if mode == "daily":
                    giv_items = await asyncio.to_thread(ctx.db.get_daily_summaries, limit)
                elif mode == "range":
                    giv_items = await asyncio.to_thread(ctx.db.get_range_series, days, date)
                else:
                    giv_items = await asyncio.to_thread(ctx.db.get_intraday_series, date)
            except Exception:
                giv_items = []

        return {
            "ok": True,
            "mode": mode,
            "tapo": tapo_data if isinstance(tapo_data, dict) else {},
            "givenergy": giv_items,
            "daily_plugs": daily_plugs,
            "cost_ledger": {
                "currency_symbol": currency_symbol,
                "import_rate_p": import_rate_p,
                "import_label": import_label,
                "days": enriched_days,
            },
        }
