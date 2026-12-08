"""PySide6 Deployment Wizard for GivEnergy Plugins & Tapo Plug Monitoring."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QIcon
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSpinBox,
    QTextEdit,
    QVBoxLayout,
    QWidget,
    QWizard,
    QWizardPage,
)

import deploy_plugin

__version__ = "1.1.0"

WIZARD_STYLESHEET = """
QWizard, QWizardPage, QWidget {
    background-color: #0B101B;
    color: #F1F5F9;
    font-family: 'Segoe UI', sans-serif;
    font-size: 13px;
}
QLabel, QCheckBox, QRadioButton {
    background-color: transparent;
}
QGroupBox {
    background-color: #111827;
    border: 1px solid #1F2A40;
    border-radius: 8px;
    margin-top: 6px;
    padding: 26px 12px 12px 12px;
    font-weight: 700;
    color: #93C5FD;
}
QGroupBox::title {
    subcontrol-origin: padding;
    subcontrol-position: top left;
    left: 14px;
    top: 8px;
    padding: 0px;
    background-color: transparent;
}
QGroupBox:disabled {
    background-color: #0D1320;
    border-color: #162033;
    color: #475569;
}
QLineEdit, QSpinBox {
    background-color: #090D16;
    color: #F8FAFC;
    border: 1px solid #2E3F5E;
    border-radius: 6px;
    padding: 5px 10px;
    min-height: 22px;
}
QLineEdit:disabled, QSpinBox:disabled {
    background-color: #0D1320;
    color: #475569;
    border-color: #1E293B;
}
QLineEdit:focus, QSpinBox:focus {
    border-color: #3B82F6;
}
QPushButton {
    background-color: #192234;
    color: #F1F5F9;
    border: 1px solid #2E3F5E;
    border-radius: 6px;
    padding: 7px 14px;
    font-weight: 600;
}
QPushButton:hover {
    background-color: #24314A;
    border-color: #47608A;
}
QPushButton:disabled {
    background-color: #0D1320;
    color: #475569;
    border-color: #1E293B;
}
QPushButton#primaryBtn {
    background-color: #1D4ED8;
    border-color: #3B82F6;
}
QPushButton#primaryBtn:hover {
    background-color: #2563EB;
}
QTextEdit {
    background-color: #090D16;
    color: #E2E8F0;
    border: 1px solid #26344D;
    border-radius: 6px;
    font-family: Consolas, monospace;
    font-size: 12px;
}
QProgressBar {
    background-color: #090D16;
    border: 1px solid #26344D;
    border-radius: 6px;
    text-align: center;
    height: 18px;
}
QProgressBar::chunk {
    background-color: #2563EB;
    border-radius: 5px;
}
"""


class PreflightWorker(QThread):
    finished_result = Signal(object)

    def __init__(self, target: str, host: str, user: str, password: str) -> None:
        super().__init__()
        self.target = target
        self.host = host
        self.user = user
        self.password = password

    def run(self) -> None:
        if self.target == "windows":
            res = deploy_plugin.check_givenergy_windows()
        else:
            res = deploy_plugin.check_givenergy_pi(self.host, self.user, self.password)
        self.finished_result.emit(res)


class TapoCheckWorker(QThread):
    finished_result = Signal(object)

    def __init__(self, username: str, password: str) -> None:
        super().__init__()
        self.username = username
        self.password = password

    def run(self) -> None:
        res = deploy_plugin.verify_tapo_credentials(self.username, self.password)
        self.finished_result.emit(res)


class GlowmarktCheckWorker(QThread):
    finished_result = Signal(object)

    def __init__(self, username: str, password: str) -> None:
        super().__init__()
        self.username = username
        self.password = password

    def run(self) -> None:
        res = deploy_plugin.verify_glowmarkt_credentials(self.username, self.password)
        self.finished_result.emit(res)


class DeployWorker(QThread):
    log_line = Signal(str)
    finished_code = Signal(int)

    def __init__(self, params: dict[str, Any]) -> None:
        super().__init__()
        self.params = params

    def run(self) -> None:
        p = self.params
        try:
            if p["target"] == "windows":
                rc = deploy_plugin.deploy_to_windows(
                    plugin_ids=p["plugin_ids"],
                    tapo_url=p["tapo_url"],
                    poll_interval_s=p["poll_interval_s"],
                    gas_config=p.get("gas_config"),
                    log_cb=self.log_line.emit,
                )
            else:
                rc = deploy_plugin.deploy_to_pi(
                    host=p["host"],
                    user=p["user"],
                    password=p["password"],
                    plugin_ids=p["plugin_ids"],
                    tapo_url=p["tapo_url"],
                    poll_interval_s=p["poll_interval_s"],
                    install_tapo_monitor=p["install_sidecar"],
                    tapo_monitor_dir=Path(p["sidecar_dir"]),
                    copy_tapo_config=p["copy_tapo_config"],
                    tapo_username=p["tapo_username"],
                    tapo_password=p["tapo_password"],
                    discovered_devices=p["discovered_devices"],
                    tapo_bind_host=p["tapo_bind_host"],
                    tapo_port=p["tapo_port"],
                    gas_config=p.get("gas_config"),
                    log_cb=self.log_line.emit,
                )
        except Exception as exc:
            self.log_line.emit(f"[ERROR] {exc}")
            rc = 1
        self.finished_code.emit(rc)


def _wizard_config_path() -> Path:
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "GivEnergyPlugins" / "wizard.config"
    return Path.home() / ".config" / "givenergy-plugins" / "wizard.config"


def _givenergy_wizard_config_path() -> Path:
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "GivEnergyLocalControl" / "wizard.config"
    return Path.home() / ".config" / "givenergy-local-control" / "wizard.config"


def _dpapi_protect(plaintext: str) -> str:
    if not plaintext or sys.platform != "win32":
        return ""
    import base64
    import ctypes
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]

    raw = plaintext.encode("utf-8")
    buf = ctypes.create_string_buffer(raw, len(raw))
    blob_in = DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte)))
    blob_out = DATA_BLOB()
    if not ctypes.windll.crypt32.CryptProtectData(
        ctypes.byref(blob_in), "GivEnergyPluginsWizard", None, None, None, 0, ctypes.byref(blob_out)
    ):
        return ""
    try:
        out_bytes = ctypes.string_at(blob_out.pbData, blob_out.cbData)
        return "dpapi:" + base64.b64encode(out_bytes).decode("ascii")
    finally:
        ctypes.windll.kernel32.LocalFree(blob_out.pbData)


def _dpapi_unprotect(token: str) -> str:
    if not token or not token.startswith("dpapi:") or sys.platform != "win32":
        return ""
    import base64
    import ctypes
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]

    try:
        raw = base64.b64decode(token[6:].encode("ascii"))
    except Exception:
        return ""
    buf = ctypes.create_string_buffer(raw, len(raw))
    blob_in = DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte)))
    blob_out = DATA_BLOB()
    if not ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)
    ):
        return ""
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData).decode("utf-8", errors="replace")
    finally:
        ctypes.windll.kernel32.LocalFree(blob_out.pbData)


def _load_config_file(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {}
        if data.get("pi_pass_dpapi"):
            data["pi_pass"] = _dpapi_unprotect(str(data["pi_pass_dpapi"]))
        if data.get("tapo_pass_dpapi"):
            data["tapo_pass"] = _dpapi_unprotect(str(data["tapo_pass_dpapi"]))
        if data.get("gas_pass_dpapi"):
            data["gas_pass"] = _dpapi_unprotect(str(data["gas_pass_dpapi"]))
        hosts = data.get("hosts")
        if isinstance(hosts, dict):
            for h_cfg in hosts.values():
                if isinstance(h_cfg, dict) and h_cfg.get("pi_pass_dpapi"):
                    h_cfg["pi_pass"] = _dpapi_unprotect(str(h_cfg["pi_pass_dpapi"]))
        return data
    except Exception:
        return {}


def _load_wizard_config() -> dict[str, Any]:
    """Load saved credentials from GivEnergyPlugins, falling back to GivEnergyLocalControl for SSH."""
    own = _load_config_file(_wizard_config_path())
    giv = _load_config_file(_givenergy_wizard_config_path())
    if not own and giv:
        return giv
    if giv:
        merged = dict(giv)
        merged.update(own)
        hosts = dict(giv.get("hosts") or {})
        hosts.update(own.get("hosts") or {})
        if hosts:
            merged["hosts"] = hosts
        return merged
    return own


def _get_saved_host_creds(saved: dict[str, Any], host: str) -> dict[str, Any]:
    key = (host or "").strip()
    if not key:
        return {}
    hosts = saved.get("hosts")
    if isinstance(hosts, dict) and isinstance(hosts.get(key), dict):
        return dict(hosts[key])
    if str(saved.get("pi_host", "")).strip() == key:
        return {
            "pi_user": saved.get("pi_user", ""),
            "pi_pass": saved.get("pi_pass", ""),
        }
    return {}


def _save_wizard_config(
    *,
    host: str | None = None,
    user: str | None = None,
    password: str | None = None,
    remember_ssh: bool | None = None,
    tapo_user: str | None = None,
    tapo_pass: str | None = None,
    remember_tapo: bool | None = None,
    gas_user: str | None = None,
    gas_pass: str | None = None,
    gas_rate: float | None = None,
    gas_sc: float | None = None,
    gas_sync_min: int | None = None,
    remember_gas: bool | None = None,
) -> None:
    p = _wizard_config_path()
    existing = _load_config_file(p)
    existing.pop("pi_pass", None)
    existing.pop("tapo_pass", None)
    existing.pop("gas_pass", None)
    hosts_map = existing.get("hosts")
    if not isinstance(hosts_map, dict):
        hosts_map = {}
    for h_cfg in hosts_map.values():
        if isinstance(h_cfg, dict):
            h_cfg.pop("pi_pass", None)

    if remember_ssh is not None and host is not None:
        host_key = host.strip()
        if not remember_ssh:
            if host_key:
                hosts_map.pop(host_key, None)
            if str(existing.get("pi_host", "")).strip() == host_key or not host_key:
                for k in ("pi_host", "pi_user", "pi_pass_dpapi"):
                    existing.pop(k, None)
        elif host_key:
            entry: dict[str, Any] = {"pi_user": (user or "").strip()}
            enc = _dpapi_protect(password or "")
            if enc:
                entry["pi_pass_dpapi"] = enc
            hosts_map[host_key] = entry
            existing["pi_host"] = host_key
            existing["pi_user"] = (user or "").strip()
            if enc:
                existing["pi_pass_dpapi"] = enc
        if hosts_map:
            existing["hosts"] = hosts_map
        else:
            existing.pop("hosts", None)

    if remember_tapo is not None:
        if not remember_tapo:
            for k in ("tapo_user", "tapo_pass_dpapi"):
                existing.pop(k, None)
        elif tapo_user and tapo_pass:
            existing["tapo_user"] = tapo_user.strip()
            enc_t = _dpapi_protect(tapo_pass)
            if enc_t:
                existing["tapo_pass_dpapi"] = enc_t

    if remember_gas is not None:
        if not remember_gas:
            for k in ("gas_user", "gas_pass_dpapi"):
                existing.pop(k, None)
        elif gas_user and gas_pass:
            existing["gas_user"] = gas_user.strip()
            enc_g = _dpapi_protect(gas_pass)
            if enc_g:
                existing["gas_pass_dpapi"] = enc_g
    if gas_rate is not None:
        existing["gas_rate"] = float(gas_rate)
    if gas_sc is not None:
        existing["gas_sc"] = float(gas_sc)
    if gas_sync_min is not None:
        existing["gas_sync_min"] = int(gas_sync_min)

    try:
        if not existing:
            if p.exists():
                p.unlink()
            return
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(existing, indent=2), encoding="utf-8")
    except Exception:
        pass


PAGE_TARGET = 0
PAGE_PLUGINS = 1
PAGE_TAPO = 2
PAGE_GAS = 3
PAGE_DEPLOY = 4


class TargetCheckPage(QWizardPage):
    def __init__(self) -> None:
        super().__init__()
        self.setTitle("Target Device & GivEnergy Check")
        self.setSubTitle(
            "Select the target device and verify that GivEnergy Local Control v3.0.0+ is installed."
        )
        self._preflight: deploy_plugin.PreflightResult | None = None
        self._worker: PreflightWorker | None = None

        layout = QVBoxLayout(self)

        target_box = QGroupBox("1. Deployment Target")
        target_layout = QHBoxLayout(target_box)
        self.rb_pi = QRadioButton("Raspberry Pi (SSH / SFTP)")
        self.rb_win = QRadioButton("Local Windows Machine")
        self.rb_pi.setChecked(True)
        grp = QButtonGroup(self)
        grp.addButton(self.rb_pi)
        grp.addButton(self.rb_win)
        target_layout.addWidget(self.rb_pi)
        target_layout.addWidget(self.rb_win)
        layout.addWidget(target_box)

        saved = _load_wizard_config()
        default_host = os.environ.get("GIVENERGY_PI_HOST", "") or str(saved.get("pi_host") or "192.168.0.98")
        host_creds = _get_saved_host_creds(saved, default_host)

        self.ssh_box = QGroupBox("2. Raspberry Pi SSH Credentials")
        ssh_form = QFormLayout(self.ssh_box)
        self.host_edit = QLineEdit(default_host)
        self.user_edit = QLineEdit(os.environ.get("GIVENERGY_PI_USER", "") or str(host_creds.get("pi_user") or "pi"))
        self.pass_edit = QLineEdit(os.environ.get("GIVENERGY_PI_PASS", "") or str(host_creds.get("pi_pass") or ""))
        self.pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.remember_ssh_cb = QCheckBox("Remember SSH credentials securely on this PC (Windows DPAPI encrypted)")
        self.remember_ssh_cb.setChecked(bool(host_creds.get("pi_pass") or not saved))
        ssh_form.addRow("Pi IP / Hostname:", self.host_edit)
        ssh_form.addRow("SSH Username:", self.user_edit)
        ssh_form.addRow("SSH Password:", self.pass_edit)
        ssh_form.addRow("", self.remember_ssh_cb)
        layout.addWidget(self.ssh_box)

        check_box = QGroupBox("3. GivEnergy Pre-Flight Verification")
        check_layout = QVBoxLayout(check_box)
        btn_row = QHBoxLayout()
        self.check_btn = QPushButton("Check GivEnergy Installation")
        self.check_btn.setObjectName("primaryBtn")
        btn_row.addWidget(self.check_btn)
        btn_row.addStretch(1)
        check_layout.addLayout(btn_row)

        self.status_label = QLabel("Click 'Check GivEnergy Installation' to verify the target device.")
        self.status_label.setWordWrap(True)
        check_layout.addWidget(self.status_label)
        layout.addWidget(check_box)
        layout.addStretch(1)

        self._auto_checked = False

        self.rb_pi.toggled.connect(self._on_target_changed)
        self.host_edit.textChanged.connect(self._on_host_changed)
        self.user_edit.textChanged.connect(self._invalidate)
        self.pass_edit.textChanged.connect(self._invalidate)
        self.check_btn.clicked.connect(self._run_check)

    def initializePage(self) -> None:
        if (
            not self._auto_checked
            and self._preflight is None
            and self.rb_pi.isChecked()
            and self.host_edit.text().strip()
            and self.user_edit.text().strip()
            and self.pass_edit.text()
        ):
            self._auto_checked = True
            self._run_check()

    def _on_host_changed(self, text: str) -> None:
        creds = _get_saved_host_creds(_load_wizard_config(), text)
        if creds:
            if creds.get("pi_user"):
                self.user_edit.setText(str(creds["pi_user"]))
            if creds.get("pi_pass"):
                self.pass_edit.setText(str(creds["pi_pass"]))
            self.remember_ssh_cb.setChecked(True)
        self._invalidate()

    def _on_target_changed(self) -> None:
        self.ssh_box.setEnabled(self.rb_pi.isChecked())
        self._invalidate()

    def _invalidate(self) -> None:
        self._preflight = None
        self.status_label.setStyleSheet("color: #94A3B8;")
        self.completeChanged.emit()

    def _run_check(self) -> None:
        target = "pi" if self.rb_pi.isChecked() else "windows"
        host = self.host_edit.text().strip()
        user = self.user_edit.text().strip()
        pw = self.pass_edit.text()
        if target == "pi" and (not host or not user):
            self.status_label.setStyleSheet("color: #F59E0B;")
            self.status_label.setText("Enter both Pi IP/Hostname and SSH Username first.")
            return

        self.check_btn.setEnabled(False)
        self.status_label.setStyleSheet("color: #93C5FD;")
        self.status_label.setText("Checking GivEnergy installation...")

        self._worker = PreflightWorker(target, host, user, pw)
        self._worker.finished_result.connect(self._on_check_done)
        self._worker.start()

    def _on_check_done(self, res: deploy_plugin.PreflightResult) -> None:
        self.check_btn.setEnabled(True)
        self._preflight = res
        if res.ok:
            if self.rb_pi.isChecked():
                _save_wizard_config(
                    host=self.host_edit.text().strip(),
                    user=self.user_edit.text().strip(),
                    password=self.pass_edit.text(),
                    remember_ssh=self.remember_ssh_cb.isChecked(),
                )
            self.status_label.setStyleSheet("color: #10B981; font-weight: 600;")
        else:
            self.status_label.setStyleSheet("color: #EF4444; font-weight: 600;")
        self.status_label.setText(res.message)
        self.completeChanged.emit()

    def isComplete(self) -> bool:
        return bool(self._preflight and self._preflight.ok)

    def nextId(self) -> int:
        return PAGE_PLUGINS

    def preflight(self) -> deploy_plugin.PreflightResult | None:
        return self._preflight


class PluginSelectPage(QWizardPage):
    def __init__(self) -> None:
        super().__init__()
        self.setTitle("Select Plugins to Install")
        self.setSubTitle(
            "Choose which plugins to install or update. Unchecked plugins are left untouched "
            "(unchecking does not uninstall existing plugins)."
        )

        layout = QVBoxLayout(self)

        sel_bar = QHBoxLayout()
        select_all_btn = QPushButton("Select All")
        select_none_btn = QPushButton("Select None")
        self.sel_count_label = QLabel("")
        self.sel_count_label.setStyleSheet("color: #94A3B8;")
        sel_bar.addWidget(select_all_btn)
        sel_bar.addWidget(select_none_btn)
        sel_bar.addStretch(1)
        sel_bar.addWidget(self.sel_count_label)
        layout.addLayout(sel_bar)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("QScrollArea { border: 1px solid #1F2A40; border-radius: 6px; background: #090D16; }")
        scroll_inner = QWidget()
        plugins_layout = QVBoxLayout(scroll_inner)
        plugins_layout.setContentsMargins(10, 10, 10, 10)

        self.plugin_checks: dict[str, QCheckBox] = {}
        for p in deploy_plugin.discover_local_plugins():
            enabled_in_manifest = p.get("enabled", True)
            suffix = "" if enabled_in_manifest else " [disabled in plugin.json]"
            cb = QCheckBox(f"{p['name']} (v{p['version']}){suffix}")
            cb.setToolTip(p["description"])
            cb.setChecked(enabled_in_manifest)
            cb.toggled.connect(self._on_selection_changed)
            self.plugin_checks[p["id"]] = cb
            plugins_layout.addWidget(cb)

            if p["description"]:
                desc = QLabel(p["description"])
                desc.setWordWrap(True)
                desc.setStyleSheet("color: #94A3B8; font-size: 12px; margin-left: 22px; margin-bottom: 8px;")
                plugins_layout.addWidget(desc)
        plugins_layout.addStretch(1)
        scroll.setWidget(scroll_inner)
        layout.addWidget(scroll, 1)

        select_all_btn.clicked.connect(lambda: self._set_all_plugins(True))
        select_none_btn.clicked.connect(lambda: self._set_all_plugins(False))
        self._on_selection_changed()

    def _set_all_plugins(self, checked: bool) -> None:
        for cb in self.plugin_checks.values():
            cb.setChecked(checked)

    def selected_ids(self) -> list[str]:
        return [pid for pid, cb in self.plugin_checks.items() if cb.isChecked()]

    def is_selected(self, plugin_id: str) -> bool:
        cb = self.plugin_checks.get(plugin_id)
        return bool(cb and cb.isChecked())

    def _on_selection_changed(self) -> None:
        selected_count = len(self.selected_ids())
        total_count = len(self.plugin_checks)
        if selected_count == 0:
            self.sel_count_label.setStyleSheet("color: #EF4444; font-weight: 600;")
            self.sel_count_label.setText("Select at least 1 plugin")
        else:
            self.sel_count_label.setStyleSheet("color: #94A3B8;")
            self.sel_count_label.setText(f"{selected_count}/{total_count} selected")
        self.completeChanged.emit()

    def isComplete(self) -> bool:
        return len(self.selected_ids()) > 0

    def nextId(self) -> int:
        if self.is_selected("tapo_plugs"):
            return PAGE_TAPO
        if self.is_selected("glowmarkt_gas"):
            return PAGE_GAS
        return PAGE_DEPLOY


class TapoConfigPage(QWizardPage):
    def __init__(self) -> None:
        super().__init__()
        self.setTitle("Tapo Smart Plugs Setup")
        self.setSubTitle("Configure Tapo Plug Monitoring sidecar and refresh interval.")

        layout = QVBoxLayout(self)
        saved_wiz = _load_wizard_config()

        self.cfg_box = QGroupBox("Tapo Plug Monitoring")
        cfg_layout = QVBoxLayout(self.cfg_box)

        self.rb_install_sidecar = QRadioButton(
            "Install && run Tapo Plug Monitoring on this Raspberry Pi (Recommended)"
        )
        self.rb_existing_sidecar = QRadioButton(
            "Connect to an existing Tapo Plug Monitoring server on the network"
        )
        self.rb_install_sidecar.setChecked(True)
        mode_grp = QButtonGroup(self)
        mode_grp.addButton(self.rb_install_sidecar)
        mode_grp.addButton(self.rb_existing_sidecar)
        cfg_layout.addWidget(self.rb_install_sidecar)

        self._tapo_check: deploy_plugin.TapoCheckResult | None = None
        self._tapo_worker: TapoCheckWorker | None = None

        self.sidecar_opts = QWidget()
        sidecar_opts_layout = QVBoxLayout(self.sidecar_opts)
        sidecar_opts_layout.setContentsMargins(22, 4, 0, 4)

        cred_form = QFormLayout()
        self.tapo_user_edit = QLineEdit()
        self.tapo_user_edit.setPlaceholderText("name@example.com")
        self.tapo_pass_edit = QLineEdit()
        self.tapo_pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.tapo_pass_edit.setPlaceholderText("Tapo account password")

        saved_wiz = _load_wizard_config()
        local_cfg = self._load_local_tapo_config()
        cached_u = ""
        cached_p = ""
        if saved_wiz.get("tapo_user") and saved_wiz.get("tapo_pass"):
            cached_u = str(saved_wiz["tapo_user"])
            cached_p = str(saved_wiz["tapo_pass"])
        elif local_cfg and local_cfg.get("username") and local_cfg.get("password"):
            cached_u = str(local_cfg.get("username") or "")
            cached_p = str(local_cfg.get("password") or "")
        self._cached_tapo_creds: tuple[str, str] | None = (
            (cached_u.strip(), cached_p) if (cached_u.strip() and cached_p) else None
        )
        if self._cached_tapo_creds:
            self.tapo_user_edit.setText(self._cached_tapo_creds[0])
            self.tapo_pass_edit.setText(self._cached_tapo_creds[1])

        self.remember_tapo_cb = QCheckBox("Remember Tapo credentials securely on this PC (Windows DPAPI encrypted)")
        self.remember_tapo_cb.setChecked(True)

        cred_form.addRow("Tapo Email / Username:", self.tapo_user_edit)
        cred_form.addRow("Tapo Password:", self.tapo_pass_edit)
        cred_form.addRow("", self.remember_tapo_cb)
        sidecar_opts_layout.addLayout(cred_form)

        verify_row = QHBoxLayout()
        self.verify_tapo_btn = QPushButton("Verify Tapo Credentials")
        self.verify_tapo_btn.setObjectName("primaryBtn")
        verify_row.addWidget(self.verify_tapo_btn)
        verify_row.addStretch(1)
        sidecar_opts_layout.addLayout(verify_row)

        self.tapo_status_label = QLabel(
            "Using cached Tapo credentials (click 'Verify Tapo Credentials' to re-check or discover plugs)."
            if self._cached_tapo_creds
            else "Enter your Tapo account credentials and click 'Verify Tapo Credentials'."
        )
        self.tapo_status_label.setWordWrap(True)
        self.tapo_status_label.setStyleSheet(
            "color: #10B981; font-size: 12px;" if self._cached_tapo_creds else "color: #94A3B8; font-size: 12px;"
        )
        sidecar_opts_layout.addWidget(self.tapo_status_label)
        cfg_layout.addWidget(self.sidecar_opts)

        self.tapo_user_edit.textChanged.connect(self._invalidate_tapo)
        self.tapo_pass_edit.textChanged.connect(self._invalidate_tapo)
        self.verify_tapo_btn.clicked.connect(self._run_tapo_check)

        cfg_layout.addWidget(self.rb_existing_sidecar)

        self.url_row_widget = QWidget()
        url_row = QHBoxLayout(self.url_row_widget)
        url_row.setContentsMargins(22, 2, 0, 4)
        self.tapo_url_edit = QLineEdit("http://127.0.0.1:8000")
        url_row.addWidget(QLabel("Tapo Monitor URL:"))
        url_row.addWidget(self.tapo_url_edit, 1)
        cfg_layout.addWidget(self.url_row_widget)

        poll_row = QHBoxLayout()
        self.poll_spin = QSpinBox()
        self.poll_spin.setRange(2, 120)
        self.poll_spin.setValue(5)
        poll_row.addWidget(QLabel("Refresh Interval (seconds):"))
        poll_row.addWidget(self.poll_spin)
        poll_row.addStretch(1)
        cfg_layout.addLayout(poll_row)

        layout.addWidget(self.cfg_box)
        layout.addStretch(1)
        self.rb_install_sidecar.toggled.connect(self._on_mode_changed)

    def _load_local_tapo_config(self) -> dict[str, Any] | None:
        candidates = [
            Path.cwd() / "tapo_config.json",
            Path.cwd().parent / "Tapo Plug Monitoring" / "tapo_config.json",
            Path(r"D:\Development\Tapo Plug Monitoring\tapo_config.json"),
        ]
        for c in candidates:
            if c.is_file():
                try:
                    data = json.loads(c.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        return data
                except Exception:
                    pass
        return None

    def _has_matching_cached_tapo(self) -> bool:
        if not self._cached_tapo_creds:
            return False
        return (
            self.tapo_user_edit.text().strip() == self._cached_tapo_creds[0]
            and self.tapo_pass_edit.text() == self._cached_tapo_creds[1]
        )

    def _invalidate_tapo(self) -> None:
        self._tapo_check = None
        if self._has_matching_cached_tapo():
            self.tapo_status_label.setStyleSheet("color: #10B981; font-size: 12px;")
            self.tapo_status_label.setText(
                "Using cached Tapo credentials (click 'Verify Tapo Credentials' to re-check or discover plugs)."
            )
        else:
            self.tapo_status_label.setStyleSheet("color: #94A3B8; font-size: 12px;")
            self.tapo_status_label.setText(
                "Enter your Tapo account credentials and click 'Verify Tapo Credentials'."
            )
        self.completeChanged.emit()

    def _run_tapo_check(self) -> None:
        user = self.tapo_user_edit.text().strip()
        pw = self.tapo_pass_edit.text()
        if not user or not pw:
            self.tapo_status_label.setStyleSheet("color: #F59E0B; font-size: 12px;")
            self.tapo_status_label.setText("Enter both Tapo Email / Username and Password first.")
            return

        self.verify_tapo_btn.setEnabled(False)
        self.tapo_status_label.setStyleSheet("color: #93C5FD; font-size: 12px;")
        self.tapo_status_label.setText("Checking Tapo credentials & scanning for plugs...")

        self._tapo_worker = TapoCheckWorker(user, pw)
        self._tapo_worker.finished_result.connect(self._on_tapo_check_done)
        self._tapo_worker.start()

    def _on_tapo_check_done(self, res: deploy_plugin.TapoCheckResult) -> None:
        self.verify_tapo_btn.setEnabled(True)
        self._tapo_check = res
        if res.ok:
            _save_wizard_config(
                tapo_user=self.tapo_user_edit.text().strip(),
                tapo_pass=self.tapo_pass_edit.text(),
                remember_tapo=self.remember_tapo_cb.isChecked(),
            )
        if res.ok and res.authenticated:
            self.tapo_status_label.setStyleSheet("color: #10B981; font-weight: 600; font-size: 12px;")
        elif res.ok:
            self.tapo_status_label.setStyleSheet("color: #F59E0B; font-weight: 600; font-size: 12px;")
        else:
            self.tapo_status_label.setStyleSheet("color: #EF4444; font-weight: 600; font-size: 12px;")
        self.tapo_status_label.setText(res.message)
        self.completeChanged.emit()

    def _is_pi_target(self) -> bool:
        target_page = self.wizard().page(PAGE_TARGET)
        return isinstance(target_page, TargetCheckPage) and target_page.rb_pi.isChecked()

    def _on_mode_changed(self) -> None:
        is_pi = self._is_pi_target()
        self.rb_install_sidecar.setEnabled(is_pi)
        if not is_pi and self.rb_install_sidecar.isChecked():
            self.rb_existing_sidecar.setChecked(True)

        install_on_pi = is_pi and self.rb_install_sidecar.isChecked()
        self.sidecar_opts.setVisible(install_on_pi)
        self.url_row_widget.setVisible(not install_on_pi)
        self.completeChanged.emit()

    def isComplete(self) -> bool:
        install_on_pi = self._is_pi_target() and self.rb_install_sidecar.isChecked()
        if install_on_pi:
            return bool((self._tapo_check and self._tapo_check.ok) or self._has_matching_cached_tapo())
        return True

    def initializePage(self) -> None:
        self._on_mode_changed()

    def nextId(self) -> int:
        plugins_page = self.wizard().page(PAGE_PLUGINS)
        if isinstance(plugins_page, PluginSelectPage) and plugins_page.is_selected("glowmarkt_gas"):
            return PAGE_GAS
        return PAGE_DEPLOY


class GasConfigPage(QWizardPage):
    def __init__(self) -> None:
        super().__init__()
        self.setTitle("Gas Monitor (Glowmarkt / Bright) Setup")
        self.setSubTitle("Enter your Bright app credentials and Gas tariff rates.")

        layout = QVBoxLayout(self)
        saved_wiz = _load_wizard_config()

        self.gas_box = QGroupBox("Glowmarkt (Bright) Account & Gas Tariff")
        gas_layout = QVBoxLayout(self.gas_box)
        self._gas_check: deploy_plugin.GlowmarktCheckResult | None = None
        self._gas_worker: GlowmarktCheckWorker | None = None

        gas_form = QFormLayout()
        self.gas_user_edit = QLineEdit()
        self.gas_user_edit.setPlaceholderText("bright_email@example.com")
        self.gas_pass_edit = QLineEdit()
        self.gas_pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.gas_pass_edit.setPlaceholderText("Bright app password")

        self._cached_gas_creds: tuple[str, str] | None = (
            (str(saved_wiz["gas_user"]), str(saved_wiz["gas_pass"]))
            if saved_wiz.get("gas_user") and saved_wiz.get("gas_pass")
            else None
        )
        if self._cached_gas_creds:
            self.gas_user_edit.setText(self._cached_gas_creds[0])
            self.gas_pass_edit.setText(self._cached_gas_creds[1])

        self.remember_gas_cb = QCheckBox("Remember Bright credentials securely on this PC (Windows DPAPI encrypted)")
        self.remember_gas_cb.setChecked(True)

        self.gas_rate_spin = QDoubleSpinBox()
        self.gas_rate_spin.setRange(0.0, 500.0)
        self.gas_rate_spin.setDecimals(4)
        self.gas_rate_spin.setSingleStep(0.01)
        self.gas_rate_spin.setSuffix(" p/kWh")
        self.gas_rate_spin.setToolTip("Enter in pence/kWh (e.g. £0.0888/kWh = 8.88 p/kWh)")
        self.gas_rate_spin.setValue(float(saved_wiz.get("gas_rate", 6.24)))

        self.gas_sc_spin = QDoubleSpinBox()
        self.gas_sc_spin.setRange(0.0, 500.0)
        self.gas_sc_spin.setDecimals(4)
        self.gas_sc_spin.setSingleStep(0.01)
        self.gas_sc_spin.setSuffix(" p/day")
        self.gas_sc_spin.setToolTip("Enter in pence/day (e.g. £0.1510/day = 15.10 p/day)")
        self.gas_sc_spin.setValue(float(saved_wiz.get("gas_sc", 31.65)))

        self.gas_int_spin = QSpinBox()
        self.gas_int_spin.setRange(15, 1440)
        self.gas_int_spin.setSuffix(" min")
        self.gas_int_spin.setValue(int(saved_wiz.get("gas_sync_min", 60)))

        gas_form.addRow("Bright Email / Username:", self.gas_user_edit)
        gas_form.addRow("Bright Password:", self.gas_pass_edit)
        gas_form.addRow("", self.remember_gas_cb)

        tariff_row = QHBoxLayout()
        tariff_row.addWidget(QLabel("Unit Rate:"))
        tariff_row.addWidget(self.gas_rate_spin)
        tariff_row.addSpacing(10)
        tariff_row.addWidget(QLabel("Standing:"))
        tariff_row.addWidget(self.gas_sc_spin)
        tariff_row.addSpacing(10)
        tariff_row.addWidget(QLabel("Sync:"))
        tariff_row.addWidget(self.gas_int_spin)
        tariff_row.addStretch(1)
        gas_form.addRow("Gas Tariff & Sync:", tariff_row)
        gas_layout.addLayout(gas_form)

        gas_verify_row = QHBoxLayout()
        self.verify_gas_btn = QPushButton("Verify Bright Credentials")
        self.verify_gas_btn.setObjectName("primaryBtn")
        gas_verify_row.addWidget(self.verify_gas_btn)
        gas_verify_row.addStretch(1)
        gas_layout.addLayout(gas_verify_row)

        self.gas_status_label = QLabel(
            "Using cached Bright credentials (click 'Verify Bright Credentials' to re-check)."
            if self._cached_gas_creds
            else "Enter your Bright app credentials and click 'Verify Bright Credentials', then enter your Gas tariff above."
        )
        self.gas_status_label.setWordWrap(True)
        self.gas_status_label.setStyleSheet(
            "color: #10B981; font-size: 12px;" if self._cached_gas_creds else "color: #94A3B8; font-size: 12px;"
        )
        gas_layout.addWidget(self.gas_status_label)

        self.gas_user_edit.textChanged.connect(self._invalidate_gas)
        self.gas_pass_edit.textChanged.connect(self._invalidate_gas)
        self.verify_gas_btn.clicked.connect(self._run_gas_check)

        layout.addWidget(self.gas_box)
        layout.addStretch(1)

    def _has_matching_cached_gas(self) -> bool:
        if not self._cached_gas_creds:
            return False
        return (
            self.gas_user_edit.text().strip() == self._cached_gas_creds[0]
            and self.gas_pass_edit.text() == self._cached_gas_creds[1]
        )

    def _invalidate_gas(self) -> None:
        self._gas_check = None
        if self._has_matching_cached_gas():
            self.gas_status_label.setStyleSheet("color: #10B981; font-size: 12px;")
            self.gas_status_label.setText(
                "Using cached Bright credentials (click 'Verify Bright Credentials' to re-check)."
            )
        else:
            self.gas_status_label.setStyleSheet("color: #94A3B8; font-size: 12px;")
            self.gas_status_label.setText(
                "Enter your Bright app credentials and click 'Verify Bright Credentials', then enter your Gas tariff above."
            )
        self.completeChanged.emit()

    def _run_gas_check(self) -> None:
        user = self.gas_user_edit.text().strip()
        pw = self.gas_pass_edit.text()
        if not user or not pw:
            self.gas_status_label.setStyleSheet("color: #F59E0B; font-size: 12px;")
            self.gas_status_label.setText("Enter both Bright Email / Username and Password first.")
            return

        self.verify_gas_btn.setEnabled(False)
        self.gas_status_label.setStyleSheet("color: #93C5FD; font-size: 12px;")
        self.gas_status_label.setText("Checking Bright credentials & discovering gas meter...")

        self._gas_worker = GlowmarktCheckWorker(user, pw)
        self._gas_worker.finished_result.connect(self._on_gas_check_done)
        self._gas_worker.start()

    def _on_gas_check_done(self, res: deploy_plugin.GlowmarktCheckResult) -> None:
        self.verify_gas_btn.setEnabled(True)
        self._gas_check = res
        if res.ok:
            _save_wizard_config(
                gas_user=self.gas_user_edit.text().strip(),
                gas_pass=self.gas_pass_edit.text(),
                gas_rate=self.gas_rate_spin.value(),
                gas_sc=self.gas_sc_spin.value(),
                gas_sync_min=self.gas_int_spin.value(),
                remember_gas=self.remember_gas_cb.isChecked(),
            )
            self.gas_status_label.setStyleSheet("color: #10B981; font-weight: 600; font-size: 12px;")
        else:
            self.gas_status_label.setStyleSheet("color: #EF4444; font-weight: 600; font-size: 12px;")
        self.gas_status_label.setText(res.message)
        self.completeChanged.emit()

    def isComplete(self) -> bool:
        return bool((self._gas_check and self._gas_check.ok) or self._has_matching_cached_gas())

    def nextId(self) -> int:
        return PAGE_DEPLOY


class DeployPage(QWizardPage):
    def __init__(self) -> None:
        super().__init__()
        self.setTitle("Deploying & Verifying")
        self.setSubTitle("Installing selected plugins and additions onto the target device.")
        self._done = False
        self._api_url = ""
        self._worker: DeployWorker | None = None

        layout = QVBoxLayout(self)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        layout.addWidget(self.progress)

        self.log_view = QTextEdit()
        self.log_view.setReadOnly(True)
        layout.addWidget(self.log_view, 1)

        btn_row = QHBoxLayout()
        self.open_btn = QPushButton("Open GivEnergy Dashboard")
        self.open_btn.setObjectName("primaryBtn")
        self.open_btn.setEnabled(False)
        self.open_btn.clicked.connect(self._open_dashboard)
        btn_row.addStretch(1)
        btn_row.addWidget(self.open_btn)
        layout.addLayout(btn_row)

    def initializePage(self) -> None:
        self._done = False
        self.open_btn.setEnabled(False)
        self.log_view.clear()
        self.progress.setRange(0, 0)

        p0 = self.wizard().page(PAGE_TARGET)
        p_sel = self.wizard().page(PAGE_PLUGINS)
        p_tapo = self.wizard().page(PAGE_TAPO)
        p_gas = self.wizard().page(PAGE_GAS)
        assert isinstance(p0, TargetCheckPage)
        assert isinstance(p_sel, PluginSelectPage)
        assert isinstance(p_tapo, TapoConfigPage)
        assert isinstance(p_gas, GasConfigPage)

        pre = p0.preflight()
        self._api_url = pre.api_url if pre else "http://127.0.0.1"
        selected_ids = p_sel.selected_ids()

        install_sidecar = (
            p0.rb_pi.isChecked()
            and ("tapo_plugs" in selected_ids)
            and p_tapo.rb_install_sidecar.isChecked()
        )
        tapo_url = None if install_sidecar else p_tapo.tapo_url_edit.text().strip()
        discovered = p_tapo._tapo_check.discovered_devices if p_tapo._tapo_check else []

        gas_config: dict[str, Any] | None = None
        if "glowmarkt_gas" in selected_ids:
            gas_config = {
                "username": p_gas.gas_user_edit.text().strip(),
                "password": p_gas.gas_pass_edit.text(),
                "unit_rate_p": p_gas.gas_rate_spin.value(),
                "standing_charge_p": p_gas.gas_sc_spin.value(),
                "sync_interval_min": p_gas.gas_int_spin.value(),
                "resource_id": p_gas._gas_check.resource_id if p_gas._gas_check else "",
                "cost_resource_id": p_gas._gas_check.cost_resource_id if p_gas._gas_check else "",
            }
            _save_wizard_config(
                gas_user=gas_config["username"],
                gas_pass=gas_config["password"],
                gas_rate=gas_config["unit_rate_p"],
                gas_sc=gas_config["standing_charge_p"],
                gas_sync_min=gas_config["sync_interval_min"],
                remember_gas=p_gas.remember_gas_cb.isChecked(),
            )

        params = {
            "target": "pi" if p0.rb_pi.isChecked() else "windows",
            "host": p0.host_edit.text().strip(),
            "user": p0.user_edit.text().strip(),
            "password": p0.pass_edit.text(),
            "plugin_ids": selected_ids,
            "tapo_url": tapo_url,
            "poll_interval_s": p_tapo.poll_spin.value(),
            "install_sidecar": install_sidecar,
            "sidecar_dir": str(deploy_plugin.DEFAULT_TAPO_MONITOR_DIR),
            "copy_tapo_config": False,
            "tapo_username": p_tapo.tapo_user_edit.text().strip(),
            "tapo_password": p_tapo.tapo_pass_edit.text(),
            "discovered_devices": discovered,
            "tapo_bind_host": "0.0.0.0",
            "tapo_port": None,
            "gas_config": gas_config,
        }

        self._worker = DeployWorker(params)
        self._worker.log_line.connect(self.log_view.append)
        self._worker.finished_code.connect(self._on_finished)
        self._worker.start()

    def _on_finished(self, rc: int) -> None:
        self.progress.setRange(0, 1)
        self.progress.setValue(1)
        self._done = True
        if rc == 0:
            self.open_btn.setEnabled(True)
        else:
            self.log_view.append("\n[FAILED] Deployment exited with errors.")
        self.completeChanged.emit()

    def _open_dashboard(self) -> None:
        if self._api_url:
            QDesktopServices.openUrl(QUrl(self._api_url))

    def isComplete(self) -> bool:
        return self._done

    def nextId(self) -> int:
        return -1


def main() -> int:
    app = QApplication(sys.argv)
    app.setStyleSheet(WIZARD_STYLESHEET)

    wiz = QWizard()
    wiz.setWizardStyle(QWizard.WizardStyle.ClassicStyle)
    wiz.setOption(QWizard.WizardOption.NoBackButtonOnStartPage, True)
    for btn in wiz.findChildren(QAbstractButton):
        if not isinstance(btn, QPushButton):
            btn.hide()
            btn.setFixedSize(0, 0)
    wiz.setWindowTitle(f"GivEnergy Plugins — Deployment Wizard v{__version__}")
    icon_path = deploy_plugin.LOCAL_ROOT / "installer_icon.ico"
    if icon_path.is_file():
        wiz.setWindowIcon(QIcon(str(icon_path)))
    wiz.setPage(PAGE_TARGET, TargetCheckPage())
    wiz.setPage(PAGE_PLUGINS, PluginSelectPage())
    wiz.setPage(PAGE_TAPO, TapoConfigPage())
    wiz.setPage(PAGE_GAS, GasConfigPage())
    wiz.setPage(PAGE_DEPLOY, DeployPage())

    # Compute a uniform initial/minimum window size from ALL pages (irrespective of selection)
    # so QWizard never resizes dynamically when stepping into wider plugin pages.
    max_w = 780
    max_h = 560
    for pid in wiz.pageIds():
        pg = wiz.page(pid)
        if pg is not None:
            pg.ensurePolished()
            hint = pg.sizeHint().expandedTo(pg.minimumSizeHint())
            max_w = max(max_w, hint.width() + 64)
            max_h = max(max_h, hint.height() + 160)
    wiz.setMinimumSize(max_w, max_h)
    wiz.resize(max_w, max_h)
    wiz.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
