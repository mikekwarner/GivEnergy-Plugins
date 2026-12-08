"""Unit tests for the glowmarkt_gas plugin."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI

import deploy_plugin

PLUGIN_DIR = Path(__file__).resolve().parent.parent / "glowmarkt_gas"


def _load_backend():
    spec = importlib.util.spec_from_file_location("glowmarkt_gas_backend_test", PLUGIN_DIR / "backend.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["glowmarkt_gas_backend_test"] = mod
    spec.loader.exec_module(mod)
    return mod


async def _asgi_req(app: FastAPI, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    raw_body = json.dumps(body).encode("utf-8") if body is not None else b""
    if "?" in path:
        raw_path, qs = path.split("?", 1)
    else:
        raw_path, qs = path, ""
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": raw_path,
        "raw_path": raw_path.encode("ascii"),
        "query_string": qs.encode("ascii"),
        "headers": [(b"host", b"127.0.0.1"), (b"content-type", b"application/json")],
        "client": ("127.0.0.1", 12345),
        "server": ("127.0.0.1", 80),
    }
    status_code = 500
    chunks: list[bytes] = []
    sent = False

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": raw_body, "more_body": False}
        await asyncio.sleep(0.05)
        return {"type": "http.disconnect"}

    async def send(msg):
        nonlocal status_code
        if msg["type"] == "http.response.start":
            status_code = msg["status"]
        elif msg["type"] == "http.response.body":
            chunks.append(msg.get("body", b""))

    await app(scope, receive, send)
    return status_code, json.loads(b"".join(chunks).decode("utf-8"))


class TestGlowmarktGasPlugin(unittest.TestCase):
    def test_manifest_discovered_by_deploy_plugin(self) -> None:
        plugins = {p["id"]: p for p in deploy_plugin.discover_local_plugins()}
        self.assertIn("glowmarkt_gas", plugins)
        self.assertTrue(plugins["glowmarkt_gas"]["enabled"])
        manifest = json.loads((PLUGIN_DIR / "plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["slot"], "tab")
        self.assertEqual(manifest["tab_label"], "🔥 Gas")

    def test_chunked_sync_and_daily_costs(self) -> None:
        mod = _load_backend()
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            cfg_path = tdir / "config.json"
            db_path = tdir / "gas_data.db"
            cfg_path.write_text(
                json.dumps(
                    {
                        "username": "user@example.com",
                        "password": "secret",
                        "unit_rate_p": 10.0,
                        "standing_charge_p": 50.0,
                        "sync_interval_min": 60,
                    }
                ),
                encoding="utf-8",
            )
            mod._TOKEN_CACHE.update({"token": "", "exp": 0, "username": ""})

            base_ep = 1764979200  # 2025-12-06T00:00:00Z

            def fake_http(url: str, method: str = "GET", body=None, headers=None, timeout: float = 15.0):
                if url.endswith("/auth"):
                    return {"valid": True, "token": "jwt-123", "exp": int(time.time()) + 3600}
                if url.endswith("/virtualentity"):
                    return [{"veId": "ve-1"}]
                if url.endswith("/virtualentity/ve-1/resources"):
                    return [
                        {"classifier": "electricity.consumption", "resourceId": "elec-1"},
                        {"classifier": "gas.consumption", "resourceId": "gas-1"},
                        {"classifier": "gas.consumption.cost", "resourceId": "gas-cost-1"},
                    ]
                if "/resource/gas-1/readings" in url:
                    return {"data": [[base_ep, 2.5], [base_ep + 1800, 1.5]]}
                raise AssertionError(f"Unexpected URL: {url}")

            with patch.object(mod, "_http_json", side_effect=fake_http):
                res = mod._sync_days_sync(cfg_path, db_path, days=25)

            self.assertTrue(res["ok"])
            # 25 days in 10-day chunks = 3 chunks
            self.assertEqual(res["chunks"], 3)

            costs = mod._get_daily_costs_sync(cfg_path, db_path)
            self.assertEqual(costs["label"], "Gas")
            self.assertTrue(costs["additive_to_total"])
            self.assertEqual(len(costs["days"]), 1)
            day = costs["days"][0]
            self.assertEqual(day["kwh"], 4.0)
            # 4.0 kWh * 10p + 50p standing = 90p = £0.90
            self.assertAlmostEqual(day["cost_gbp"], 0.90, places=4)

    def test_config_routes_mask_and_preserve_password(self) -> None:
        mod = _load_backend()
        from fastapi import APIRouter

        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            app = FastAPI()
            router = APIRouter(prefix="/api/plugins/glowmarkt_gas")
            mod.register(router, tdir)
            app.include_router(router)

            st, res = asyncio.run(
                _asgi_req(
                    app,
                    "POST",
                    "/api/plugins/glowmarkt_gas/config",
                    {
                        "username": "bright@example.com",
                        "password": "my-secret-password",
                        "unit_rate_p": 6.5,
                        "standing_charge_p": 30.0,
                        "sync_interval_min": 60,
                    },
                )
            )
            self.assertEqual(st, 200)
            self.assertTrue(res["has_password"])
            self.assertNotIn("password", res)

            # Updating rate without sending password should keep existing password
            st2, res2 = asyncio.run(
                _asgi_req(
                    app,
                    "POST",
                    "/api/plugins/glowmarkt_gas/config",
                    {
                        "username": "bright@example.com",
                        "password": "",
                        "unit_rate_p": 7.0,
                        "standing_charge_p": 32.0,
                        "sync_interval_min": 120,
                    },
                )
            )
            self.assertEqual(st2, 200)
            self.assertTrue(res2["has_password"])
            saved = json.loads((tdir / "config.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["password"], "my-secret-password")
            self.assertEqual(saved["unit_rate_p"], 7.0)

    def test_verify_glowmarkt_credentials_discovers_resource_and_tariff(self) -> None:
        def fake_glow(path: str, method: str = "GET", body=None, token: str = "", timeout: float = 12.0):
            if path == "/auth":
                return {"valid": True, "token": "tok-1"}
            if path == "/virtualentity":
                return [{"veId": "ve-1"}]
            if path == "/virtualentity/ve-1/resources":
                return [
                    {"classifier": "gas.consumption", "resourceId": "gas-res-1"},
                    {"classifier": "gas.consumption.cost", "resourceId": "gas-cost-1"},
                ]
            if path == "/resource/gas-cost-1/tariff":
                return {"data": [{"currentRates": {"rate": 6.45, "standingCharge": 30.12}}]}
            raise AssertionError(f"Unexpected path: {path}")

        with patch.object(deploy_plugin, "_glowmarkt_json", side_effect=fake_glow):
            res = deploy_plugin.verify_glowmarkt_credentials("user@example.com", "pw")

        self.assertTrue(res.ok)
        self.assertEqual(res.resource_id, "gas-res-1")
        self.assertEqual(res.cost_resource_id, "gas-cost-1")
        self.assertAlmostEqual(res.unit_rate_p or 0.0, 6.45)
        self.assertAlmostEqual(res.standing_charge_p or 0.0, 30.12)

    def test_deploy_to_windows_writes_gas_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            plugins_dir = Path(tmp) / "plugins"
            fake_pre = deploy_plugin.PreflightResult(
                ok=True,
                target="windows:local",
                givenergy_installed=True,
                plugin_support=True,
                plugins_dir=str(plugins_dir),
                message="OK",
            )
            with patch.object(deploy_plugin, "check_givenergy_windows", return_value=fake_pre), patch.object(
                deploy_plugin.subprocess, "run"
            ) as mock_run:
                mock_run.return_value.returncode = 1
                rc = deploy_plugin.deploy_to_windows(
                    plugin_ids=["glowmarkt_gas"],
                    plugins_dir_override=str(plugins_dir),
                    gas_config={
                        "username": "bright@example.com",
                        "password": "secret",
                        "unit_rate_p": 6.8,
                        "standing_charge_p": 31.2,
                        "sync_interval_min": 90,
                        "resource_id": "gas-1",
                    },
                    log_cb=lambda _m: None,
                )
            self.assertEqual(rc, 0)
            cfg = json.loads((plugins_dir / "glowmarkt_gas" / "config.json").read_text(encoding="utf-8"))
            self.assertEqual(cfg["username"], "bright@example.com")
            self.assertEqual(cfg["password"], "secret")
            self.assertEqual(cfg["unit_rate_p"], 6.8)
            self.assertEqual(cfg["standing_charge_p"], 31.2)
            self.assertEqual(cfg["sync_interval_min"], 90)
            self.assertEqual(cfg["resource_id"], "gas-1")

            # Upgrading existing install should preserve existing tariff & tariff_history
            cfg["unit_rate_p"] = 8.88
            cfg["standing_charge_p"] = 15.10
            cfg["tariff_history"] = [
                {"id": "t1", "name": "My Real Gas", "effective_from": "2026-01-01", "unit_rate_p": 8.88, "standing_charge_p": 15.10}
            ]
            (plugins_dir / "glowmarkt_gas" / "config.json").write_text(json.dumps(cfg, indent=2), encoding="utf-8")

            with patch.object(deploy_plugin, "check_givenergy_windows", return_value=fake_pre), patch.object(
                deploy_plugin.subprocess, "run"
            ) as mock_run:
                mock_run.return_value.returncode = 1
                rc2 = deploy_plugin.deploy_to_windows(
                    plugin_ids=["glowmarkt_gas"],
                    plugins_dir_override=str(plugins_dir),
                    gas_config={
                        "username": "bright@example.com",
                        "password": "secret",
                        "unit_rate_p": 6.24,
                        "standing_charge_p": 31.65,
                        "sync_interval_min": 60,
                    },
                    log_cb=lambda _m: None,
                )
            self.assertEqual(rc2, 0)
            cfg_after = json.loads((plugins_dir / "glowmarkt_gas" / "config.json").read_text(encoding="utf-8"))
            self.assertEqual(cfg_after["unit_rate_p"], 8.88)
            self.assertEqual(cfg_after["standing_charge_p"], 15.10)
            self.assertEqual(len(cfg_after["tariff_history"]), 1)
            self.assertEqual(cfg_after["tariff_history"][0]["name"], "My Real Gas")

    def test_history_anchored_date_navigation(self) -> None:
        mod = _load_backend()
        from fastapi import APIRouter

        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            app = FastAPI()
            router = APIRouter(prefix="/api/plugins/glowmarkt_gas")
            mod.register(router, tdir)
            app.include_router(router)

            db_path = tdir / "gas_data.db"
            # Insert readings on 2025-12-05 and 2025-12-06
            ep_dec5 = int(time.mktime(time.strptime("2025-12-05 12:00:00", "%Y-%m-%d %H:%M:%S")))
            ep_dec6 = int(time.mktime(time.strptime("2025-12-06 12:00:00", "%Y-%m-%d %H:%M:%S")))
            mod._upsert_readings(db_path, [(ep_dec5, 3.0), (ep_dec6, 5.0)])

            st, res = asyncio.run(
                _asgi_req(app, "GET", "/api/plugins/glowmarkt_gas/history?mode=intraday&date=2025-12-05")
            )
            self.assertEqual(st, 200)
            self.assertEqual(res["date"], "2025-12-05")
            self.assertEqual(len(res["series"]), 1)
            self.assertAlmostEqual(res["series"][0]["kwh"], 3.0)

            st2, res2 = asyncio.run(
                _asgi_req(app, "GET", "/api/plugins/glowmarkt_gas/history?mode=daily&date=2025-12-05&limit=7")
            )
            self.assertEqual(st2, 200)
            self.assertEqual(res2["end_date"], "2025-12-05")
            self.assertEqual([d["date_str"] for d in res2["series"]], ["2025-12-05"])

    def test_tariff_history_and_comparison(self) -> None:
        mod = _load_backend()
        from fastapi import APIRouter

        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            app = FastAPI()
            router = APIRouter(prefix="/api/plugins/glowmarkt_gas")
            mod.register(router, tdir)
            app.include_router(router)

            db_path = tdir / "gas_data.db"
            ep_dec1 = int(time.mktime(time.strptime("2025-12-01 12:00:00", "%Y-%m-%d %H:%M:%S")))
            ep_dec10 = int(time.mktime(time.strptime("2025-12-10 12:00:00", "%Y-%m-%d %H:%M:%S")))
            mod._upsert_readings(db_path, [(ep_dec1, 10.0), (ep_dec10, 10.0)])

            # Base tariff from 2025-01-01: 10p/kWh, 20p/day
            asyncio.run(
                _asgi_req(
                    app,
                    "POST",
                    "/api/plugins/glowmarkt_gas/tariff-history",
                    {"name": "Old Rate", "effective_from": "2025-01-01", "unit_rate_p": 10.0, "standing_charge_p": 20.0},
                )
            )
            # New tariff from 2025-12-05: 5p/kWh, 10p/day
            st, th = asyncio.run(
                _asgi_req(
                    app,
                    "POST",
                    "/api/plugins/glowmarkt_gas/tariff-history",
                    {"name": "New Rate", "effective_from": "2025-12-05", "unit_rate_p": 5.0, "standing_charge_p": 10.0},
                )
            )
            self.assertEqual(st, 200)
            self.assertEqual(len(th["tariff_history"]), 2)

            costs = mod._get_daily_costs_sync(tdir / "config.json", db_path)
            by_date = {d["date_str"]: d["cost_gbp"] for d in costs["days"]}
            # Dec 1: 10 * 10p + 20p = 120p = £1.20
            self.assertAlmostEqual(by_date["2025-12-01"], 1.20, places=4)
            # Dec 10: 10 * 5p + 10p = 60p = £0.60
            self.assertAlmostEqual(by_date["2025-12-10"], 0.60, places=4)

            # What-if comparison against a 4p/kWh, 10p/day quote (20 kWh * 4p + 2*10p = £1.00 vs £1.80 baseline -> -£0.80)
            st_c, cmp_res = asyncio.run(
                _asgi_req(
                    app,
                    "POST",
                    "/api/plugins/glowmarkt_gas/tariff-compare",
                    {
                        "days": 0,
                        "candidates": [{"id": "q1", "name": "Cheap Gas", "unit_rate_p": 4.0, "standing_charge_p": 10.0}],
                        "compare_all": False,
                    },
                )
            )
            self.assertEqual(st_c, 200)
            self.assertTrue(cmp_res["ok"])
            self.assertEqual(len(cmp_res["results"]), 2)
            self.assertAlmostEqual(cmp_res["results"][0]["total_cost_gbp"], 1.80, places=2)
            self.assertAlmostEqual(cmp_res["results"][1]["total_cost_gbp"], 1.00, places=2)
            self.assertAlmostEqual(cmp_res["results"][1]["diff_gbp"], -0.80, places=2)

            # Live Octopus variable/tracker tariff with historical rates vs missing historic vs Fixed tariff
            def fake_hist(pcode: str, tcode: str, s_d: str, e_d: str):
                if pcode == "TRACKER":
                    return {"2025-12-01": 6.0, "2025-12-10": 4.0}, {"2025-12-01": 20.0, "2025-12-10": 20.0}
                return {"2025-12-10": 5.0}, {"2025-12-10": 20.0}  # missing 2025-12-01 -> skipped for variable/tracker

            with patch.object(mod, "_fetch_octopus_gas_history_rates", side_effect=fake_hist):
                st_l, cmp_live = asyncio.run(
                    _asgi_req(
                        app,
                        "POST",
                        "/api/plugins/glowmarkt_gas/tariff-compare",
                        {
                            "days": 0,
                            "candidates": [
                                {"id": "TRACKER", "name": "Octopus Tracker Gas", "unit_rate_p": 5.0, "standing_charge_p": 20.0, "product_code": "TRACKER", "tariff_code": "G-1R-TRACKER-C", "is_tracker": True},
                                {"id": "VARNEW", "name": "New Variable Gas", "unit_rate_p": 5.0, "standing_charge_p": 20.0, "product_code": "VARNEW", "tariff_code": "G-1R-VARNEW-C", "is_variable": True},
                                {"id": "FIX12M", "name": "Octopus 12M Fixed", "unit_rate_p": 9.0, "standing_charge_p": 25.0, "product_code": "FIX12M", "tariff_code": "G-1R-FIX12M-C", "is_tracker": False, "is_variable": False},
                            ],
                        },
                    )
                )
            self.assertEqual(st_l, 200)
            self.assertEqual(cmp_live["skipped"], ["New Variable Gas"])
            self.assertEqual(len(cmp_live["results"]), 3)
            # Tracker: 10*6p + 20p + 10*4p + 20p = 140p = £1.40
            self.assertAlmostEqual(cmp_live["results"][1]["total_cost_gbp"], 1.40, places=2)
            # Fixed 12M: 20*9p + 2*25p = 230p = £2.30
            self.assertAlmostEqual(cmp_live["results"][2]["total_cost_gbp"], 2.30, places=2)
