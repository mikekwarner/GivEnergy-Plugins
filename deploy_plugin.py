"""Plugin & Sidecar Deployment Engine for GivEnergy Local Control (Raspberry Pi & Local Windows)."""

from __future__ import annotations

__version__ = "1.1.0"

import argparse
import asyncio
import getpass
import ipaddress
import json
import os
import posixpath
import re
import shlex
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

try:
    import paramiko
except ImportError:  # pragma: no cover - handled at runtime if paramiko is missing
    paramiko = None  # type: ignore[assignment]

LOCAL_ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))


def _resolve_default_tapo_dir() -> Path:
    bundled = LOCAL_ROOT / "tapo_plug_monitoring"
    if bundled.is_dir():
        return bundled
    sibling = Path(__file__).resolve().parent.parent / "Tapo Plug Monitoring"
    if sibling.is_dir():
        return sibling
    return Path.cwd().parent / "Tapo Plug Monitoring"


DEFAULT_TAPO_MONITOR_DIR = _resolve_default_tapo_dir()
DEFAULT_PI_GIVENERGY_ROOT = "/opt/givenergy-web"
DEFAULT_PI_TAPO_ROOT = "/opt/tapo-plug-monitoring"
GIVENERGY_SERVICE_NAME = "givenergy-web.service"
TAPO_SERVICE_NAME = "tapo-plug-monitoring.service"
WIN_SERVICE_NAME = "GivEnergyLocalControl"

LogFn = Callable[[str], None]

TAPO_SYSTEMD_UNIT_TEMPLATE = """[Unit]
Description=Tapo Plug Monitoring & Control Sidecar
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User={user}
Group={user}
WorkingDirectory={tapo_root}
{env_block}ExecStart={tapo_root}/.venv/bin/uvicorn app.main:app --host {bind_host} --port {port} --no-access-log
Restart=always
RestartSec=5
TimeoutStopSec=15

[Install]
WantedBy=multi-user.target
"""


@dataclass
class PreflightResult:
    ok: bool
    target: str
    givenergy_installed: bool = False
    plugin_support: bool = False
    service_active: bool = False
    plugins_dir: str = ""
    api_url: str = ""
    recommended_tapo_port: int = 8000
    loaded_plugins: list[dict[str, Any]] = field(default_factory=list)
    message: str = ""


@dataclass
class TapoCheckResult:
    ok: bool
    authenticated: bool = False
    discovered_devices: list[dict[str, Any]] = field(default_factory=list)
    message: str = ""


@dataclass
class GlowmarktCheckResult:
    ok: bool
    authenticated: bool = False
    resource_id: str = ""
    cost_resource_id: str = ""
    unit_rate_p: float | None = None
    standing_charge_p: float | None = None
    message: str = ""


GLOWMARKT_API_BASE = "https://api.glowmarkt.com/api/v0-1"
GLOWMARKT_APP_ID = "b0f1b774-a586-4f72-9edd-27ead8aa7a8d"


def _glowmarkt_json(
    path: str,
    method: str = "GET",
    body: dict[str, Any] | None = None,
    token: str = "",
    timeout: float = 12.0,
) -> Any:
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "applicationId": GLOWMARKT_APP_ID,
    }
    if token:
        headers["token"] = token
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(f"{GLOWMARKT_API_BASE}{path}", data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def verify_glowmarkt_credentials(username: str, password: str) -> GlowmarktCheckResult:
    """Verify Bright (Glowmarkt) credentials, discover gas resource ID, and read tariff if present."""
    user = username.strip()
    if not user or not password:
        return GlowmarktCheckResult(ok=False, message="Enter both your Bright email/username and password.")
    try:
        auth = _glowmarkt_json("/auth", method="POST", body={"username": user, "password": password})
        if not isinstance(auth, dict) or not auth.get("valid") or not auth.get("token"):
            return GlowmarktCheckResult(ok=False, message="Glowmarkt authentication failed (invalid credentials).")
        token = str(auth["token"])
        ves = _glowmarkt_json("/virtualentity", token=token)
        gas_id = ""
        cost_id = ""
        for ve in ves if isinstance(ves, list) else []:
            ve_id = ve.get("veId") if isinstance(ve, dict) else None
            if not ve_id:
                continue
            res_raw = _glowmarkt_json(f"/virtualentity/{ve_id}/resources", token=token)
            res_list = res_raw if isinstance(res_raw, list) else (res_raw.get("resources", []) if isinstance(res_raw, dict) else [])
            for r in res_list:
                if not isinstance(r, dict):
                    continue
                cls = str(r.get("classifier") or "").lower()
                rid = str(r.get("resourceId") or "")
                if cls == "gas.consumption" and rid and not gas_id:
                    gas_id = rid
                elif cls in ("gas.consumption.cost", "gas.cost") and rid and not cost_id:
                    cost_id = rid
            if gas_id:
                break

        if not gas_id:
            return GlowmarktCheckResult(
                ok=False,
                authenticated=True,
                message="Authenticated, but no gas.consumption meter resource was found on this Bright account.",
            )

        unit_rate_p: float | None = None
        standing_p: float | None = None
        try:
            t_res = _glowmarkt_json(f"/resource/{cost_id or gas_id}/tariff", token=token)
            t_data = t_res.get("data", []) if isinstance(t_res, dict) else []
            for entry in t_data if isinstance(t_data, list) else [t_res]:
                if not isinstance(entry, dict):
                    continue
                cur = entry.get("currentRates") or entry
                if isinstance(cur, dict):
                    if isinstance(cur.get("rate"), (int, float)):
                        unit_rate_p = float(cur["rate"])
                    if isinstance(cur.get("standingCharge"), (int, float)):
                        standing_p = float(cur["standingCharge"])
        except Exception:
            pass

        return GlowmarktCheckResult(
            ok=True,
            authenticated=True,
            resource_id=gas_id,
            cost_resource_id=cost_id,
            unit_rate_p=unit_rate_p,
            standing_charge_p=standing_p,
            message=f"Connected! Discovered gas meter ({gas_id[:8]}…).",
        )
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            return GlowmarktCheckResult(ok=False, message="Bright login failed: invalid email or password.")
        return GlowmarktCheckResult(ok=False, message=f"Glowmarkt API error (HTTP {exc.code}): {exc.reason}")
    except Exception as exc:
        return GlowmarktCheckResult(ok=False, message=f"Glowmarkt verification failed: {exc}")


def _detect_local_broadcast() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            local_ip = sock.getsockname()[0]
        net = ipaddress.IPv4Network(f"{local_ip}/24", strict=False)
        return str(net.broadcast_address)
    except OSError:
        return "255.255.255.255"


def _verify_tapo_via_module(username: str, password: str, target: str, timeout_s: int) -> dict[str, Any]:
    import tapo  # type: ignore[import-not-found]

    async def _run() -> dict[str, Any]:
        client = tapo.ApiClient(username, password, timeout_s=6)
        discovery = await client.discover_devices(target, timeout_s=timeout_s)
        devices: list[dict[str, Any]] = []
        seen: set[str] = set()
        auth_error: str | None = None
        async for maybe_res in discovery:
            try:
                res = maybe_res.get()
            except Exception as exc:
                msg = str(exc)
                if "Invalid" in msg or "403" in msg or "SessionTimeout" in msg or "Unauthorized" in msg:
                    auth_error = msg
                continue
            if isinstance(res, (tapo.DiscoveryResult.Plug, tapo.DiscoveryResult.PlugEnergyMonitoring)):
                ip = res.address[0]
                dev_id = res.device_id or ip
                if dev_id in seen:
                    continue
                seen.add(dev_id)
                is_energy = isinstance(res, tapo.DiscoveryResult.PlugEnergyMonitoring)
                try:
                    await res.handler.get_device_info()
                except Exception as exc:
                    return {"ok": False, "authenticated": False, "devices": [], "error": f"Authentication failed at {ip}: {exc}"}
                devices.append(
                    {
                        "id": dev_id,
                        "ip": ip,
                        "name": res.nickname or ip,
                        "model": res.model or "",
                        "device_type": "PlugEnergyMonitoring" if is_energy else "Plug",
                    }
                )
        if not devices and auth_error:
            return {"ok": False, "authenticated": False, "devices": [], "error": auth_error}
        return {"ok": True, "authenticated": bool(devices), "devices": devices, "error": None}

    return asyncio.run(_run())


def verify_tapo_credentials(
    username: str,
    password: str,
    broadcast_ip: str | None = None,
    timeout_s: int = 4,
) -> TapoCheckResult:
    """Verify Tapo username & password against plugs on the LAN (or via Tapo Plug Monitoring venv)."""
    user = username.strip()
    if not user or not password:
        return TapoCheckResult(ok=False, message="Enter both your Tapo email/username and password.")

    target = (broadcast_ip or "").strip() or _detect_local_broadcast()

    try:
        import tapo as _tapo  # noqa: F401
        raw = _verify_tapo_via_module(user, password, target, timeout_s)
    except ImportError:
        tapo_venv_py = Path(r"D:\Development\Tapo Plug Monitoring\.venv\Scripts\python.exe")
        if not tapo_venv_py.is_file():
            return TapoCheckResult(
                ok=True,
                authenticated=False,
                message="Credentials saved (live LAN check skipped because the 'tapo' library is not bundled locally).",
            )
        script = (
            "import asyncio, json, sys, tapo\n"
            "async def main():\n"
            "    u, p, t, to = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])\n"
            "    c = tapo.ApiClient(u, p, timeout_s=6)\n"
            "    d = await c.discover_devices(t, timeout_s=to)\n"
            "    devs = []; seen = set(); auth_err = None\n"
            "    async for m in d:\n"
            "        try:\n"
            "            r = m.get()\n"
            "        except Exception as e:\n"
            "            auth_err = str(e); continue\n"
            "        if isinstance(r, (tapo.DiscoveryResult.Plug, tapo.DiscoveryResult.PlugEnergyMonitoring)):\n"
            "            ip = r.address[0]; did = r.device_id or ip\n"
            "            if did in seen: continue\n"
            "            seen.add(did)\n"
            "            try:\n"
            "                await r.handler.get_device_info()\n"
            "            except Exception as e:\n"
            "                print(json.dumps({'ok': False, 'authenticated': False, 'devices': [], 'error': f'Authentication failed at {ip}: {e}'})); return\n"
            "            devs.append({'id': did, 'ip': ip, 'name': r.nickname or ip, 'model': r.model or '', 'device_type': 'PlugEnergyMonitoring' if isinstance(r, tapo.DiscoveryResult.PlugEnergyMonitoring) else 'Plug'})\n"
            "    if not devs and auth_err:\n"
            "        print(json.dumps({'ok': False, 'authenticated': False, 'devices': [], 'error': auth_err})); return\n"
            "    print(json.dumps({'ok': True, 'authenticated': bool(devs), 'devices': devs, 'error': None}))\n"
            "asyncio.run(main())\n"
        )
        proc = subprocess.run(
            [str(tapo_venv_py), "-c", script, user, password, target, str(timeout_s)],
            capture_output=True,
            text=True,
            timeout=timeout_s + 12,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return TapoCheckResult(
                ok=False,
                message=f"Tapo credential check failed: {(proc.stderr or proc.stdout).strip()}",
            )
        raw = json.loads(proc.stdout.strip().splitlines()[-1])
    except Exception as exc:
        return TapoCheckResult(ok=False, message=f"Tapo credential check failed: {exc}")

    if not raw.get("ok"):
        return TapoCheckResult(
            ok=False,
            authenticated=False,
            message=raw.get("error") or "Tapo authentication failed. Check your email and password.",
        )

    devices = raw.get("devices") or []
    if devices:
        names = ", ".join(d.get("name") or d.get("ip") for d in devices[:5])
        extra = f" (+{len(devices) - 5} more)" if len(devices) > 5 else ""
        return TapoCheckResult(
            ok=True,
            authenticated=True,
            discovered_devices=devices,
            message=f"Verified! Authenticated with {len(devices)} Tapo plug(s): {names}{extra}.",
        )
    return TapoCheckResult(
        ok=True,
        authenticated=False,
        discovered_devices=[],
        message=(
            f"No Tapo plugs responded on {target}. You can still deploy and discover plugs "
            "from the Tapo Monitor UI after installation."
        ),
    )


def discover_local_plugins(plugins_root: Path = LOCAL_ROOT) -> list[dict[str, Any]]:
    """Discover valid plugins in the local GivEnergy Plugins repository."""
    found: list[dict[str, Any]] = []
    for entry in sorted(plugins_root.iterdir()):
        if not entry.is_dir() or entry.name.startswith((".", "_")):
            continue
        manifest_path = entry / "plugin.json"
        if not manifest_path.is_file():
            continue
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(manifest, dict):
            continue
        found.append(
            {
                "id": str(manifest.get("id") or entry.name),
                "name": str(manifest.get("name") or entry.name),
                "version": str(manifest.get("version") or "1.0.0"),
                "description": str(manifest.get("description") or ""),
                "enabled": bool(manifest.get("enabled", True)),
                "path": entry,
            }
        )
    return found


def collect_plugin_files(plugin_dir: Path) -> list[tuple[Path, str]]:
    """Collect deployable files for a plugin (excluding __pycache__, *.pyc, and local config.json)."""
    items: list[tuple[Path, str]] = []
    for path in sorted(plugin_dir.rglob("*")):
        if not path.is_file():
            continue
        if "__pycache__" in path.parts or path.suffix in (".pyc", ".pyo"):
            continue
        if path.name == "config.json":
            continue
        rel = path.relative_to(plugin_dir).as_posix()
        items.append((path, rel))
    return items


def collect_tapo_monitor_files(tapo_dir: Path) -> list[tuple[Path, str]]:
    """Collect application files from Tapo Plug Monitoring (app/, static/, requirements.txt, run.py)."""
    items: list[tuple[Path, str]] = []
    for sub in ("app", "static"):
        sub_dir = tapo_dir / sub
        if not sub_dir.is_dir():
            continue
        for path in sorted(sub_dir.rglob("*")):
            if not path.is_file():
                continue
            if "__pycache__" in path.parts or path.suffix in (".pyc", ".pyo"):
                continue
            items.append((path, path.relative_to(tapo_dir).as_posix()))

    for filename in ("requirements.txt", "run.py"):
        fp = tapo_dir / filename
        if fp.is_file():
            items.append((fp, filename))
    return items


def build_tapo_systemd_unit(
    user: str,
    tapo_root: str = DEFAULT_PI_TAPO_ROOT,
    bind_host: str = "0.0.0.0",
    port: int = 8000,
    data_dir: str = "",
) -> str:
    """Render the systemd unit file for Tapo Plug Monitoring."""
    env_block = ""
    if data_dir.strip():
        dd = data_dir.strip().rstrip("/")
        env_block = (
            f'Environment="TAPO_CONFIG_PATH={dd}/tapo_config.json"\n'
            f'Environment="TAPO_HISTORY_DB_PATH={dd}/tapo_history.db"\n'
        )
    return TAPO_SYSTEMD_UNIT_TEMPLATE.format(
        user=user,
        tapo_root=tapo_root.rstrip("/"),
        env_block=env_block,
        bind_host=bind_host,
        port=int(port),
    )


def _require_paramiko() -> Any:
    if paramiko is None:
        raise RuntimeError(
            "paramiko is required for Raspberry Pi SSH deployment. "
            "Install it with: pip install paramiko"
        )
    return paramiko


def run_remote(
    ssh: Any, cmd: str, sudo: bool = False, password: str = ""
) -> tuple[int, str, str]:
    """Execute a command on the remote host via SSH."""
    if sudo:
        escaped = cmd.replace("'", "'\"'\"'")
        full_cmd = f"sudo -S -p '' bash -c '{escaped}'"
        stdin, stdout, stderr = ssh.exec_command(full_cmd)
        stdin.write(password + "\n")
        stdin.flush()
    else:
        stdin, stdout, stderr = ssh.exec_command(cmd)
    rc = stdout.channel.recv_exit_status()
    out = stdout.read().decode("utf-8", errors="replace").strip()
    err = stderr.read().decode("utf-8", errors="replace").strip()
    return rc, out, err


def sftp_mkdir_p(sftp: Any, remote_dir: str) -> None:
    """Recursively create remote directories via SFTP."""
    parts = remote_dir.strip("/").split("/")
    cur = ""
    for part in parts:
        if not part:
            continue
        cur = f"{cur}/{part}"
        try:
            sftp.stat(cur)
        except FileNotFoundError:
            sftp.mkdir(cur)


def _parse_pi_working_directory(unit_text: str) -> str | None:
    """Extract WorkingDirectory= from a systemd unit file, if present."""
    m_wd = re.search(r"^\s*WorkingDirectory\s*=\s*(.+)$", unit_text, re.MULTILINE)
    if not m_wd:
        return None
    wd = m_wd.group(1).strip().strip('"').strip("'").rstrip("/")
    return wd or None


def _parse_pi_service_details(unit_text: str, remote_root: str) -> tuple[str, int]:
    """Extract GIVENERGY_PLUGINS_DIR and listen port from givenergy-web.service."""
    plugins_dir = posixpath.join(remote_root.rstrip("/"), "data", "plugins")
    port = 80
    m_dir = re.search(r'GIVENERGY_PLUGINS_DIR=([^"\s]+)', unit_text)
    if m_dir:
        plugins_dir = m_dir.group(1).strip()
    m_port = re.search(r"--port\s+(\d+)", unit_text)
    if m_port:
        try:
            port = int(m_port.group(1))
        except ValueError:
            pass
    return plugins_dir, port


def _detect_tapo_port_pi(ssh: Any, preferred_port: int = 8000) -> int:
    """Detect existing tapo-plug-monitoring port or find the first free port in 8000..8010."""
    _, tapo_unit, _ = run_remote(
        ssh, f"cat /etc/systemd/system/{TAPO_SERVICE_NAME} 2>/dev/null || true"
    )
    m_port = re.search(r"--port\s+(\d+)", tapo_unit)
    if m_port:
        try:
            return int(m_port.group(1))
        except ValueError:
            pass

    _, port_out, _ = run_remote(
        ssh,
        "python3 -c \"import socket; "
        "ports=[p for p in range(8000,8011) if (lambda s: (s.connect_ex(('127.0.0.1',p))!=0, s.close())[0])(socket.socket())]; "
        "print(ports[0] if ports else 8000)\" 2>/dev/null || echo 8000",
    )
    try:
        return int((port_out or str(preferred_port)).strip().splitlines()[-1])
    except ValueError:
        return preferred_port


def check_givenergy_pi(
    host: str,
    user: str,
    password: str,
    remote_root: str = DEFAULT_PI_GIVENERGY_ROOT,
    timeout: float = 10.0,
) -> PreflightResult:
    """Verify via SSH that GivEnergy Local Control v3.0.0+ is installed on the Raspberry Pi."""
    pm = _require_paramiko()
    ssh = pm.SSHClient()
    ssh.set_missing_host_key_policy(pm.AutoAddPolicy())
    try:
        ssh.connect(host, username=user, password=password, timeout=timeout)
    except Exception as exc:
        return PreflightResult(
            ok=False,
            target=f"pi:{user}@{host}",
            message=f"SSH connection to {user}@{host} failed: {exc}",
        )

    try:
        effective_root = remote_root.rstrip("/") or DEFAULT_PI_GIVENERGY_ROOT
        unit_text: str | None = None
        rc, _, _ = run_remote(ssh, f"test -d '{effective_root}/givenergy_web'")
        if rc != 0:
            _, unit_text, _ = run_remote(
                ssh, f"cat /etc/systemd/system/{GIVENERGY_SERVICE_NAME} 2>/dev/null || true"
            )
            detected_root = _parse_pi_working_directory(unit_text)
            if detected_root and detected_root != effective_root:
                rc_det, _, _ = run_remote(ssh, f"test -d '{detected_root}/givenergy_web'")
                if rc_det == 0:
                    effective_root = detected_root
                    rc = 0

        if rc != 0:
            return PreflightResult(
                ok=False,
                target=f"pi:{user}@{host}",
                givenergy_installed=False,
                message=f"GivEnergy Local Control was not found at {effective_root}/givenergy_web.",
            )

        rc_plug, _, _ = run_remote(ssh, f"test -f '{effective_root}/givenergy_web/plugins.py'")
        if rc_plug != 0:
            return PreflightResult(
                ok=False,
                target=f"pi:{user}@{host}",
                givenergy_installed=True,
                plugin_support=False,
                message=(
                    f"GivEnergy is installed at {effective_root}, but plugins.py is missing. "
                    "Upgrade GivEnergy Local Control to v3.0.0+ first."
                ),
            )

        if unit_text is None:
            _, unit_text, _ = run_remote(
                ssh, f"cat /etc/systemd/system/{GIVENERGY_SERVICE_NAME} 2>/dev/null || true"
            )
        plugins_dir, port = _parse_pi_service_details(unit_text, effective_root)
        _, active_out, _ = run_remote(ssh, f"systemctl is-active {GIVENERGY_SERVICE_NAME} || true")
        service_active = active_out.strip() == "active"

        base_api = f"http://127.0.0.1:{port}" if port != 80 else "http://127.0.0.1"
        rc_api, api_out, _ = run_remote(ssh, f"curl -fsS --max-time 4 {base_api}/api/plugins")
        loaded_plugins: list[dict[str, Any]] = []
        if rc_api == 0 and api_out:
            try:
                parsed = json.loads(api_out)
                if isinstance(parsed, dict) and parsed.get("ok"):
                    if isinstance(parsed.get("plugins_dir"), str) and parsed["plugins_dir"]:
                        plugins_dir = parsed["plugins_dir"]
                    if isinstance(parsed.get("plugins"), list):
                        loaded_plugins = parsed["plugins"]
            except Exception:
                pass
        elif service_active:
            return PreflightResult(
                ok=False,
                target=f"pi:{user}@{host}",
                givenergy_installed=True,
                plugin_support=False,
                service_active=True,
                plugins_dir=plugins_dir,
                api_url=f"http://{host}" if port == 80 else f"http://{host}:{port}",
                message=(
                    f"GivEnergy service is active on {host}, but {base_api}/api/plugins did not respond. "
                    "Ensure GivEnergy Local Control v3.0.0+ is running."
                ),
            )

        tapo_port = _detect_tapo_port_pi(ssh)
        ext_url = f"http://{host}" if port == 80 else f"http://{host}:{port}"
        return PreflightResult(
            ok=True,
            target=f"pi:{user}@{host}",
            givenergy_installed=True,
            plugin_support=True,
            service_active=service_active,
            plugins_dir=plugins_dir,
            api_url=ext_url,
            recommended_tapo_port=tapo_port,
            loaded_plugins=loaded_plugins,
            message=(
                f"GivEnergy v3.0.0+ detected on {host} "
                f"(service: {'active' if service_active else 'inactive'}, plugins dir: {plugins_dir}, Tapo port: {tapo_port})."
            ),
        )
    finally:
        ssh.close()


def _http_get_json(url: str, timeout: float = 3.0) -> dict[str, Any] | None:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data if isinstance(data, dict) else None
    except Exception:
        return None


def check_givenergy_windows() -> PreflightResult:
    """Check whether GivEnergy Local Control is installed locally on Windows."""
    program_files_dir = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "GivEnergy Local Control"
    program_data_dir = Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "GivEnergyLocalControl"
    env_plugins_dir = os.environ.get("GIVENERGY_PLUGINS_DIR", "").strip()

    service_installed = False
    service_active = False
    if sys.platform == "win32":
        try:
            proc = subprocess.run(
                ["sc.exe", "query", WIN_SERVICE_NAME],
                capture_output=True,
                text=True,
                timeout=4,
            )
            if proc.returncode == 0:
                service_installed = True
                service_active = "RUNNING" in (proc.stdout or "").upper()
        except Exception:
            pass

    api_url = ""
    loaded_plugins: list[dict[str, Any]] = []
    api_plugins_dir = ""
    for candidate_url in ("http://127.0.0.1", "http://127.0.0.1:8080", "http://127.0.0.1:8000"):
        data = _http_get_json(f"{candidate_url}/api/plugins", timeout=1.5)
        if data and data.get("ok"):
            api_url = candidate_url
            if isinstance(data.get("plugins_dir"), str):
                api_plugins_dir = data["plugins_dir"]
            if isinstance(data.get("plugins"), list):
                loaded_plugins = data["plugins"]
            break

    plugins_dir = api_plugins_dir or env_plugins_dir or str(program_data_dir / "data" / "plugins")
    installed = service_installed or program_files_dir.is_dir() or program_data_dir.is_dir() or bool(api_url)
    if not installed:
        return PreflightResult(
            ok=False,
            target="windows:local",
            givenergy_installed=False,
            message="GivEnergy Local Control was not detected on this Windows machine.",
        )

    return PreflightResult(
        ok=True,
        target="windows:local",
        givenergy_installed=True,
        plugin_support=True,
        service_active=service_active or bool(api_url),
        plugins_dir=plugins_dir,
        api_url=api_url or "http://127.0.0.1",
        loaded_plugins=loaded_plugins,
        message=f"Local Windows GivEnergy detected (plugins dir: {plugins_dir}).",
    )


def _normalize_gas_config(gas_config: dict[str, Any]) -> dict[str, Any]:
    rate_p = max(0.0, float(gas_config.get("unit_rate_p", 6.24)))
    sc_p = max(0.0, float(gas_config.get("standing_charge_p", 31.65)))
    return {
        "username": str(gas_config.get("username") or "").strip(),
        "password": str(gas_config.get("password") or ""),
        "unit_rate_p": rate_p,
        "standing_charge_p": sc_p,
        "sync_interval_min": max(15, min(1440, int(gas_config.get("sync_interval_min", 60)))),
        "resource_id": str(gas_config.get("resource_id") or "").strip(),
        "cost_resource_id": str(gas_config.get("cost_resource_id") or "").strip(),
        "tariff_history": [
            {
                "id": "initial",
                "name": "Initial Gas Tariff",
                "effective_from": "2025-01-01",
                "unit_rate_p": rate_p,
                "standing_charge_p": sc_p,
            }
        ],
    }


def _merge_existing_gas_config(existing_raw: str | None, gas_config: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Merge installer gas_config into an existing config.json without overwriting existing tariffs.

    Returns (merged_dict, preserved_existing_tariff).
    """
    fresh = _normalize_gas_config(gas_config)
    if not existing_raw:
        return fresh, False
    try:
        existing = json.loads(existing_raw)
        if not isinstance(existing, dict):
            return fresh, False
    except Exception:
        return fresh, False

    merged = dict(existing)
    if fresh["username"]:
        if merged.get("username") and str(merged["username"]).strip() != fresh["username"]:
            merged["resource_id"] = fresh["resource_id"]
            merged["cost_resource_id"] = fresh["cost_resource_id"]
        merged["username"] = fresh["username"]
    if fresh["password"]:
        merged["password"] = fresh["password"]
    if not merged.get("resource_id") and fresh["resource_id"]:
        merged["resource_id"] = fresh["resource_id"]
    if not merged.get("cost_resource_id") and fresh["cost_resource_id"]:
        merged["cost_resource_id"] = fresh["cost_resource_id"]
    if "sync_interval_min" not in merged:
        merged["sync_interval_min"] = fresh["sync_interval_min"]

    has_existing_tariff = (
        isinstance(merged.get("unit_rate_p"), (int, float))
        or (isinstance(merged.get("tariff_history"), list) and len(merged["tariff_history"]) > 0)
    )
    if has_existing_tariff:
        return merged, True

    merged["unit_rate_p"] = fresh["unit_rate_p"]
    merged["standing_charge_p"] = fresh["standing_charge_p"]
    merged["tariff_history"] = fresh["tariff_history"]
    return merged, False


def deploy_to_pi(
    host: str,
    user: str,
    password: str,
    plugin_ids: list[str] | None = None,
    tapo_url: str | None = None,
    poll_interval_s: int = 5,
    install_tapo_monitor: bool = True,
    tapo_monitor_dir: Path = DEFAULT_TAPO_MONITOR_DIR,
    copy_tapo_config: bool = True,
    tapo_username: str = "",
    tapo_password: str = "",
    discovered_devices: list[dict[str, Any]] | None = None,
    tapo_bind_host: str = "0.0.0.0",
    tapo_port: int | None = None,
    remote_givenergy_root: str = DEFAULT_PI_GIVENERGY_ROOT,
    remote_tapo_root: str = DEFAULT_PI_TAPO_ROOT,
    gas_config: dict[str, Any] | None = None,
    log_cb: LogFn | None = None,
) -> int:
    """Verify GivEnergy on Pi, optionally install Tapo Plug Monitoring sidecar, install plugins, and verify."""
    log = log_cb or print
    selected = plugin_ids or ["tapo_plugs"]

    log(f"=== Step 1/4: Checking GivEnergy Local Control on {host} ===")
    pre = check_givenergy_pi(host, user, password, remote_root=remote_givenergy_root)
    log(f"  {pre.message}")
    if not pre.ok:
        return 1

    effective_port = tapo_port if tapo_port is not None else pre.recommended_tapo_port
    effective_tapo_url = (
        f"http://127.0.0.1:{effective_port}"
        if install_tapo_monitor and not tapo_url
        else (tapo_url or f"http://127.0.0.1:{effective_port}")
    )

    pm = _require_paramiko()
    ssh = pm.SSHClient()
    ssh.set_missing_host_key_policy(pm.AutoAddPolicy())
    ssh.connect(host, username=user, password=password, timeout=10.0)

    try:
        plugins_dir = pre.plugins_dir.rstrip("/")
        tapo_data_dir = posixpath.join(plugins_dir, "tapo_plugs")

        # Step 2: Optional Tapo Plug Monitoring sidecar installation
        if install_tapo_monitor:
            log(f"\n=== Step 2/4: Installing Tapo Plug Monitoring sidecar -> {remote_tapo_root} ===")
            if not tapo_monitor_dir.is_dir():
                log(f"  [ERROR] Tapo Plug Monitoring directory not found: {tapo_monitor_dir}")
                return 1

            tapo_files = collect_tapo_monitor_files(tapo_monitor_dir)
            if not tapo_files:
                log(f"  [ERROR] No deployable files found in {tapo_monitor_dir}")
                return 1

            rc, _, err = run_remote(
                ssh,
                f"systemctl stop {TAPO_SERVICE_NAME} 2>/dev/null || true; "
                f"mkdir -p '{remote_tapo_root}' '{tapo_data_dir}' && "
                f"chown -R {user}:{user} '{remote_tapo_root}' '{tapo_data_dir}'",
                sudo=True,
                password=password,
            )
            if rc != 0:
                log(f"  [ERROR] Failed to prepare {remote_tapo_root}: {err}")
                return 1

            # Migrate legacy tapo_history.db / tapo_config.json into data/plugins/tapo_plugs/
            migrate_py = (
                "import json, os, shutil, sqlite3\n"
                f"old_root = {remote_tapo_root!r}\n"
                f"new_dir = {tapo_data_dir!r}\n"
                "def _db_rows(p):\n"
                "    if not os.path.isfile(p): return -1\n"
                "    try:\n"
                "        c = sqlite3.connect(p)\n"
                "        r = c.execute('SELECT COUNT(*) FROM tapo_telemetry_1m').fetchone()[0]\n"
                "        c.close()\n"
                "        return int(r)\n"
                "    except Exception:\n"
                "        return 0\n"
                "def _cfg_info(p):\n"
                "    if not os.path.isfile(p): return ('', 0)\n"
                "    try:\n"
                "        d = json.loads(open(p, encoding='utf-8').read())\n"
                "        devs = d.get('devices') or []\n"
                "        return (str(d.get('username') or '').strip(), len(devs) if isinstance(devs, list) else 0)\n"
                "    except Exception:\n"
                "        return ('', 0)\n"
                "old_db = os.path.join(old_root, 'tapo_history.db')\n"
                "new_db = os.path.join(new_dir, 'tapo_history.db')\n"
                "old_rows = _db_rows(old_db)\n"
                "new_rows = _db_rows(new_db)\n"
                "if os.path.isfile(old_db) and (not os.path.exists(new_db) or old_rows > new_rows):\n"
                "    c = sqlite3.connect(old_db)\n"
                "    c.execute('PRAGMA wal_checkpoint(TRUNCATE)')\n"
                "    c.close()\n"
                "    for suf in ('-wal', '-shm'):\n"
                "        if os.path.exists(new_db + suf): os.remove(new_db + suf)\n"
                "    shutil.move(old_db, new_db)\n"
                "    for suf in ('-wal', '-shm'):\n"
                "        if os.path.exists(old_db + suf): os.remove(old_db + suf)\n"
                "    print(f'MIGRATED_DB:{old_rows}->{new_rows}')\n"
                "old_cfg = os.path.join(old_root, 'tapo_config.json')\n"
                "new_cfg = os.path.join(new_dir, 'tapo_config.json')\n"
                "old_u, old_n = _cfg_info(old_cfg)\n"
                "new_u, new_n = _cfg_info(new_cfg)\n"
                "if os.path.isfile(old_cfg) and (not os.path.exists(new_cfg) or (old_n > 0 and new_n == 0) or (old_u and not new_u)):\n"
                "    shutil.move(old_cfg, new_cfg)\n"
                "    print(f'MIGRATED_CFG:{old_n}->{new_n}')\n"
            )
            mig_rc, mig_out, mig_err = run_remote(ssh, f"python3 -c {shlex.quote(migrate_py)}")
            if mig_rc != 0:
                log(f"  [WARN] Legacy Tapo data migration failed (rc={mig_rc}): {mig_err or mig_out}")
            if "MIGRATED_DB" in mig_out:
                log(f"  [Migrated] tapo_history.db -> {tapo_data_dir}/tapo_history.db")
            if "MIGRATED_CFG" in mig_out:
                log(f"  [Migrated] tapo_config.json -> {tapo_data_dir}/tapo_config.json")

            sftp = ssh.open_sftp()
            try:
                for local_path, rel in tapo_files:
                    remote_path = posixpath.join(remote_tapo_root, rel)
                    sftp_mkdir_p(sftp, posixpath.dirname(remote_path))
                    sftp.put(str(local_path), remote_path)
                log(f"  [Uploaded] {len(tapo_files)} Tapo Plug Monitoring files.")

                local_tapo_cfg = next(
                    (
                        c
                        for c in (
                            tapo_monitor_dir / "tapo_config.json",
                            Path.cwd() / "tapo_config.json",
                            Path.cwd().parent / "Tapo Plug Monitoring" / "tapo_config.json",
                            Path(r"D:\Development\Tapo Plug Monitoring\tapo_config.json"),
                        )
                        if c.is_file()
                    ),
                    None,
                )
                remote_tapo_cfg = posixpath.join(tapo_data_dir, "tapo_config.json")
                if tapo_username.strip() and tapo_password:
                    _, existing_raw, _ = run_remote(
                        ssh, f"cat '{remote_tapo_cfg}' 2>/dev/null || true"
                    )
                    existing_cfg: dict[str, Any] = {}
                    if existing_raw:
                        try:
                            parsed_cfg = json.loads(existing_raw)
                            if isinstance(parsed_cfg, dict):
                                existing_cfg = parsed_cfg
                        except Exception:
                            pass
                    merged_devices = discovered_devices if discovered_devices else existing_cfg.get("devices", [])
                    new_tapo_cfg = {
                        "username": tapo_username.strip(),
                        "password": tapo_password,
                        "poll_interval_s": max(2, min(300, int(poll_interval_s))),
                        "discovery_target": existing_cfg.get("discovery_target", ""),
                        "devices": merged_devices,
                    }
                    with sftp.file(remote_tapo_cfg, "w") as f:
                        f.write(json.dumps(new_tapo_cfg, indent=2))
                    log(
                        f"  [Configured] {remote_tapo_cfg} for {tapo_username.strip()} "
                        f"({len(merged_devices)} plug(s))."
                    )
                elif copy_tapo_config and local_tapo_cfg is not None:
                    try:
                        sftp.stat(remote_tapo_cfg)
                        log(f"  [Preserved] Existing {remote_tapo_cfg} on Pi kept.")
                    except FileNotFoundError:
                        sftp.put(str(local_tapo_cfg), remote_tapo_cfg)
                        log(f"  [Uploaded] tapo_config.json -> {remote_tapo_cfg}")

                tmp_unit = "/tmp/tapo-plug-monitoring.service"
                with sftp.file(tmp_unit, "w") as f:
                    f.write(
                        build_tapo_systemd_unit(
                            user,
                            remote_tapo_root,
                            tapo_bind_host,
                            effective_port,
                            data_dir=tapo_data_dir,
                        )
                    )
            finally:
                sftp.close()

            run_remote(
                ssh,
                f"chown -R {user}:{user} '{tapo_data_dir}'",
                sudo=True,
                password=password,
            )

            log("  Setting up Python virtual environment & installing dependencies on Pi (this may take a minute)...")
            rc, out, err = run_remote(
                ssh,
                f"if [ ! -x '{remote_tapo_root}/.venv/bin/python' ]; then python3 -m venv '{remote_tapo_root}/.venv'; fi && "
                f"'{remote_tapo_root}/.venv/bin/pip' install --upgrade pip -q && "
                f"'{remote_tapo_root}/.venv/bin/pip' install -r '{remote_tapo_root}/requirements.txt' -q",
            )
            if rc != 0:
                log(f"  [ERROR] Sidecar pip install failed (rc={rc}): {err or out}")
                return 1

            rc, _, err = run_remote(
                ssh,
                f"mv /tmp/tapo-plug-monitoring.service /etc/systemd/system/{TAPO_SERVICE_NAME} && "
                f"chmod 644 /etc/systemd/system/{TAPO_SERVICE_NAME} && "
                f"systemctl daemon-reload && "
                f"systemctl enable {TAPO_SERVICE_NAME} && "
                f"systemctl restart {TAPO_SERVICE_NAME}",
                sudo=True,
                password=password,
            )
            if rc != 0:
                log(f"  [ERROR] Failed to start {TAPO_SERVICE_NAME}: {err}")
                return 1
            log(f"  [OK] {TAPO_SERVICE_NAME} enabled and started on {tapo_bind_host}:{effective_port}.")
        else:
            log("\n=== Step 2/4: Skipping Tapo Plug Monitoring sidecar install (using existing URL) ===")

        # Step 3: Upload selected plugins
        plugins_dir = pre.plugins_dir.rstrip("/")
        log(f"\n=== Step 3/4: Installing plugin(s) -> {plugins_dir} ===")
        run_remote(
            ssh,
            f"mkdir -p '{plugins_dir}' && chown -R {user}:{user} '{plugins_dir}'",
            sudo=True,
            password=password,
        )

        sftp = ssh.open_sftp()
        try:
            for pid in selected:
                local_pdir = LOCAL_ROOT / pid
                if not local_pdir.is_dir():
                    log(f"  [WARN] Local plugin folder not found, skipping: {pid}")
                    continue
                files = collect_plugin_files(local_pdir)
                remote_pdir = posixpath.join(plugins_dir, pid)
                sftp_mkdir_p(sftp, remote_pdir)
                for local_path, rel in files:
                    remote_path = posixpath.join(remote_pdir, rel)
                    sftp_mkdir_p(sftp, posixpath.dirname(remote_path))
                    sftp.put(str(local_path), remote_path)
                log(f"  [Uploaded] {pid} ({len(files)} files) -> {remote_pdir}")

                if pid == "tapo_plugs":
                    cfg_payload = json.dumps(
                        {
                            "tapo_url": effective_tapo_url.strip().rstrip("/"),
                            "poll_interval_s": max(2, min(120, int(poll_interval_s))),
                        },
                        indent=2,
                    )
                    with sftp.file(posixpath.join(remote_pdir, "config.json"), "w") as f:
                        f.write(cfg_payload)
                    log(f"  [Configured] tapo_plugs/config.json -> {effective_tapo_url.strip().rstrip('/')}")
                elif pid == "glowmarkt_gas" and gas_config:
                    remote_cfg_path = posixpath.join(remote_pdir, "config.json")
                    existing_raw: str | None = None
                    try:
                        with sftp.file(remote_cfg_path, "r") as rf:
                            existing_raw = rf.read().decode("utf-8")
                    except Exception:
                        existing_raw = None
                    merged_gas, preserved = _merge_existing_gas_config(existing_raw, gas_config)
                    with sftp.file(remote_cfg_path, "w") as f:
                        f.write(json.dumps(merged_gas, indent=2))
                    tariff_note = "preserved existing tariff" if preserved else f"rate={merged_gas.get('unit_rate_p')}p/kWh"
                    log(
                        f"  [Configured] glowmarkt_gas/config.json "
                        f"(user={merged_gas.get('username') or 'unset'}, {tariff_note})"
                    )
        finally:
            sftp.close()

        run_remote(ssh, f"chown -R {user}:{user} '{plugins_dir}'", sudo=True, password=password)

        # Step 4: Restart GivEnergy & verify
        log(f"\n=== Step 4/4: Restarting {GIVENERGY_SERVICE_NAME} & verifying ===")
        rc, _, err = run_remote(
            ssh,
            f"systemctl restart {GIVENERGY_SERVICE_NAME}",
            sudo=True,
            password=password,
        )
        if rc != 0:
            log(f"  [ERROR] Failed to restart {GIVENERGY_SERVICE_NAME}: {err}")
            return 1

        time.sleep(3)
        port_match = re.search(r":(\d+)$", pre.api_url)
        local_api = f"http://127.0.0.1:{port_match.group(1)}" if port_match else "http://127.0.0.1"
        rc_api, api_out, _ = run_remote(ssh, f"curl -fsS --max-time 5 {local_api}/api/plugins")
        if rc_api != 0:
            log(f"  [WARN] Could not query {local_api}/api/plugins after restart.")
            return 1

        parsed = json.loads(api_out)
        plugins = parsed.get("plugins", [])
        for p in plugins:
            log(f"  Plugin '{p.get('id')}': loaded={p.get('loaded')}, error={p.get('error')}")

        if "tapo_plugs" in selected:
            rc_sum, sum_out, _ = run_remote(ssh, f"curl -fsS --max-time 6 {local_api}/api/plugins/tapo_plugs/summary")
            if rc_sum == 0:
                sdata = json.loads(sum_out)
                if sdata.get("ok"):
                    log(
                        f"  Tapo bridge OK: {sdata.get('online_count')}/{len(sdata.get('devices', []))} plugs online, "
                        f"total={sdata.get('total_power_w')} W"
                    )
                else:
                    log(f"  [WARN] Tapo bridge reported: {sdata.get('error')}")

        if "glowmarkt_gas" in selected:
            rc_gas, gas_out, _ = run_remote(ssh, f"curl -fsS --max-time 6 {local_api}/api/plugins/glowmarkt_gas/summary")
            if rc_gas == 0:
                gdata = json.loads(gas_out)
                if gdata.get("configured"):
                    log(
                        f"  Gas plugin configured (rate={gdata.get('unit_rate_p')}p/kWh, "
                        f"standing={gdata.get('standing_charge_p')}p/day)."
                    )
                else:
                    log("  [WARN] Gas plugin installed but Bright credentials are not configured yet.")

        log(f"\n=== Deployment Complete! Open {pre.api_url} in your browser. ===")
        return 0
    finally:
        ssh.close()


def deploy_to_windows(
    plugin_ids: list[str] | None = None,
    tapo_url: str = "http://127.0.0.1:8000",
    poll_interval_s: int = 5,
    plugins_dir_override: str = "",
    gas_config: dict[str, Any] | None = None,
    log_cb: LogFn | None = None,
) -> int:
    """Verify GivEnergy on local Windows, install selected plugins, and restart service if present."""
    log = log_cb or print
    selected = plugin_ids or ["tapo_plugs"]

    log("=== Step 1/3: Checking local Windows GivEnergy installation ===")
    pre = check_givenergy_windows()
    log(f"  {pre.message}")
    if not pre.ok:
        return 1

    target_plugins_dir = Path(plugins_dir_override.strip() or pre.plugins_dir)
    log(f"\n=== Step 2/3: Installing plugin(s) -> {target_plugins_dir} ===")
    target_plugins_dir.mkdir(parents=True, exist_ok=True)

    for pid in selected:
        local_pdir = LOCAL_ROOT / pid
        if not local_pdir.is_dir():
            log(f"  [WARN] Local plugin folder not found, skipping: {pid}")
            continue
        dest_pdir = target_plugins_dir / pid
        dest_pdir.mkdir(parents=True, exist_ok=True)
        files = collect_plugin_files(local_pdir)
        for local_path, rel in files:
            dest_file = dest_pdir / rel
            dest_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(local_path, dest_file)
        log(f"  [Copied] {pid} ({len(files)} files) -> {dest_pdir}")

        if pid == "tapo_plugs":
            cfg_path = dest_pdir / "config.json"
            cfg_path.write_text(
                json.dumps(
                    {
                        "tapo_url": tapo_url.strip().rstrip("/"),
                        "poll_interval_s": max(2, min(120, int(poll_interval_s))),
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            log(f"  [Configured] {cfg_path}")
        elif pid == "glowmarkt_gas" and gas_config:
            cfg_path = dest_pdir / "config.json"
            existing_raw = cfg_path.read_text(encoding="utf-8") if cfg_path.is_file() else None
            merged_gas, preserved = _merge_existing_gas_config(existing_raw, gas_config)
            cfg_path.write_text(json.dumps(merged_gas, indent=2), encoding="utf-8")
            note = " (preserved existing tariff)" if preserved else ""
            log(f"  [Configured] {cfg_path}{note}")

    log("\n=== Step 3/3: Restarting Windows service (if installed) ===")
    if sys.platform == "win32":
        q = subprocess.run(["sc.exe", "query", WIN_SERVICE_NAME], capture_output=True, text=True, timeout=4)
        if q.returncode == 0:
            subprocess.run(["sc.exe", "stop", WIN_SERVICE_NAME], capture_output=True, text=True, timeout=15)
            time.sleep(2)
            r = subprocess.run(["sc.exe", "start", WIN_SERVICE_NAME], capture_output=True, text=True, timeout=15)
            if r.returncode == 0:
                log(f"  [OK] {WIN_SERVICE_NAME} restarted.")
            else:
                log(f"  [WARN] Could not restart {WIN_SERVICE_NAME} (run as Administrator if needed).")
        else:
            log("  GivEnergyLocalControl Windows Service not installed; restart your dev server to load plugins.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Deploy GivEnergy plugins & Tapo sidecar to Raspberry Pi or Windows.")
    parser.add_argument("--target", choices=["pi", "windows"], default="pi")
    parser.add_argument("--host", default=os.environ.get("GIVENERGY_PI_HOST", "192.168.0.98"))
    parser.add_argument("--user", default=os.environ.get("GIVENERGY_PI_USER", ""))
    parser.add_argument("--password", default=os.environ.get("GIVENERGY_PI_PASS", ""))
    parser.add_argument("--plugins", nargs="+", default=None, help="Plugin IDs to install (default: all enabled plugins).")
    parser.add_argument("--list-plugins", action="store_true", help="List available local plugins and exit.")
    parser.add_argument("--tapo-url", default="http://127.0.0.1:8000")
    parser.add_argument("--poll-interval", type=int, default=5)
    parser.add_argument("--no-sidecar", action="store_true", help="Skip installing Tapo Plug Monitoring on Pi.")
    parser.add_argument("--no-tapo-config", action="store_true", help="Do not copy local tapo_config.json to Pi.")
    parser.add_argument("--gas-user", default="", help="Bright (Glowmarkt) username/email for glowmarkt_gas.")
    parser.add_argument("--gas-password", default="", help="Bright (Glowmarkt) password for glowmarkt_gas.")
    parser.add_argument("--gas-rate", type=float, default=6.24, help="Gas unit rate in p/kWh.")
    parser.add_argument("--gas-standing", type=float, default=31.65, help="Gas standing charge in p/day.")
    parser.add_argument("--gas-interval", type=int, default=60, help="Gas sync interval in minutes.")
    parser.add_argument("--check-only", action="store_true", help="Only verify GivEnergy is installed.")
    args = parser.parse_args()

    available = discover_local_plugins()
    if args.list_plugins:
        for p in available:
            state = "enabled" if p.get("enabled", True) else "disabled"
            print(f"{p['id']} (v{p['version']}, {state}) - {p['name']}: {p['description']}")
        return 0

    available_ids = {p["id"] for p in available}
    if args.plugins:
        unknown = [pid for pid in args.plugins if pid not in available_ids]
        if unknown:
            print(f"Unknown plugin ID(s): {', '.join(unknown)}. Available: {', '.join(sorted(available_ids))}")
            return 2
        selected_ids = args.plugins
    else:
        selected_ids = [p["id"] for p in available if p.get("enabled", True)]

    gas_cfg = (
        {
            "username": args.gas_user,
            "password": args.gas_password,
            "unit_rate_p": args.gas_rate,
            "standing_charge_p": args.gas_standing,
            "sync_interval_min": args.gas_interval,
        }
        if args.gas_user and args.gas_password
        else None
    )

    if args.target == "windows":
        if args.check_only:
            res = check_givenergy_windows()
            print(res.message)
            return 0 if res.ok else 1
        return deploy_to_windows(
            plugin_ids=selected_ids,
            tapo_url=args.tapo_url,
            poll_interval_s=args.poll_interval,
            gas_config=gas_cfg,
        )

    host = args.host or input("Raspberry Pi IP / Hostname: ").strip()
    user = args.user or input("Raspberry Pi SSH Username: ").strip()
    pw = args.password or getpass.getpass(f"SSH Password for {user}@{host}: ")

    if args.check_only:
        res = check_givenergy_pi(host, user, pw)
        print(res.message)
        return 0 if res.ok else 1

    return deploy_to_pi(
        host=host,
        user=user,
        password=pw,
        plugin_ids=selected_ids,
        tapo_url=args.tapo_url,
        poll_interval_s=args.poll_interval,
        install_tapo_monitor=(not args.no_sidecar) and ("tapo_plugs" in selected_ids),
        copy_tapo_config=not args.no_tapo_config,
        gas_config=gas_cfg,
    )


if __name__ == "__main__":
    sys.exit(main())
