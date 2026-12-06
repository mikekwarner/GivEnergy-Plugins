# GivEnergy Local Control — Personal Plugins

Separate repository/workspace for personal hardware plugins used with **GivEnergy Local Control (`v3.0.0+`)**.

## Development Usage

Point GivEnergy Local Control at this folder using `GIVENERGY_PLUGINS_DIR`:

```powershell
$env:GIVENERGY_PLUGINS_DIR = "D:\Development\GivEnergy Plugins"
```

Then start GivEnergy Local Control as normal.

## Deploying to Raspberry Pi / Windows Service

Use the **Deployment Wizard** or CLI installer (`deploy_plugin.py`). It verifies that GivEnergy Local Control (`v3.0.0+`) is installed on the target device, installs the selected plugin(s), and (for Raspberry Pi) can also install & start the **Tapo Plug Monitoring** sidecar service (`tapo-plug-monitoring.service`).

### Standalone `.exe` Installer

Double-click `dist\GivEnergy-Plugins-Installer.exe` (or rebuild it with `build_installer_exe.bat`, which automatically bundles all plugins in this repo plus the `Tapo Plug Monitoring` sidecar).

### GUI Deployment Wizard (from source)

Double-click `deploy_wizard.bat` or run:

```powershell
..\GivEnergy Local Control\.venv\Scripts\python.exe wizard.py
```

*(Or create a local `.venv` here and install `requirements-installer.txt`.)*

### CLI Deployment

```powershell
# List available plugins in this repository
..\GivEnergy Local Control\.venv\Scripts\python.exe deploy_plugin.py --list-plugins

# Check that GivEnergy v3.0.0+ is installed on the Pi
..\GivEnergy Local Control\.venv\Scripts\python.exe deploy_plugin.py --target pi --host 192.168.0.98 --user pi --check-only

# Deploy selected plugin(s) + Tapo Plug Monitoring sidecar to the Pi
..\GivEnergy Local Control\.venv\Scripts\python.exe deploy_plugin.py --target pi --host 192.168.0.98 --user pi --plugins tapo_plugs
```

## Included Plugins

- **`tapo_plugs/`** — Connects to `Tapo Plug Monitoring` over HTTP to display per-plug live wattage, a multi-plug **Historic Analytics** trend (with GivEnergy House Load & interactive hover tooltip), and a tariff-aware **Tapo Plug Cost Ledger** on GivEnergy's **🧩 Plugins** tab (and feeds GivEnergy's **Historic Analytics** and **Costs & Tariffs** tabs).
