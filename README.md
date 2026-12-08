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

### Standalone `.exe` Installer (`v1.1.0`)

Double-click `dist\GivEnergy-Plugins-Installer.exe` (or rebuild it with `build_installer_exe.bat`, which automatically bundles all plugins in this repo plus the `Tapo Plug Monitoring` sidecar). The wizard walks through each selected plugin on its own configuration page and preserves existing Gas tariff settings when upgrading.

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
..\GivEnergy Local Control\.venv\Scripts\python.exe deploy_plugin.py --target pi --host 192.168.0.98 --user pi --plugins tapo_plugs glowmarkt_gas
```

## Included Plugins

- **`tapo_plugs/` (`🔌 Tapo` tab)** — Connects to `Tapo Plug Monitoring` over HTTP to display per-plug live wattage, a multi-plug **Historic Analytics** trend (with GivEnergy House Load & interactive hover tooltip), and a tariff-aware **Tapo Plug Cost Ledger**. Feeds GivEnergy's **Historic Analytics**, **Electricity Costs**, and **Total Costs** (as a subset of electricity) tabs.
- **`glowmarkt_gas/` (`🔥 Gas` tab)** — Monitors 30-minute smart meter gas consumption via the Hildebrand Glowmarkt (Bright) REST API with 10-day chunked backfill, SQLite caching, **Historic Time-Series Explorer** (day / week / month navigation), **Gas Cost Ledger**, **Applied Tariffs & Change History** (up to 4 decimal places), and **Gas Tariff Comparison (What-If Calculator)** powered by live Octopus Energy Public API tariffs. Feeds GivEnergy's **Total Costs** tab as an additive cost (`additive_to_total: true`).
