"""Unit tests for deploy_plugin.py."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import deploy_plugin


class TestDeployPlugin(unittest.TestCase):
    def test_discover_local_plugins_finds_tapo_plugs(self) -> None:
        plugins = deploy_plugin.discover_local_plugins()
        ids = [p["id"] for p in plugins]
        self.assertIn("tapo_plugs", ids)

    def test_discover_local_plugins_respects_enabled_flag_and_ignores_dot_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".hidden").mkdir()
            (root / ".hidden" / "plugin.json").write_text('{"id": "hidden"}', encoding="utf-8")
            (root / "plug_a").mkdir()
            (root / "plug_a" / "plugin.json").write_text('{"id": "plug_a", "enabled": true}', encoding="utf-8")
            (root / "plug_b").mkdir()
            (root / "plug_b" / "plugin.json").write_text('{"id": "plug_b", "enabled": false}', encoding="utf-8")

            plugins = {p["id"]: p for p in deploy_plugin.discover_local_plugins(root)}
            self.assertEqual(set(plugins.keys()), {"plug_a", "plug_b"})
            self.assertTrue(plugins["plug_a"]["enabled"])
            self.assertFalse(plugins["plug_b"]["enabled"])

    def test_collect_plugin_files_excludes_pycache_and_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp) / "my_plug"
            pdir.mkdir()
            (pdir / "plugin.json").write_text('{"id": "my_plug"}', encoding="utf-8")
            (pdir / "backend.py").write_text("# ok", encoding="utf-8")
            (pdir / "config.json").write_text("{}", encoding="utf-8")
            pycache = pdir / "__pycache__"
            pycache.mkdir()
            (pycache / "backend.cpython-312.pyc").write_bytes(b"123")

            rels = {rel for _, rel in deploy_plugin.collect_plugin_files(pdir)}
            self.assertEqual(rels, {"plugin.json", "backend.py"})

    def test_build_tapo_systemd_unit(self) -> None:
        unit = deploy_plugin.build_tapo_systemd_unit("pi", "/opt/tapo-plug-monitoring", "0.0.0.0", 8000)
        self.assertIn("User=pi", unit)
        self.assertIn("WorkingDirectory=/opt/tapo-plug-monitoring", unit)
        self.assertIn("--host 0.0.0.0 --port 8000", unit)

        unit_with_data = deploy_plugin.build_tapo_systemd_unit(
            "pi",
            "/opt/tapo-plug-monitoring",
            "0.0.0.0",
            8001,
            data_dir="/home/mwarner/givenergy/data/plugins/tapo_plugs",
        )
        self.assertIn(
            'Environment="TAPO_CONFIG_PATH=/home/mwarner/givenergy/data/plugins/tapo_plugs/tapo_config.json"',
            unit_with_data,
        )
        self.assertIn(
            'Environment="TAPO_HISTORY_DB_PATH=/home/mwarner/givenergy/data/plugins/tapo_plugs/tapo_history.db"',
            unit_with_data,
        )

    def test_parse_pi_service_details(self) -> None:
        unit = (
            'Environment="GIVENERGY_PLUGINS_DIR=/custom/plugins"\n'
            "ExecStart=/opt/givenergy-web/.venv/bin/uvicorn givenergy_web.server:app --port 8080\n"
        )
        pdir, port = deploy_plugin._parse_pi_service_details(unit, "/opt/givenergy-web")
        self.assertEqual(pdir, "/custom/plugins")
        self.assertEqual(port, 8080)

    def test_check_givenergy_pi_missing_install(self) -> None:
        fake_ssh = MagicMock()
        fake_pm = MagicMock()
        fake_pm.SSHClient.return_value = fake_ssh

        with patch.object(deploy_plugin, "paramiko", fake_pm), patch.object(
            deploy_plugin, "run_remote", return_value=(1, "", "")
        ):
            res = deploy_plugin.check_givenergy_pi("192.168.0.98", "pi", "pw")
            self.assertFalse(res.ok)
            self.assertFalse(res.givenergy_installed)

    def test_check_givenergy_pi_valid_v3(self) -> None:
        fake_ssh = MagicMock()
        fake_pm = MagicMock()
        fake_pm.SSHClient.return_value = fake_ssh

        responses = [
            (0, "", ""),  # test -d /opt/givenergy-web/givenergy_web
            (0, "", ""),  # test -f /opt/givenergy-web/givenergy_web/plugins.py
            (0, "ExecStart=/opt/givenergy-web/.venv/bin/uvicorn givenergy_web.server:app --port 80", ""),
            (0, "active", ""),
            (0, json.dumps({"ok": True, "plugins_dir": "/opt/givenergy-web/data/plugins", "plugins": []}), ""),
            (0, "", ""),  # cat tapo-plug-monitoring.service
            (0, "8001", ""),  # free port probe
        ]
        with patch.object(deploy_plugin, "paramiko", fake_pm), patch.object(
            deploy_plugin, "run_remote", side_effect=responses
        ):
            res = deploy_plugin.check_givenergy_pi("192.168.0.98", "pi", "pw")
            self.assertTrue(res.ok)
            self.assertTrue(res.givenergy_installed)
            self.assertTrue(res.plugin_support)
            self.assertTrue(res.service_active)
            self.assertEqual(res.plugins_dir, "/opt/givenergy-web/data/plugins")
            self.assertEqual(res.api_url, "http://192.168.0.98")
            self.assertEqual(res.recommended_tapo_port, 8001)

    def test_check_givenergy_pi_custom_working_directory_and_port(self) -> None:
        fake_ssh = MagicMock()
        fake_pm = MagicMock()
        fake_pm.SSHClient.return_value = fake_ssh

        unit_text = (
            "[Service]\n"
            "WorkingDirectory=/home/mwarner/givenergy\n"
            "ExecStart=/home/mwarner/givenergy/.venv/bin/uvicorn givenergy_web.server:app --port 8081\n"
        )
        responses = [
            (1, "", ""),  # test -d /opt/givenergy-web/givenergy_web (not at default path)
            (0, unit_text, ""),  # cat /etc/systemd/system/givenergy-web.service
            (0, "", ""),  # test -d /home/mwarner/givenergy/givenergy_web
            (0, "", ""),  # test -f /home/mwarner/givenergy/givenergy_web/plugins.py
            (0, "active", ""),  # systemctl is-active givenergy-web.service
            (0, json.dumps({"ok": True, "plugins_dir": "/home/mwarner/givenergy/data/plugins", "plugins": []}), ""),
            (0, "", ""),  # cat tapo-plug-monitoring.service
            (0, "8000", ""),  # free port probe
        ]
        with patch.object(deploy_plugin, "paramiko", fake_pm), patch.object(
            deploy_plugin, "run_remote", side_effect=responses
        ) as mock_run:
            res = deploy_plugin.check_givenergy_pi("192.168.0.98", "pi", "pw")
            self.assertTrue(res.ok)
            self.assertTrue(res.givenergy_installed)
            self.assertTrue(res.plugin_support)
            self.assertTrue(res.service_active)
            self.assertEqual(res.plugins_dir, "/home/mwarner/givenergy/data/plugins")
            self.assertEqual(res.api_url, "http://192.168.0.98:8081")
            self.assertEqual(res.recommended_tapo_port, 8000)
            called_cmds = [call.args[1] for call in mock_run.call_args_list]
            self.assertTrue(any("http://127.0.0.1:8081/api/plugins" in c for c in called_cmds))

    def test_verify_tapo_credentials_requires_fields(self) -> None:
        res = deploy_plugin.verify_tapo_credentials("", "secret")
        self.assertFalse(res.ok)
        res2 = deploy_plugin.verify_tapo_credentials("user@example.com", "")
        self.assertFalse(res2.ok)

    def test_verify_tapo_credentials_handles_auth_failure(self) -> None:
        with patch.object(
            deploy_plugin,
            "_verify_tapo_via_module",
            return_value={"ok": False, "authenticated": False, "devices": [], "error": "Invalid credentials"},
        ), patch.dict("sys.modules", {"tapo": MagicMock()}):
            res = deploy_plugin.verify_tapo_credentials("user@example.com", "wrong")
            self.assertFalse(res.ok)
            self.assertFalse(res.authenticated)
            self.assertIn("Invalid credentials", res.message)

    def test_verify_tapo_credentials_success_with_devices(self) -> None:
        devs = [{"id": "1", "ip": "192.168.0.10", "name": "Desk", "model": "P110", "device_type": "PlugEnergyMonitoring"}]
        with patch.object(
            deploy_plugin,
            "_verify_tapo_via_module",
            return_value={"ok": True, "authenticated": True, "devices": devs, "error": None},
        ), patch.dict("sys.modules", {"tapo": MagicMock()}):
            res = deploy_plugin.verify_tapo_credentials("user@example.com", "good")
            self.assertTrue(res.ok)
            self.assertTrue(res.authenticated)
            self.assertEqual(len(res.discovered_devices), 1)
            self.assertIn("Desk", res.message)


if __name__ == "__main__":
    unittest.main()
