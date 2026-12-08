(function () {
  window.GivPlugins = window.GivPlugins || {};

  function escapeHtml(str) {
    return String(str ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  window.GivPlugins.glowmarkt_gas = {
    mount(container, sdk) {
      let histMode = 'intraday';
      let lastHistData = null;
      let chartState = null;
      let showSettings = false;
      let refreshTimer = null;

      container.innerHTML = `
        <div class="panel" id="gas-plugin-panel">
          <div class="panel-header">
            <div>
              <div class="panel-title">🔥 Gas Monitor — Glowmarkt (Bright)</div>
              <div class="panel-sub" id="gas-sub">Loading Glowmarkt gas status…</div>
            </div>
            <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
              <span class="pill" id="gas-status-pill">Loading…</span>
              <button class="btn" id="gas-sync-btn" type="button">⟳ Sync (5d)</button>
              <button class="btn" id="gas-cfg-btn" type="button" title="Configure Bright credentials & Gas tariff">⚙ Settings</button>
            </div>
          </div>

          <div id="gas-cfg-box" style="display:none;margin-bottom:14px;padding:14px;border-radius:10px;background:rgba(15,23,42,0.75);border:1px solid #2E3F5E;">
            <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:10px;margin-bottom:10px;">
              <div>
                <label style="display:block;font-size:11.5px;color:#94A3B8;margin-bottom:4px;">Bright App Email / Username</label>
                <input id="gas-user-input" type="text" placeholder="you@example.com"
                  style="width:100%;box-sizing:border-box;padding:6px 10px;border-radius:6px;border:1px solid #2E3F5E;background:#090D16;color:#F1F5F9;font-size:12.5px;" />
              </div>
              <div>
                <label style="display:block;font-size:11.5px;color:#94A3B8;margin-bottom:4px;">Bright App Password</label>
                <input id="gas-pass-input" type="password" placeholder="Enter password"
                  style="width:100%;box-sizing:border-box;padding:6px 10px;border-radius:6px;border:1px solid #2E3F5E;background:#090D16;color:#F1F5F9;font-size:12.5px;" />
              </div>
              <div>
                <label style="display:block;font-size:11.5px;color:#94A3B8;margin-bottom:4px;">Gas Unit Rate (p/kWh)</label>
                <input id="gas-rate-input" type="number" step="0.0001" min="0" value="6.24"
                  style="width:100%;box-sizing:border-box;padding:6px 10px;border-radius:6px;border:1px solid #2E3F5E;background:#090D16;color:#F1F5F9;font-size:12.5px;" />
              </div>
              <div>
                <label style="display:block;font-size:11.5px;color:#94A3B8;margin-bottom:4px;">Standing Charge (p/day)</label>
                <input id="gas-sc-input" type="number" step="0.0001" min="0" value="31.65"
                  style="width:100%;box-sizing:border-box;padding:6px 10px;border-radius:6px;border:1px solid #2E3F5E;background:#090D16;color:#F1F5F9;font-size:12.5px;" />
              </div>
              <div>
                <label style="display:block;font-size:11.5px;color:#94A3B8;margin-bottom:4px;">Sync Interval (minutes)</label>
                <input id="gas-int-input" type="number" step="5" min="15" max="1440" value="60"
                  style="width:100%;box-sizing:border-box;padding:6px 10px;border-radius:6px;border:1px solid #2E3F5E;background:#090D16;color:#F1F5F9;font-size:12.5px;" />
              </div>
            </div>

            <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;">
              <button class="btn" id="gas-save-btn" type="button" style="background:#1D4ED8;border-color:#3B82F6;">💾 Save Config</button>
              <button class="btn" id="gas-test-btn" type="button">🔌 Test Connection</button>
              <button class="btn" id="gas-tariff-btn" type="button">🏷 Fetch Bright Tariff</button>
              <div style="margin-left:auto;display:flex;gap:6px;align-items:center;">
                <select id="gas-backfill-days" style="padding:6px 8px;border-radius:6px;border:1px solid #2E3F5E;background:#090D16;color:#F1F5F9;font-size:12px;">
                  <option value="30">30 days</option>
                  <option value="90" selected>90 days</option>
                  <option value="180">180 days</option>
                  <option value="365">365 days</option>
                </select>
                <button class="btn" id="gas-backfill-btn" type="button">⏪ Backfill History</button>
              </div>
            </div>
            <div id="gas-cfg-msg" style="margin-top:8px;font-size:12px;color:#94A3B8;display:none;"></div>
          </div>

          <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(175px,1fr));gap:10px;margin-bottom:14px;">
            <div style="padding:12px;border-radius:10px;background:rgba(15,23,42,0.55);border:1px solid #26344D;">
              <div style="font-size:11.5px;color:#94A3B8;" id="gas-kpi-latest-lbl">Latest Settled Day</div>
              <div id="gas-kpi-latest" style="font-size:20px;font-weight:700;color:#FB923C;">— kWh</div>
              <div id="gas-kpi-latest-sub" style="font-size:11.5px;color:#94A3B8;">—</div>
            </div>
            <div style="padding:12px;border-radius:10px;background:rgba(15,23,42,0.55);border:1px solid #26344D;">
              <div style="font-size:11.5px;color:#94A3B8;">7-Day Gas</div>
              <div id="gas-kpi-7d" style="font-size:20px;font-weight:700;color:#38BDF8;">— kWh</div>
              <div id="gas-kpi-7d-sub" style="font-size:11.5px;color:#94A3B8;">—</div>
            </div>
            <div style="padding:12px;border-radius:10px;background:rgba(15,23,42,0.55);border:1px solid #26344D;">
              <div style="font-size:11.5px;color:#94A3B8;">30-Day Gas</div>
              <div id="gas-kpi-30d" style="font-size:20px;font-weight:700;color:#A78BFA;">— kWh</div>
              <div id="gas-kpi-30d-sub" style="font-size:11.5px;color:#94A3B8;">—</div>
            </div>
            <div style="padding:12px;border-radius:10px;background:rgba(15,23,42,0.55);border:1px solid #26344D;">
              <div style="font-size:11.5px;color:#94A3B8;">Active Gas Tariff</div>
              <div id="gas-kpi-rate" style="font-size:20px;font-weight:700;color:#34D399;">— p/kWh</div>
              <div id="gas-kpi-rate-sub" style="font-size:11.5px;color:#94A3B8;">Standing: — p/day</div>
            </div>
          </div>

          <div style="margin-top:14px;padding-top:14px;border-top:1px solid #26344D;">
            <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:8px;">
              <div style="font-size:13.5px;font-weight:700;color:#F1F5F9;" id="gas-chart-title">30-Minute Gas Consumption</div>
              <div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center;">
                <select id="gas-hist-mode" style="padding:4px 8px;border-radius:6px;border:1px solid #2E3F5E;background:#090D16;color:#F1F5F9;font-size:12px;">
                  <option value="intraday">Single Day (30-Min)</option>
                  <option value="range_7">7 Days (30-Min)</option>
                  <option value="daily_7">7 Days (Daily)</option>
                  <option value="daily_30">30 Days (Daily)</option>
                </select>
                <button class="btn" id="gas-prev-btn" type="button" title="Previous timeframe" style="padding:4px 10px;font-size:12px;">◀ Back</button>
                <input type="date" id="gas-date-input" style="padding:4px 8px;border-radius:6px;border:1px solid #2E3F5E;background:#090D16;color:#F1F5F9;font-size:12px;" />
                <button class="btn" id="gas-next-btn" type="button" title="Next timeframe" style="padding:4px 10px;font-size:12px;">Forward ▶</button>
                <button class="btn" id="gas-refresh-btn" type="button" style="padding:4px 10px;font-size:12px;">⟳ Refresh</button>
              </div>
            </div>
            <div style="position:relative;width:100%;min-height:340px;">
              <canvas id="gas-hist-canvas" style="width:100%;height:340px;display:block;cursor:crosshair;"></canvas>
              <div class="chart-tooltip" id="gas-hist-tooltip" style="position:absolute;pointer-events:none;background:rgba(15,22,36,0.95);border:1px solid #334155;border-radius:8px;padding:8px 10px;font-size:11.5px;color:#F8FAFC;box-shadow:0 8px 24px rgba(0,0,0,0.5);display:none;z-index:20;min-width:155px;"></div>
              <div id="gas-hist-empty" style="display:none;position:absolute;inset:0;align-items:center;justify-content:center;color:#94A3B8;font-size:12.5px;">No gas readings cached yet. Configure Bright credentials and click Backfill History.</div>
            </div>
          </div>

          <div style="margin-top:16px;padding-top:14px;border-top:1px solid #26344D;">
            <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:8px;">
              <div id="gas-ledger-title" style="font-size:13.5px;font-weight:700;color:#F1F5F9;">Gas Cost Ledger</div>
              <div id="gas-ledger-sub" style="font-size:11.5px;color:#94A3B8;">Feeds into Total Costs as an additive cost</div>
            </div>
            <div class="data-table-wrap" style="max-height:420px;overflow:auto;">
              <table class="data-table">
                <thead id="gas-cost-thead"></thead>
                <tbody id="gas-cost-tbody">
                  <tr><td style="text-align:center;color:#94A3B8;">Loading gas cost ledger…</td></tr>
                </tbody>
                <tfoot id="gas-cost-tfoot"></tfoot>
              </table>
            </div>
          </div>

          <div style="margin-top:16px;padding-top:14px;border-top:1px solid #26344D;">
            <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:8px;">
              <div>
                <div style="font-size:13.5px;font-weight:700;color:#F1F5F9;">📅 Applied Tariffs &amp; Change History</div>
                <div style="font-size:11.5px;color:#94A3B8;">Cost calculations automatically use the gas tariff active on each date</div>
              </div>
            </div>
            <div id="gas-tariff-history-list" style="display:flex;flex-direction:column;gap:6px;margin-bottom:10px;">
              <div style="font-size:12px;color:#94A3B8;">Loading gas tariff history…</div>
            </div>
            <div style="display:grid;grid-template-columns:minmax(130px,1.5fr) minmax(130px,1fr) minmax(100px,1fr) minmax(100px,1fr) auto;gap:8px;align-items:end;padding:10px;border-radius:8px;background:rgba(15,23,42,0.55);border:1px solid #26344D;">
              <div>
                <label style="display:block;font-size:11px;color:#94A3B8;margin-bottom:3px;">Tariff Name</label>
                <input id="gas-hist-name" type="text" placeholder="e.g. Octopus Flexible" style="width:100%;box-sizing:border-box;padding:5px 8px;border-radius:6px;border:1px solid #2E3F5E;background:#090D16;color:#F1F5F9;font-size:12px;" />
              </div>
              <div>
                <label style="display:block;font-size:11px;color:#94A3B8;margin-bottom:3px;">Apply From Date</label>
                <input id="gas-hist-date" type="date" style="width:100%;box-sizing:border-box;padding:5px 8px;border-radius:6px;border:1px solid #2E3F5E;background:#090D16;color:#F1F5F9;font-size:12px;" />
              </div>
              <div>
                <label style="display:block;font-size:11px;color:#94A3B8;margin-bottom:3px;">Unit Rate (p/kWh)</label>
                <input id="gas-hist-rate" type="number" step="0.0001" min="0" placeholder="8.88" style="width:100%;box-sizing:border-box;padding:5px 8px;border-radius:6px;border:1px solid #2E3F5E;background:#090D16;color:#F1F5F9;font-size:12px;" />
              </div>
              <div>
                <label style="display:block;font-size:11px;color:#94A3B8;margin-bottom:3px;">Standing (p/day)</label>
                <input id="gas-hist-sc" type="number" step="0.0001" min="0" placeholder="15.10" style="width:100%;box-sizing:border-box;padding:5px 8px;border-radius:6px;border:1px solid #2E3F5E;background:#090D16;color:#F1F5F9;font-size:12px;" />
              </div>
              <button class="btn" id="gas-hist-add-btn" type="button" style="background:#1D4ED8;border-color:#3B82F6;padding:6px 12px;font-size:12px;">💾 Save Tariff</button>
            </div>
          </div>

          <div style="margin-top:16px;padding-top:14px;border-top:1px solid #26344D;">
            <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:10px;">
              <div>
                <div style="font-size:13.5px;font-weight:700;color:#F1F5F9;">⚖️ Gas Tariff Comparison (What-If Calculator)</div>
                <div style="font-size:11.5px;color:#94A3B8;" id="gas-cmp-sub">Compare your applied gas tariff costs against live Octopus Energy historic rates or a custom quote</div>
              </div>
              <div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center;">
                <select id="gas-cmp-region" title="UK GSP Region" style="padding:5px 8px;border-radius:6px;border:1px solid #2E3F5E;background:#090D16;color:#F1F5F9;font-size:12px;"></select>
                <select id="gas-cmp-days" style="padding:5px 8px;border-radius:6px;border:1px solid #2E3F5E;background:#090D16;color:#F1F5F9;font-size:12px;">
                  <option value="7">Last 7 Days</option>
                  <option value="30" selected>Last 30 Days</option>
                  <option value="90">Last 90 Days</option>
                  <option value="365">Last 365 Days</option>
                  <option value="0">All Time</option>
                </select>
                <button class="btn" id="gas-cmp-sel-btn" type="button" style="background:#1D4ED8;border-color:#3B82F6;padding:5px 10px;font-size:12px;">⚖️ Compare Selected</button>
                <button class="btn" id="gas-cmp-all-btn" type="button" style="background:#047857;border-color:#10B981;padding:5px 10px;font-size:12px;">⚡ Compare All Live</button>
              </div>
            </div>

            <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:12px;margin-bottom:12px;">
              <div style="padding:10px;border-radius:8px;background:rgba(9,13,22,0.7);border:1px solid #26344D;">
                <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;">
                  <span style="font-size:11.5px;font-weight:600;color:#94A3B8;">Live Octopus Gas Tariffs (Public API)</span>
                  <button class="btn" id="gas-cmp-refresh-btn" type="button" style="padding:2px 7px;font-size:10.5px;">🔄 Refresh</button>
                </div>
                <div id="gas-cmp-presets" style="max-height:170px;overflow-y:auto;display:flex;flex-direction:column;gap:5px;font-size:12px;">
                  <span style="color:#94A3B8;">Loading live Octopus Energy gas tariffs…</span>
                </div>
              </div>
              <div style="padding:10px;border-radius:8px;background:rgba(9,13,22,0.7);border:1px solid #26344D;">
                <div style="font-size:11.5px;font-weight:600;color:#94A3B8;margin-bottom:6px;">Custom What-If Gas Quote (Optional)</div>
                <div style="display:grid;grid-template-columns:1.5fr 1fr 1fr;gap:6px;margin-bottom:8px;">
                  <input id="gas-cmp-cname" type="text" placeholder="Quote Name" style="padding:5px 8px;border-radius:6px;border:1px solid #2E3F5E;background:#090D16;color:#F1F5F9;font-size:12px;" />
                  <input id="gas-cmp-crate" type="number" step="0.0001" min="0" placeholder="Unit p" style="padding:5px 8px;border-radius:6px;border:1px solid #2E3F5E;background:#090D16;color:#F1F5F9;font-size:12px;" />
                  <input id="gas-cmp-csc" type="number" step="0.0001" min="0" placeholder="SC p/d" style="padding:5px 8px;border-radius:6px;border:1px solid #2E3F5E;background:#090D16;color:#F1F5F9;font-size:12px;" />
                </div>
                <button class="btn" id="gas-cmp-save-btn" type="button" style="padding:4px 10px;font-size:11.5px;">💾 Save Quote to List</button>
              </div>
            </div>

            <div class="data-table-wrap" style="max-height:360px;overflow:auto;">
              <table class="data-table">
                <thead>
                  <tr>
                    <th>Tariff</th>
                    <th>Rates (Unit / SC)</th>
                    <th>Unit Cost</th>
                    <th>Standing</th>
                    <th>Total Cost</th>
                    <th>Avg / Day</th>
                    <th>vs Current</th>
                    <th>Est. Annual Diff</th>
                  </tr>
                </thead>
                <tbody id="gas-cmp-tbody">
                  <tr><td colspan="8" style="text-align:center;color:#94A3B8;">Select tariffs above or click <b>⚡ Compare All Presets</b> to simulate against your historic gas usage.</td></tr>
                </tbody>
              </table>
            </div>
          </div>
        </div>
      `;

      const subEl = container.querySelector('#gas-sub');
      const pillEl = container.querySelector('#gas-status-pill');
      const cfgBtn = container.querySelector('#gas-cfg-btn');
      const syncBtn = container.querySelector('#gas-sync-btn');
      const cfgBox = container.querySelector('#gas-cfg-box');
      const userInput = container.querySelector('#gas-user-input');
      const passInput = container.querySelector('#gas-pass-input');
      const rateInput = container.querySelector('#gas-rate-input');
      const scInput = container.querySelector('#gas-sc-input');
      const intInput = container.querySelector('#gas-int-input');
      const saveBtn = container.querySelector('#gas-save-btn');
      const testBtn = container.querySelector('#gas-test-btn');
      const tariffBtn = container.querySelector('#gas-tariff-btn');
      const backfillBtn = container.querySelector('#gas-backfill-btn');
      const backfillDaysEl = container.querySelector('#gas-backfill-days');
      const cfgMsgEl = container.querySelector('#gas-cfg-msg');

      const histCanvas = container.querySelector('#gas-hist-canvas');
      const histTooltip = container.querySelector('#gas-hist-tooltip');
      const histEmpty = container.querySelector('#gas-hist-empty');
      const chartTitle = container.querySelector('#gas-chart-title');
      const ledgerTitle = container.querySelector('#gas-ledger-title');
      const modeSelect = container.querySelector('#gas-hist-mode');
      const dateInput = container.querySelector('#gas-date-input');
      const prevBtn = container.querySelector('#gas-prev-btn');
      const nextBtn = container.querySelector('#gas-next-btn');
      const refreshHistBtn = container.querySelector('#gas-refresh-btn');

      function showMsg(text, isErr = false) {
        cfgMsgEl.style.display = 'block';
        cfgMsgEl.style.color = isErr ? '#FCA5A5' : '#6EE7B7';
        cfgMsgEl.textContent = text;
      }

      function toggleSettings(forceState) {
        showSettings = typeof forceState === 'boolean' ? forceState : !showSettings;
        cfgBox.style.display = showSettings ? 'block' : 'none';
      }

      cfgBtn.addEventListener('click', () => toggleSettings());

      async function loadConfig() {
        try {
          const res = await fetch(`${sdk.apiBase}/config`);
          if (!res.ok) return;
          const cfg = await res.json();
          userInput.value = cfg.username || '';
          passInput.value = '';
          passInput.placeholder = cfg.has_password ? '•••••••• (saved — leave blank to keep)' : 'Enter Bright password';
          rateInput.value = cfg.unit_rate_p ?? 6.24;
          scInput.value = cfg.standing_charge_p ?? 31.65;
          intInput.value = cfg.sync_interval_min ?? 60;
          if (!cfg.username || !cfg.has_password) {
            toggleSettings(true);
          }
        } catch (e) {
          console.error('Gas config load error:', e);
        }
      }

      async function saveConfig() {
        const payload = {
          username: userInput.value.trim(),
          password: passInput.value,
          unit_rate_p: Number(rateInput.value || 0),
          standing_charge_p: Number(scInput.value || 0),
          sync_interval_min: Number(intInput.value || 60),
        };
        const res = await fetch(`${sdk.apiBase}/config`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload),
        });
        if (!res.ok) {
          const err = await res.json().catch(() => ({}));
          throw new Error(err.detail || 'Failed to save config');
        }
        passInput.value = '';
        passInput.placeholder = '•••••••• (saved — leave blank to keep)';
        return res.json();
      }

      saveBtn.addEventListener('click', async () => {
        try {
          await saveConfig();
          showMsg('Configuration saved.');
          await Promise.all([fetchSummary(), fetchHistory()]);
        } catch (e) {
          showMsg(e.message, true);
        }
      });

      testBtn.addEventListener('click', async () => {
        try {
          showMsg('Saving & testing Glowmarkt connection…');
          await saveConfig();
          const res = await fetch(`${sdk.apiBase}/test-connection`, { method: 'POST' });
          const data = await res.json().catch(() => ({}));
          if (!res.ok) throw new Error(data.detail || 'Connection test failed');
          showMsg(`Connected! Discovered gas resource: ${data.resource_id}`);
        } catch (e) {
          showMsg(e.message, true);
        }
      });

      tariffBtn.addEventListener('click', async () => {
        try {
          showMsg('Querying Glowmarkt tariff…');
          await saveConfig();
          const res = await fetch(`${sdk.apiBase}/fetch-tariff`, { method: 'POST' });
          const data = await res.json().catch(() => ({}));
          if (!res.ok) throw new Error(data.detail || 'Tariff lookup failed');
          if (data.unit_rate_p !== null && data.unit_rate_p !== undefined) {
            rateInput.value = Number(data.unit_rate_p).toFixed(2);
          }
          if (data.standing_charge_p !== null && data.standing_charge_p !== undefined) {
            scInput.value = Number(data.standing_charge_p).toFixed(2);
          }
          showMsg(
            data.unit_rate_p != null
              ? `Fetched Bright tariff: ${Number(data.unit_rate_p).toFixed(2)}p/kWh, ${Number(data.standing_charge_p || 0).toFixed(2)}p/day. Click Save Config to apply.`
              : 'Bright returned no tariff values for this meter; enter your unit rate & standing charge manually.',
            data.unit_rate_p == null
          );
        } catch (e) {
          showMsg(e.message, true);
        }
      });

      async function runBackfill(days) {
        backfillBtn.disabled = true;
        syncBtn.disabled = true;
        try {
          showMsg(`Syncing ${days} days of 30-minute gas readings in 10-day chunks…`);
          const res = await fetch(`${sdk.apiBase}/backfill`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ days }),
          });
          const data = await res.json().catch(() => ({}));
          if (!res.ok) throw new Error(data.detail || 'Backfill failed');
          showMsg(`Synced ${data.points} 30-min readings across ${data.chunks} chunks (latest: ${data.latest_date_str || 'none'}).`);
          await Promise.all([fetchSummary(), fetchHistory()]);
        } catch (e) {
          showMsg(e.message, true);
        } finally {
          backfillBtn.disabled = false;
          syncBtn.disabled = false;
        }
      }

      backfillBtn.addEventListener('click', () => runBackfill(Number(backfillDaysEl.value || 90)));
      syncBtn.addEventListener('click', () => runBackfill(5));

      async function fetchSummary() {
        try {
          const res = await fetch(`${sdk.apiBase}/summary`);
          if (!res.ok) return;
          const s = await res.json();
          const sym = s.currency_symbol || '£';
          const fmt = (v) => `${sym}${Number(v || 0).toFixed(2)}`;

          if (!s.configured) {
            pillEl.className = 'pill warn';
            pillEl.textContent = 'Setup Required';
            subEl.textContent = 'Enter your Bright app credentials in ⚙ Settings to sync 30-min gas data.';
          } else if (!s.last_sync_ok && s.last_error) {
            pillEl.className = 'pill warn';
            pillEl.textContent = 'Sync Error';
            subEl.textContent = s.last_error;
          } else {
            pillEl.className = 'pill ok';
            pillEl.textContent = s.latest_date_str ? `Latest: ${s.latest_date_str}` : 'Ready';
            const syncTime = s.last_sync_epoch ? new Date(s.last_sync_epoch * 1000).toLocaleTimeString() : 'never';
            subEl.textContent = `DCC gas data typically lags 24–48h • Last sync: ${syncTime} • ${s.days_stored || 0} days cached`;
          }

          container.querySelector('#gas-kpi-latest-lbl').textContent = s.latest_date_str
            ? `Latest Day (${s.latest_date_str})`
            : 'Latest Settled Day';
          container.querySelector('#gas-kpi-latest').textContent = `${Number(s.latest_kwh || 0).toFixed(2)} kWh`;
          container.querySelector('#gas-kpi-latest-sub').textContent = s.latest_date_str ? `Cost: ${fmt(s.latest_cost_gbp)}` : 'No readings yet';

          container.querySelector('#gas-kpi-7d').textContent = `${Number(s.kwh_7d || 0).toFixed(2)} kWh`;
          container.querySelector('#gas-kpi-7d-sub').textContent = `Cost: ${fmt(s.cost_7d_gbp)}`;

          container.querySelector('#gas-kpi-30d').textContent = `${Number(s.kwh_30d || 0).toFixed(2)} kWh`;
          container.querySelector('#gas-kpi-30d-sub').textContent = `Cost: ${fmt(s.cost_30d_gbp)}`;

          container.querySelector('#gas-kpi-rate').textContent = `${Number(Number(s.unit_rate_p || 0).toFixed(4))} p/kWh`;
          container.querySelector('#gas-kpi-rate-sub').textContent = `Standing: ${Number(Number(s.standing_charge_p || 0).toFixed(4))} p/day`;
        } catch (e) {
          console.error('Gas summary error:', e);
        }
      }

      function drawChart(data, hoverIdx = null) {
        lastHistData = data;
        const series = Array.isArray(data && data.series) ? data.series : [];
        const unitRateP = Number((data && data.cost_ledger && data.cost_ledger.unit_rate_p) || 0);
        const sym = (data && data.cost_ledger && data.cost_ledger.currency_symbol) || '£';

        if (histMode === 'daily_30') {
          chartTitle.textContent = `Daily Gas Consumption (${data.start_date || ''} → ${data.end_date || ''})`;
        } else if (histMode === 'daily_7') {
          chartTitle.textContent = `Daily Gas Consumption (${data.start_date || ''} → ${data.end_date || ''})`;
        } else if (histMode === 'range_7') {
          chartTitle.textContent = `30-Minute Gas Consumption (${data.start_date || ''} → ${data.end_date || ''})`;
        } else {
          chartTitle.textContent = `30-Minute Gas Consumption (${data.date || 'Latest Day'})`;
        }
        const isDailyBar = histMode === 'daily_30' || histMode === 'daily_7';

        const dpr = window.devicePixelRatio || 1;
        const rect = histCanvas.getBoundingClientRect();
        const w = Math.max(320, Math.floor(rect.width || 700));
        const h = 340;
        histCanvas.width = Math.floor(w * dpr);
        histCanvas.height = Math.floor(h * dpr);
        const ctx = histCanvas.getContext('2d');
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        ctx.clearRect(0, 0, w, h);

        if (series.length === 0) {
          histEmpty.style.display = 'flex';
          chartState = null;
          return;
        }
        histEmpty.style.display = 'none';

        const pad = { l: 54, r: 18, t: 18, b: 34 };
        const cw = w - pad.l - pad.r;
        const ch = h - pad.t - pad.b;
        const maxVal = Math.max(0.5, ...series.map((p) => Number(p.kwh || 0))) * 1.12;

        // Grid lines
        ctx.strokeStyle = 'rgba(148,163,184,0.14)';
        ctx.lineWidth = 1;
        ctx.font = '11px system-ui, sans-serif';
        ctx.fillStyle = '#94A3B8';
        ctx.textAlign = 'right';
        for (let i = 0; i <= 4; i++) {
          const v = (maxVal * i) / 4;
          const y = pad.t + ch - (v / maxVal) * ch;
          ctx.beginPath();
          ctx.moveTo(pad.l, y);
          ctx.lineTo(pad.l + cw, y);
          ctx.stroke();
          ctx.fillText(`${v.toFixed(isDailyBar ? 1 : 2)}`, pad.l - 6, y + 4);
        }

        const n = series.length;
        const barW = Math.max(2, Math.min(28, (cw / Math.max(1, n)) * 0.72));
        const xAt = (i) => (n === 1 ? pad.l + cw / 2 : pad.l + ((i + 0.5) / n) * cw);

        series.forEach((pt, i) => {
          const val = Number(pt.kwh || 0);
          const barH = (val / maxVal) * ch;
          const x = xAt(i) - barW / 2;
          const y = pad.t + ch - barH;
          const isHover = hoverIdx === i;
          ctx.fillStyle = isHover ? '#FDBA74' : '#FB923C';
          ctx.fillRect(x, y, barW, Math.max(1, barH));
        });

        // X-axis labels (up to 7 ticks)
        ctx.fillStyle = '#94A3B8';
        ctx.textAlign = 'center';
        const step = Math.max(1, Math.ceil(n / 7));
        for (let i = 0; i < n; i += step) {
          const pt = series[i];
          let lbl = '';
          if (isDailyBar) {
            lbl = String(pt.date_str || '').slice(5);
          } else {
            const dt = new Date(Number(pt.epoch) * 1000);
            lbl = histMode === 'range_7'
              ? `${String(dt.getMonth() + 1).padStart(2, '0')}-${String(dt.getDate()).padStart(2, '0')} ${String(dt.getHours()).padStart(2, '0')}:00`
              : `${String(dt.getHours()).padStart(2, '0')}:${String(dt.getMinutes()).padStart(2, '0')}`;
          }
          ctx.fillText(lbl, xAt(i), h - 10);
        }

        chartState = { w, h, pad, cw, ch, series, xAt, unitRateP, sym };
      }

      histCanvas.addEventListener('mousemove', (ev) => {
        if (!chartState || !chartState.series.length) return;
        const rect = histCanvas.getBoundingClientRect();
        const mx = ev.clientX - rect.left;
        const my = ev.clientY - rect.top;
        const { series, pad, cw, xAt, unitRateP, sym } = chartState;
        const ratio = Math.max(0, Math.min(1, (mx - pad.l) / cw));
        const idx = Math.min(series.length - 1, Math.max(0, Math.floor(ratio * series.length)));
        const pt = series[idx];
        const kwh = Number(pt.kwh || 0);
        const unitCost = (kwh * unitRateP) / 100.0;

        let title = pt.date_str || '';
        if (!isDailyBar && pt.epoch) {
          const dt = new Date(Number(pt.epoch) * 1000);
          title = `${pt.date_str} ${String(dt.getHours()).padStart(2, '0')}:${String(dt.getMinutes()).padStart(2, '0')}`;
        }

        drawChart(lastHistData, idx);
        histTooltip.innerHTML = `
          <div style="font-weight:700;margin-bottom:4px;color:#F8FAFC;">${escapeHtml(title)}</div>
          <div style="color:#FB923C;">Gas: <b>${kwh.toFixed(3)} kWh</b></div>
          <div style="color:#34D399;">Unit Cost: <b>${sym}${unitCost.toFixed(2)}</b></div>
        `;
        histTooltip.style.display = 'block';
        const anchorX = xAt(idx);
        const tipW = histTooltip.offsetWidth || 160;
        const leftPos = anchorX + 14 + tipW > chartState.w ? Math.max(4, anchorX - tipW - 14) : anchorX + 14;
        const topPos = Math.max(8, Math.min(chartState.h - 75, my - 20));
        histTooltip.style.left = `${leftPos}px`;
        histTooltip.style.top = `${topPos}px`;
      });

      histCanvas.addEventListener('mouseleave', () => {
        histTooltip.style.display = 'none';
        if (lastHistData) drawChart(lastHistData, null);
      });

      function renderCostLedger(ledger) {
        const thead = container.querySelector('#gas-cost-thead');
        const tbody = container.querySelector('#gas-cost-tbody');
        const tfoot = container.querySelector('#gas-cost-tfoot');
        const days = Array.isArray(ledger && ledger.days) ? ledger.days : [];
        const sym = (ledger && ledger.currency_symbol) || '£';
        const fmt = (v) => `${sym}${Number(v || 0).toFixed(2)}`;

        if (days.length === 0) {
          thead.innerHTML = '';
          tbody.innerHTML = '<tr><td style="text-align:center;color:#94A3B8;">No gas cost history recorded yet.</td></tr>';
          tfoot.innerHTML = '';
          return;
        }

        thead.innerHTML = `<tr>` +
          `<th>Date</th>` +
          `<th>Usage (kWh)</th>` +
          `<th>Unit Cost</th>` +
          `<th>Standing Charge</th>` +
          `<th>Total Cost</th>` +
          `<th>Cumulative</th>` +
          `</tr>`;

        const cumTotals = new Array(days.length);
        let cum = 0;
        for (let i = days.length - 1; i >= 0; i--) {
          cum += Number(days[i].total_cost_gbp || 0);
          cumTotals[i] = cum;
        }

        tbody.innerHTML = days.map((d, idx) => `<tr>` +
          `<td><b>${escapeHtml(d.date_str)}</b></td>` +
          `<td>${Number(d.kwh || 0).toFixed(2)} kWh</td>` +
          `<td>${fmt(d.unit_cost_gbp)}</td>` +
          `<td>${fmt(d.standing_charge_gbp)}</td>` +
          `<td style="color:#FB923C;"><b>${fmt(d.total_cost_gbp)}</b></td>` +
          `<td style="color:#38BDF8;"><b>${fmt(cumTotals[idx])}</b></td>` +
          `</tr>`).join('');

        const totKwh = days.reduce((a, d) => a + Number(d.kwh || 0), 0);
        const totUnit = days.reduce((a, d) => a + Number(d.unit_cost_gbp || 0), 0);
        const totSc = days.reduce((a, d) => a + Number(d.standing_charge_gbp || 0), 0);
        const totAll = days.reduce((a, d) => a + Number(d.total_cost_gbp || 0), 0);

        tfoot.innerHTML = `<tr style="font-weight:700;background:rgba(15,23,42,0.8);">` +
          `<td>Total (${days.length}d)</td>` +
          `<td>${totKwh.toFixed(2)} kWh</td>` +
          `<td>${fmt(totUnit)}</td>` +
          `<td>${fmt(totSc)}</td>` +
          `<td style="color:#FB923C;">${fmt(totAll)}</td>` +
          `<td style="color:#38BDF8;">${fmt(totAll)}</td>` +
          `</tr>`;
      }

      function _todayIso() {
        const d = new Date();
        return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
      }

      function shiftTimeframe(dir) {
        const baseStr = dateInput.value || (lastHistData && lastHistData.date) || _todayIso();
        const parts = baseStr.split('-').map(Number);
        const dt = new Date(parts[0], (parts[1] || 1) - 1, parts[2] || 1);
        if (histMode === 'daily_30') {
          dt.setMonth(dt.getMonth() + dir);
        } else if (histMode === 'range_7' || histMode === 'daily_7') {
          dt.setDate(dt.getDate() + dir * 7);
        } else {
          dt.setDate(dt.getDate() + dir);
        }
        const todayStr = _todayIso();
        const nextStr = `${dt.getFullYear()}-${String(dt.getMonth() + 1).padStart(2, '0')}-${String(dt.getDate()).padStart(2, '0')}`;
        dateInput.value = nextStr > todayStr ? todayStr : nextStr;
        fetchHistory();
      }

      async function fetchHistory() {
        try {
          let apiMode = 'intraday';
          let extra = '';
          if (histMode === 'range_7') {
            apiMode = 'range';
            extra = '&days=7';
          } else if (histMode === 'daily_7') {
            apiMode = 'daily';
            extra = '&limit=7';
          } else if (histMode === 'daily_30') {
            apiMode = 'daily';
            extra = '&limit=30';
          }
          const dateParam = dateInput.value ? `&date=${encodeURIComponent(dateInput.value)}` : '';
          const res = await fetch(`${sdk.apiBase}/history?mode=${encodeURIComponent(apiMode)}${extra}${dateParam}`);
          if (!res.ok) return;
          const data = await res.json();
          if (data.ok) {
            if (!dateInput.value && data.date) {
              dateInput.value = data.date;
            }
            if (ledgerTitle) {
              ledgerTitle.textContent = data.cost_ledger && data.cost_ledger.days && data.cost_ledger.days.length
                ? `Gas Cost Ledger (${data.cost_ledger.days.length}d ending ${data.date || ''})`
                : 'Gas Cost Ledger';
            }
            drawChart(data);
            renderCostLedger(data.cost_ledger || {});
          }
        } catch (e) {
          console.error('Gas history fetch error:', e);
        }
      }

      modeSelect.addEventListener('change', () => {
        histMode = modeSelect.value || 'intraday';
        fetchHistory();
      });
      dateInput.addEventListener('change', fetchHistory);
      prevBtn.addEventListener('click', () => shiftTimeframe(-1));
      nextBtn.addEventListener('click', () => shiftTimeframe(1));
      refreshHistBtn.addEventListener('click', fetchHistory);

      // --- Applied Tariffs & Change History ---
      const histListEl = container.querySelector('#gas-tariff-history-list');
      const histNameEl = container.querySelector('#gas-hist-name');
      const histDateEl = container.querySelector('#gas-hist-date');
      const histRateEl = container.querySelector('#gas-hist-rate');
      const histScEl = container.querySelector('#gas-hist-sc');
      const histAddBtn = container.querySelector('#gas-hist-add-btn');
      histDateEl.value = _todayIso();

      function renderTariffHistory(items) {
        if (!Array.isArray(items) || items.length === 0) {
          histListEl.innerHTML = '<div style="padding:10px 12px;border-radius:8px;background:rgba(15,23,42,0.55);border:1px solid #26344D;font-size:12px;color:#94A3B8;">No dated tariff changes recorded yet (using active rate from ⚙ Settings).</div>';
          return;
        }
        const today = _todayIso();
        const ordered = [...items].sort((a, b) => String(a.effective_from || '').localeCompare(String(b.effective_from || '')));
        const originalId = ordered[0].id;
        let activeId = ordered[0].id;
        for (const item of ordered) {
          if (String(item.effective_from || '') <= today) activeId = item.id;
        }
        const displayList = [...ordered].reverse();
        histListEl.innerHTML = displayList.map((h) => {
          const eff = String(h.effective_from || '') <= '1970-01-01' ? 'Initial (Baseline)' : h.effective_from;
          let statusHtml = '<span class="pill" style="font-size:10.5px;">Historical</span>';
          if (h.id === activeId) {
            statusHtml = '<span class="pill ok" style="font-size:10.5px;">Active</span>';
          } else if (String(h.effective_from || '') > today) {
            statusHtml = '<span class="pill warn" style="font-size:10.5px;">Scheduled</span>';
          }
          const actionHtml = h.id === originalId
            ? '<span style="font-size:11px;color:#64748B;">Original</span>'
            : `<button class="btn" data-del-th="${escapeHtml(h.id)}" type="button" style="padding:3px 8px;font-size:11px;color:#FCA5A5;border-color:#7F1D1D;">🗑 Remove</button>`;
          return `
            <div style="padding:10px 12px;border-radius:8px;background:rgba(15,23,42,0.55);border:1px solid #26344D;font-size:12px;">
              <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:4px;flex-wrap:wrap;">
                <div style="display:flex;align-items:center;gap:8px;">
                  <span style="font-weight:600;color:#F1F5F9;">From ${escapeHtml(eff)}</span>
                  ${statusHtml}
                </div>
                ${actionHtml}
              </div>
              <div style="color:#94A3B8;line-height:1.5;">
                <div><b style="color:#FB923C;">🔥 ${escapeHtml(h.name)}</b>: ${Number(h.unit_rate_p).toFixed(4).replace(/\.?0+$/, '')}p/kWh</div>
                <div>Standing Charge: ${Number(h.standing_charge_p).toFixed(4).replace(/\.?0+$/, '')}p/day</div>
              </div>
            </div>
          `;
        }).join('');
        histListEl.querySelectorAll('[data-del-th]').forEach((btn) => {
          btn.addEventListener('click', async () => {
            const id = btn.getAttribute('data-del-th');
            const res = await fetch(`${sdk.apiBase}/tariff-history/${encodeURIComponent(id)}`, { method: 'DELETE' });
            if (res.ok) {
              const d = await res.json();
              renderTariffHistory(d.tariff_history || []);
              rateInput.value = d.unit_rate_p;
              scInput.value = d.standing_charge_p;
              await Promise.all([fetchSummary(), fetchHistory()]);
            }
          });
        });
      }

      async function loadTariffHistory() {
        try {
          const res = await fetch(`${sdk.apiBase}/tariff-history`);
          if (res.ok) {
            const d = await res.json();
            renderTariffHistory(d.tariff_history || []);
          }
        } catch (e) {
          console.error('Gas tariff history error:', e);
        }
      }

      histAddBtn.addEventListener('click', async () => {
        const name = (histNameEl.value || '').trim() || 'Gas Tariff';
        const effective_from = histDateEl.value;
        const unit_rate_p = Number(histRateEl.value);
        const standing_charge_p = Number(histScEl.value);
        if (!effective_from || Number.isNaN(unit_rate_p) || Number.isNaN(standing_charge_p)) return;
        const res = await fetch(`${sdk.apiBase}/tariff-history`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ name, effective_from, unit_rate_p, standing_charge_p }),
        });
        if (res.ok) {
          const d = await res.json();
          renderTariffHistory(d.tariff_history || []);
          rateInput.value = d.unit_rate_p;
          scInput.value = d.standing_charge_p;
          await Promise.all([fetchSummary(), fetchHistory()]);
        }
      });

      // --- Tariff Comparison (What-If Calculator) ---
      const cmpPresetsEl = container.querySelector('#gas-cmp-presets');
      const cmpRegionEl = container.querySelector('#gas-cmp-region');
      const cmpRefreshBtn = container.querySelector('#gas-cmp-refresh-btn');
      const cmpDaysEl = container.querySelector('#gas-cmp-days');
      const cmpSelBtn = container.querySelector('#gas-cmp-sel-btn');
      const cmpAllBtn = container.querySelector('#gas-cmp-all-btn');
      const cmpCNameEl = container.querySelector('#gas-cmp-cname');
      const cmpCRateEl = container.querySelector('#gas-cmp-crate');
      const cmpCScEl = container.querySelector('#gas-cmp-csc');
      const cmpSaveBtn = container.querySelector('#gas-cmp-save-btn');
      const cmpTbody = container.querySelector('#gas-cmp-tbody');
      const cmpSubEl = container.querySelector('#gas-cmp-sub');
      let cmpCatalog = [];

      async function loadComparePresets(forceRefresh = false) {
        try {
          const regParam = cmpRegionEl.value ? `region=${encodeURIComponent(cmpRegionEl.value)}&` : '';
          const res = await fetch(`${sdk.apiBase}/tariff-compare/presets?${regParam}refresh=${forceRefresh ? 'true' : 'false'}`);
          if (!res.ok) return;
          const d = await res.json();
          if (d.regions && cmpRegionEl.options.length === 0) {
            cmpRegionEl.innerHTML = Object.entries(d.regions)
              .map(([k, v]) => `<option value="${escapeHtml(k)}">Region ${escapeHtml(k)} — ${escapeHtml(v)}</option>`)
              .join('');
          }
          if (d.gsp_region) cmpRegionEl.value = d.gsp_region;
          const presets = Array.isArray(d.presets) ? d.presets : [];
          const saved = Array.isArray(d.saved) ? d.saved : [];
          cmpCatalog = [...presets.map((p) => ({ ...p, custom: false })), ...saved.map((s) => ({ ...s, custom: true }))];
          if (cmpCatalog.length === 0) {
            cmpPresetsEl.innerHTML = `<span style="color:#F59E0B;">${escapeHtml(d.api_error || 'No live Octopus Gas tariffs returned.')}</span>`;
            return;
          }
          cmpPresetsEl.innerHTML = cmpCatalog.map((item, idx) => `
            <label style="display:flex;align-items:center;justify-content:space-between;gap:6px;cursor:pointer;">
              <span>
                <input type="checkbox" data-cmp-id="${escapeHtml(item.id)}" ${idx === 0 ? 'checked' : ''} style="margin-right:6px;" />
                <b>${escapeHtml(item.name)}</b>
                <span style="color:#94A3B8;font-size:11px;">(${Number(item.unit_rate_p).toFixed(2)}p / ${Number(item.standing_charge_p).toFixed(2)}p)</span>
              </span>
              ${item.custom ? `<button class="btn" data-del-cmp="${escapeHtml(item.id)}" type="button" style="padding:1px 6px;font-size:10px;color:#FCA5A5;">✕</button>` : ''}
            </label>
          `).join('');
          cmpPresetsEl.querySelectorAll('[data-del-cmp]').forEach((btn) => {
            btn.addEventListener('click', async (ev) => {
              ev.preventDefault();
              const id = btn.getAttribute('data-del-cmp');
              await fetch(`${sdk.apiBase}/tariff-compare/saved/${encodeURIComponent(id)}`, { method: 'DELETE' });
              loadComparePresets();
            });
          });
        } catch (e) {
          console.error('Gas compare presets error:', e);
        }
      }

      cmpSaveBtn.addEventListener('click', async () => {
        const name = (cmpCNameEl.value || '').trim() || 'Custom Gas Quote';
        const unit_rate_p = Number(cmpCRateEl.value);
        const standing_charge_p = Number(cmpCScEl.value);
        if (Number.isNaN(unit_rate_p) || Number.isNaN(standing_charge_p)) return;
        const res = await fetch(`${sdk.apiBase}/tariff-compare/saved`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ id: 'custom', name, unit_rate_p, standing_charge_p }),
        });
        if (res.ok) {
          cmpCNameEl.value = '';
          await loadComparePresets();
        }
      });

      async function runGasComparison(compareAll) {
        const days = Number(cmpDaysEl.value || 30);
        const candidates = [];
        if (!compareAll) {
          cmpPresetsEl.querySelectorAll('input[type="checkbox"]:checked').forEach((cb) => {
            const id = cb.getAttribute('data-cmp-id');
            const found = cmpCatalog.find((x) => x.id === id);
            if (found) {
              candidates.push({
                id: found.id,
                name: found.name,
                unit_rate_p: found.unit_rate_p,
                standing_charge_p: found.standing_charge_p,
                product_code: found.product_code || '',
                tariff_code: found.tariff_code || '',
                is_tracker: Boolean(found.is_tracker),
                is_variable: Boolean(found.is_variable),
              });
            }
          });
          if (cmpCRateEl.value !== '' && cmpCScEl.value !== '') {
            candidates.push({
              id: 'custom_inline',
              name: (cmpCNameEl.value || '').trim() || 'Custom Quote',
              unit_rate_p: Number(cmpCRateEl.value),
              standing_charge_p: Number(cmpCScEl.value),
            });
          }
          if (candidates.length === 0) {
            cmpTbody.innerHTML = '<tr><td colspan="8" style="text-align:center;color:#F59E0B;">Check at least 1 preset or enter a custom quote above.</td></tr>';
            return;
          }
        }
        const res = await fetch(`${sdk.apiBase}/tariff-compare`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ days, region: cmpRegionEl.value || '', candidates, compare_all: compareAll }),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok || !data.ok) {
          cmpTbody.innerHTML = `<tr><td colspan="8" style="text-align:center;color:#F59E0B;">${escapeHtml(data.error || 'Comparison failed')}</td></tr>`;
          return;
        }
        const skippedList = Array.isArray(data.skipped) ? data.skipped : [];
        const skippedNote = skippedList.length
          ? ` • Skipped ${skippedList.length} without historic rates for full period (${skippedList.join(', ')})`
          : '';
        cmpSubEl.textContent = `Simulated ${data.days} days (${data.start_date} → ${data.end_date}, ${Number(data.total_kwh).toFixed(1)} kWh total)${skippedNote}`;
        const fmt = (v) => `${Number(v) < 0 ? '-' : ''}£${Math.abs(Number(v || 0)).toFixed(2)}`;
        cmpTbody.innerHTML = (data.results || []).map((r) => {
          const diffColor = r.is_baseline ? '#94A3B8' : (r.diff_gbp < 0 ? '#34D399' : (r.diff_gbp > 0 ? '#F87171' : '#94A3B8'));
          const diffPrefix = r.diff_gbp > 0 ? '+' : '';
          return `<tr style="${r.is_baseline ? 'background:rgba(30,41,59,0.55);font-weight:700;' : ''}">` +
            `<td>${escapeHtml(r.name)}</td>` +
            `<td>${Number(r.unit_rate_p).toFixed(2)}p / ${Number(r.standing_charge_p).toFixed(2)}p</td>` +
            `<td>${fmt(r.unit_cost_gbp)}</td>` +
            `<td>${fmt(r.standing_gbp)}</td>` +
            `<td><b>${fmt(r.total_cost_gbp)}</b></td>` +
            `<td>${fmt(r.avg_per_day_gbp)}</td>` +
            `<td style="color:${diffColor};font-weight:700;">${r.is_baseline ? 'Baseline' : `${diffPrefix}${fmt(r.diff_gbp)}`}</td>` +
            `<td style="color:${diffColor};font-weight:700;">${r.is_baseline ? '—' : `${diffPrefix}${fmt(r.est_annual_diff_gbp)}/yr`}</td>` +
            `</tr>`;
        }).join('');
      }

      cmpRegionEl.addEventListener('change', () => loadComparePresets(false));
      cmpRefreshBtn.addEventListener('click', () => loadComparePresets(true));
      cmpSelBtn.addEventListener('click', () => runGasComparison(false));
      cmpAllBtn.addEventListener('click', () => runGasComparison(true));

      loadConfig();
      loadTariffHistory();
      loadComparePresets();
      fetchSummary();
      fetchHistory();
      refreshTimer = setInterval(() => {
        fetchSummary();
        fetchHistory();
      }, 300000);

      this._unmount = () => {
        if (refreshTimer) clearInterval(refreshTimer);
        refreshTimer = null;
      };
      this._onActivate = () => {
        if (lastHistData) drawChart(lastHistData, null);
        else fetchHistory();
      };
    },
    onActivate() {
      if (typeof this._onActivate === 'function') this._onActivate();
    },
    unmount() {
      if (typeof this._unmount === 'function') this._unmount();
    },
  };
})();
