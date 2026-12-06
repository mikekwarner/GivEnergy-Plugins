(function () {
  window.GivPlugins = window.GivPlugins || {};

  function escapeHtml(str) {
    return String(str ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function getHouseLoadW(payload) {
    if (!payload) return null;
    const inv = payload.inverter || {};
    const evc = payload.ev_charger || {};
    const totalLoad = Number(inv.p_load_demand || 0);
    const evcLoad = evc.present ? Number(evc.charge_power_w || evc.power_w || 0) : 0;
    return Math.max(0, totalLoad - evcLoad);
  }

  function resolveClientTapoUrl(tapoUrl) {
    if (!tapoUrl) return null;
    try {
      const parsed = new URL(tapoUrl);
      if (parsed.hostname === '127.0.0.1' || parsed.hostname === 'localhost' || parsed.hostname === '0.0.0.0') {
        const port = parsed.port || '8000';
        const host = window.location.hostname || parsed.hostname;
        return `http://${host}:${port}/`;
      }
      return parsed.href;
    } catch (_) {
      return tapoUrl;
    }
  }

  window.GivPlugins.tapo_plugs = {
    mount(container, sdk) {
      let lastSummary = null;
      let latestHouseW = getHouseLoadW(sdk.getLatestTelemetry());
      let pollTimer = null;
      let showSettings = false;

      container.innerHTML = `
        <div class="panel" id="tapo-plugin-panel">
          <div class="panel-header">
            <div>
              <div class="panel-title">🔌 Tapo Smart Plugs — Load Breakdown</div>
              <div class="panel-sub" id="tapo-sub">Connecting to Tapo Plug Monitoring…</div>
            </div>
            <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
              <span class="pill" id="tapo-status-pill">Loading…</span>
              <a class="btn" id="tapo-open-link" href="#" target="_blank" rel="noopener noreferrer" style="display:none;text-decoration:none;">↗ Open Tapo Monitor</a>
              <button class="btn" id="tapo-cfg-btn" type="button" title="Configure internal Bridge URL">⚙</button>
            </div>
          </div>

          <div id="tapo-cfg-box" style="display:none;margin-bottom:14px;padding:12px;border-radius:10px;background:rgba(15,23,42,0.7);border:1px solid #2E3F5E;">
            <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;">
              <label style="font-size:12.5px;color:#94A3B8;">Tapo Monitor URL:</label>
              <input id="tapo-url-input" type="text" placeholder="http://127.0.0.1:8000"
                style="flex:1;min-width:220px;padding:6px 10px;border-radius:6px;border:1px solid #2E3F5E;background:#090D16;color:#F1F5F9;font-family:monospace;font-size:12.5px;" />
              <button class="btn" id="tapo-save-btn" type="button">Save</button>
            </div>
          </div>

          <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:10px;margin-bottom:14px;">
            <div style="padding:12px;border-radius:10px;background:rgba(15,23,42,0.55);border:1px solid #26344D;">
              <div style="font-size:11.5px;color:#94A3B8;">Monitored Plugs</div>
              <div id="tapo-kpi-plugs" style="font-size:20px;font-weight:700;color:#38BDF8;">— W</div>
            </div>
            <div style="padding:12px;border-radius:10px;background:rgba(15,23,42,0.55);border:1px solid #26344D;">
              <div style="font-size:11.5px;color:#94A3B8;">House Load (GivEnergy)</div>
              <div id="tapo-kpi-house" style="font-size:20px;font-weight:700;color:#8B5CF6;">— W</div>
            </div>
            <div style="padding:12px;border-radius:10px;background:rgba(15,23,42,0.55);border:1px solid #26344D;">
              <div style="font-size:11.5px;color:#94A3B8;">Unmonitored / Other</div>
              <div id="tapo-kpi-other" style="font-size:20px;font-weight:700;color:#F59E0B;">— W</div>
            </div>
            <div style="padding:12px;border-radius:10px;background:rgba(15,23,42,0.55);border:1px solid #26344D;">
              <div style="font-size:11.5px;color:#94A3B8;">Plugs Today</div>
              <div id="tapo-kpi-kwh" style="font-size:20px;font-weight:700;color:#10B981;">— kWh</div>
            </div>
          </div>

          <div id="tapo-devices-list" style="display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:10px;"></div>

          <div style="margin-top:16px;padding-top:14px;border-top:1px solid #26344D;">
            <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:8px;">
              <div style="font-size:13.5px;font-weight:700;color:#F1F5F9;">Historic Analytics — Plugs vs House Load</div>
              <div style="display:flex;gap:6px;flex-wrap:wrap;">
                <button class="btn" data-tapo-hist="intraday" type="button" style="padding:4px 10px;font-size:11.5px;background:#1D4ED8;border-color:#3B82F6;">Today</button>
                <button class="btn" data-tapo-hist="range" type="button" style="padding:4px 10px;font-size:11.5px;">7 Days</button>
                <button class="btn" data-tapo-hist="daily" type="button" style="padding:4px 10px;font-size:11.5px;">Daily (30d)</button>
              </div>
            </div>
            <div id="tapo-hist-legend" style="display:flex;gap:12px;flex-wrap:wrap;font-size:11.5px;color:#94A3B8;margin-bottom:8px;">
              <span><span style="display:inline-block;width:9px;height:9px;border-radius:2px;background:#38BDF8;margin-right:5px;"></span>Monitored Plugs (Total)</span>
              <span><span style="display:inline-block;width:9px;height:9px;border-radius:2px;background:#8B5CF6;margin-right:5px;"></span>House Load (GivEnergy)</span>
              <span><span style="display:inline-block;width:9px;height:9px;border-radius:2px;background:#F59E0B;margin-right:5px;"></span>Unmonitored / Other</span>
            </div>
            <div style="position:relative;width:100%;min-height:540px;">
              <canvas id="tapo-hist-canvas" style="width:100%;height:540px;display:block;cursor:crosshair;"></canvas>
              <div class="chart-tooltip" id="tapo-hist-tooltip" style="position:absolute;pointer-events:none;background:rgba(15,22,36,0.95);border:1px solid #334155;border-radius:8px;padding:8px 10px;font-size:11.5px;color:#F8FAFC;box-shadow:0 8px 24px rgba(0,0,0,0.5);display:none;z-index:20;min-width:165px;"></div>
              <div id="tapo-hist-empty" style="display:none;position:absolute;inset:0;align-items:center;justify-content:center;color:#94A3B8;font-size:12.5px;">Collecting historic samples…</div>
            </div>
            <div id="tapo-hist-breakdown" style="display:grid;grid-template-columns:repeat(auto-fill,minmax(200px,1fr));gap:8px;margin-top:10px;"></div>

            <div style="margin-top:16px;padding-top:14px;border-top:1px solid #26344D;">
              <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;margin-bottom:8px;">
                <div style="font-size:13.5px;font-weight:700;color:#F1F5F9;">Tapo Plug Cost Ledger (Last 30 Days)</div>
                <div id="tapo-cost-rate-sub" style="font-size:11.5px;color:#94A3B8;">Calculating from active GivEnergy import tariff…</div>
              </div>
              <div class="data-table-wrap" style="max-height:420px;overflow:auto;">
                <table class="data-table">
                  <thead id="tapo-cost-thead"></thead>
                  <tbody id="tapo-cost-tbody">
                    <tr><td style="text-align:center;color:#94A3B8;">Loading plug cost ledger…</td></tr>
                  </tbody>
                  <tfoot id="tapo-cost-tfoot"></tfoot>
                </table>
              </div>
            </div>
          </div>
        </div>
      `;

      const cfgBtn = container.querySelector('#tapo-cfg-btn');
      const cfgBox = container.querySelector('#tapo-cfg-box');
      const urlInput = container.querySelector('#tapo-url-input');
      const saveBtn = container.querySelector('#tapo-save-btn');

      cfgBtn.addEventListener('click', () => {
        showSettings = !showSettings;
        cfgBox.style.display = showSettings ? 'block' : 'none';
      });

      saveBtn.addEventListener('click', async () => {
        const tapo_url = urlInput.value.trim();
        if (!tapo_url) return;
        try {
          const res = await fetch(`${sdk.apiBase}/config`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ tapo_url }),
          });
          if (res.ok) {
            showSettings = false;
            cfgBox.style.display = 'none';
            await fetchSummary();
          }
        } catch (e) {
          console.error('Failed to save Tapo URL:', e);
        }
      });

      function render() {
        const houseEl = container.querySelector('#tapo-kpi-house');
        const plugsEl = container.querySelector('#tapo-kpi-plugs');
        const otherEl = container.querySelector('#tapo-kpi-other');
        const kwhEl = container.querySelector('#tapo-kpi-kwh');
        const pill = container.querySelector('#tapo-status-pill');
        const sub = container.querySelector('#tapo-sub');
        const listEl = container.querySelector('#tapo-devices-list');
        const openLink = container.querySelector('#tapo-open-link');

        houseEl.textContent = latestHouseW !== null ? `${Math.round(latestHouseW)} W` : '— W';

        if (!lastSummary) return;

        if (!urlInput.value && lastSummary.tapo_url) {
          urlInput.value = lastSummary.tapo_url;
        }

        const clientUrl = resolveClientTapoUrl(lastSummary.tapo_url);
        if (clientUrl) {
          openLink.href = clientUrl;
          openLink.style.display = 'inline-flex';
        } else {
          openLink.style.display = 'none';
        }

        if (!lastSummary.ok) {
          pill.className = 'pill warn';
          pill.textContent = 'Bridge Offline';
          sub.textContent = lastSummary.error || `Cannot reach ${lastSummary.tapo_url}`;
          plugsEl.textContent = '— W';
          otherEl.textContent = '— W';
          kwhEl.textContent = '— kWh';
          listEl.innerHTML = '';
          return;
        }

        const plugsW = Number(lastSummary.total_power_w || 0);
        const todayKwh = Number(lastSummary.today_energy_wh || 0) / 1000.0;
        pill.className = 'pill ok';
        pill.textContent = `${lastSummary.online_count}/${lastSummary.devices.length} Online`;
        sub.textContent = clientUrl ? `Tapo Monitor: ${clientUrl}` : `Source: ${lastSummary.tapo_url}`;

        plugsEl.textContent = `${Math.round(plugsW)} W`;
        kwhEl.textContent = `${todayKwh.toFixed(2)} kWh`;

        if (latestHouseW !== null) {
          const otherW = Math.max(0, latestHouseW - plugsW);
          const pct = latestHouseW > 0 ? Math.min(100, Math.round((plugsW / latestHouseW) * 100)) : 0;
          otherEl.textContent = `${Math.round(otherW)} W (${100 - pct}%)`;
        } else {
          otherEl.textContent = '— W';
        }

        const sorted = [...lastSummary.devices].sort((a, b) => (Number(b.power_w) || 0) - (Number(a.power_w) || 0));
        listEl.innerHTML = sorted.map((d) => {
          const online = Boolean(d.online);
          const isOn = Boolean(d.is_on);
          const pw = typeof d.power_w === 'number' ? `${Math.round(d.power_w)} W` : '—';
          const kwh = typeof d.today_energy_wh === 'number' ? `${(d.today_energy_wh / 1000).toFixed(2)} kWh` : '—';
          const badgeColor = !online ? '#64748B' : (isOn ? '#10B981' : '#F59E0B');
          const badgeText = !online ? 'Offline' : (isOn ? 'ON' : 'OFF');
          return `
            <div style="padding:10px 12px;border-radius:10px;background:rgba(15,23,42,0.55);border:1px solid #26344D;display:flex;justify-content:space-between;align-items:center;gap:8px;">
              <div style="min-width:0;">
                <div style="font-weight:600;font-size:13px;color:#F1F5F9;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${escapeHtml(d.name || d.ip)}</div>
                <div style="font-size:11.5px;color:#94A3B8;">
                  <span style="color:${badgeColor};font-weight:600;">${badgeText}</span>
                  · Today: ${kwh}
                </div>
              </div>
              <div style="display:flex;align-items:center;gap:8px;flex-shrink:0;">
                <span style="font-size:15px;font-weight:700;color:#38BDF8;">${pw}</span>
                ${online ? `<button class="btn" data-plug-id="${escapeHtml(d.id)}" data-plug-name="${escapeHtml(d.name || d.ip)}" data-next-on="${!isOn}" type="button" style="padding:4px 8px;font-size:11.5px;">${isOn ? 'Off' : 'On'}</button>` : ''}
              </div>
            </div>
          `;
        }).join('');

        listEl.querySelectorAll('button[data-plug-id]').forEach((btn) => {
          btn.addEventListener('click', async () => {
            const devId = btn.getAttribute('data-plug-id');
            const plugName = btn.getAttribute('data-plug-name') || devId;
            const nextOn = btn.getAttribute('data-next-on') === 'true';
            if (!nextOn) {
              const ok = window.confirm(
                `Turn OFF "${plugName}"?\n\nTurning off a plug may cut power to computers, appliances, or other equipment.`
              );
              if (!ok) return;
            }
            btn.disabled = true;
            try {
              await fetch(`${sdk.apiBase}/devices/${encodeURIComponent(devId)}/power`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ on: nextOn }),
              });
              await fetchSummary();
            } catch (e) {
              console.error('Toggle failed:', e);
            } finally {
              btn.disabled = false;
            }
          });
        });
      }

      async function fetchSummary() {
        try {
          const res = await fetch(`${sdk.apiBase}/summary`);
          if (res.ok) {
            lastSummary = await res.json();
            render();
            const intervalMs = Math.max(2000, Number(lastSummary.poll_interval_s || 5) * 1000);
            if (pollTimer) clearTimeout(pollTimer);
            pollTimer = setTimeout(fetchSummary, intervalMs);
          }
        } catch (e) {
          console.error('Tapo summary fetch error:', e);
          pollTimer = setTimeout(fetchSummary, 5000);
        }
      }

      let histMode = 'intraday';
      let lastHistData = null;
      let histHoverState = null;
      const hiddenSeries = new Set();
      const PLUG_COLORS = ['#22D3EE', '#F472B6', '#34D399', '#FB923C', '#A78BFA', '#FACC15', '#60A5FA', '#E879F9'];
      const histCanvas = container.querySelector('#tapo-hist-canvas');
      const histTooltip = container.querySelector('#tapo-hist-tooltip');
      const histLegend = container.querySelector('#tapo-hist-legend');
      const histEmpty = container.querySelector('#tapo-hist-empty');
      const histBreakdown = container.querySelector('#tapo-hist-breakdown');
      const costRateSub = container.querySelector('#tapo-cost-rate-sub');
      const costThead = container.querySelector('#tapo-cost-thead');
      const costTbody = container.querySelector('#tapo-cost-tbody');
      const costTfoot = container.querySelector('#tapo-cost-tfoot');
      const histBtns = container.querySelectorAll('button[data-tapo-hist]');

      function renderLegend(plugDefs) {
        if (!histLegend) return;
        const baseItems = [
          { key: 'total', label: 'Monitored Plugs (Total)', color: '#38BDF8' },
          { key: 'house', label: 'House Load (GivEnergy)', color: '#8B5CF6' },
          { key: 'other', label: 'Unmonitored / Other', color: '#F59E0B' },
          ...plugDefs.map((p) => ({ key: `plug:${p.id}`, label: p.name, color: p.color })),
        ];
        histLegend.innerHTML = baseItems.map((it) => {
          const off = hiddenSeries.has(it.key);
          return `<span data-legend-key="${escapeHtml(it.key)}" style="cursor:pointer;user-select:none;opacity:${off ? '0.4' : '1'};text-decoration:${off ? 'line-through' : 'none'};">` +
            `<span style="display:inline-block;width:9px;height:9px;border-radius:2px;background:${it.color};margin-right:5px;"></span>${escapeHtml(it.label)}</span>`;
        }).join('');
        histLegend.querySelectorAll('[data-legend-key]').forEach((el) => {
          el.addEventListener('click', () => {
            const k = el.getAttribute('data-legend-key');
            if (!k) return;
            if (hiddenSeries.has(k)) hiddenSeries.delete(k); else hiddenSeries.add(k);
            if (lastHistData) drawHistoryChart(lastHistData, null);
          });
        });
      }

      histBtns.forEach((b) => {
        b.addEventListener('click', () => {
          histMode = b.getAttribute('data-tapo-hist') || 'intraday';
          histBtns.forEach((other) => {
            const active = other === b;
            other.style.background = active ? '#1D4ED8' : '';
            other.style.borderColor = active ? '#3B82F6' : '';
          });
          fetchHistory();
        });
      });

      function drawHistoryChart(data, hoverIdx = null) {
        lastHistData = data;
        histHoverState = null;
        const dpr = window.devicePixelRatio || 1;
        const rect = histCanvas.getBoundingClientRect();
        const w = Math.max(300, Math.round(rect.width));
        const h = 540;
        if (histCanvas.width !== w * dpr || histCanvas.height !== h * dpr) {
          histCanvas.width = w * dpr;
          histCanvas.height = h * dpr;
        }
        const ctx = histCanvas.getContext('2d');
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        ctx.clearRect(0, 0, w, h);

        const pad = { l: 46, r: 12, t: 12, b: 24 };
        const cw = w - pad.l - pad.r;
        const ch = h - pad.t - pad.b;

        if (histMode === 'daily') {
          const days = [...((data.tapo && data.tapo.days) || [])].reverse();
          if (days.length === 0) {
            histEmpty.style.display = 'flex';
            renderLegend([]);
            return;
          }
          histEmpty.style.display = 'none';
          const plugMap = new Map();
          days.forEach((d) => {
            for (const [id, info] of Object.entries(d.per_device || {})) {
              if (!plugMap.has(id)) {
                plugMap.set(id, { id, name: (info && info.name) || id, color: PLUG_COLORS[plugMap.size % PLUG_COLORS.length] });
              }
            }
          });
          const plugDefs = [...plugMap.values()];
          renderLegend(plugDefs);

          const givByDate = new Map((data.givenergy || []).map((d) => [d.date_str, d]));
          const maxKwh = Math.max(
            1,
            ...days.map((d) => Math.max(Number(d.total_energy_wh || 0) / 1000, Number((givByDate.get(d.date_str) || {}).consumption_kwh || 0)))
          );
          ctx.strokeStyle = 'rgba(148,163,184,0.14)';
          ctx.fillStyle = '#94A3B8';
          ctx.font = '10.5px sans-serif';
          for (let i = 0; i <= 4; i++) {
            const y = pad.t + (ch * i) / 4;
            ctx.beginPath(); ctx.moveTo(pad.l, y); ctx.lineTo(w - pad.r, y); ctx.stroke();
            ctx.fillText(`${(maxKwh * (1 - i / 4)).toFixed(1)}k`, 4, y + 4);
          }
          const slotW = cw / days.length;
          const barW = Math.max(5, Math.min(20, slotW * 0.36));
          const barEntries = [];
          days.forEach((d, idx) => {
            const cx = pad.l + idx * slotW + slotW / 2;
            const tKwh = Number(d.total_energy_wh || 0) / 1000;
            const g = givByDate.get(d.date_str);
            const gKwh = g ? Number(g.consumption_kwh || 0) : null;
            if (hoverIdx === idx) {
              ctx.fillStyle = 'rgba(148,163,184,0.12)';
              ctx.fillRect(pad.l + idx * slotW, pad.t, slotW, ch);
            }
            if (gKwh !== null && !hiddenSeries.has('house')) {
              const gh = (gKwh / maxKwh) * ch;
              ctx.fillStyle = '#8B5CF6';
              ctx.fillRect(cx - barW - 1, pad.t + ch - gh, barW, gh);
            }
            if (!hiddenSeries.has('total')) {
              const th = (tKwh / maxKwh) * ch;
              ctx.fillStyle = '#38BDF8';
              ctx.fillRect(gKwh !== null ? cx + 1 : cx - barW / 2, pad.t + ch - th, barW, th);
            }
            if (days.length <= 14 || idx % Math.ceil(days.length / 8) === 0) {
              ctx.fillStyle = '#94A3B8';
              ctx.fillText(d.date_str.slice(5), cx - 14, h - 6);
            }
            const perPlug = plugDefs.map((p) => {
              const info = (d.per_device || {})[p.id];
              return { name: p.name, color: p.color, kwh: info ? Number(info.energy_wh || 0) / 1000 : 0 };
            });
            barEntries.push({ x: cx, date_str: d.date_str, tKwh, gKwh, perPlug });
          });
          histHoverState = { mode: 'daily', w, h, pad, slotW, entries: barEntries };
          return;
        }

        const series = (data.tapo && data.tapo.series) || [];
        if (series.length === 0) {
          histEmpty.style.display = 'flex';
          renderLegend([]);
          return;
        }
        histEmpty.style.display = 'none';

        const plugMap = new Map();
        series.forEach((pt) => {
          for (const [id, info] of Object.entries(pt.per_device || {})) {
            if (!plugMap.has(id)) {
              plugMap.set(id, { id, name: (info && info.name) || id, color: PLUG_COLORS[plugMap.size % PLUG_COLORS.length] });
            }
          }
        });
        const plugDefs = [...plugMap.values()];
        renderLegend(plugDefs);

        const givByEpoch = new Map((data.givenergy || []).map((pt) => [Number(pt.epoch), pt]));
        const merged = series.map((pt) => {
          const b60 = Math.floor(pt.epoch / 60) * 60;
          const b300 = Math.floor(pt.epoch / 300) * 300;
          const g = givByEpoch.get(pt.epoch) ?? givByEpoch.get(b60) ?? givByEpoch.get(b300) ?? null;
          const plugsW = Number(pt.total_power_w || 0);
          const houseW = g !== null ? Math.max(0, Number(g.home_w || 0) - Number(g.evc_w || 0)) : null;
          const otherW = houseW !== null ? Math.max(0, houseW - plugsW) : null;
          const perPlug = {};
          for (const p of plugDefs) {
            const info = (pt.per_device || {})[p.id];
            perPlug[p.id] = info ? Number(info.power_w || 0) : 0;
          }
          return { epoch: pt.epoch, plugsW, houseW, otherW, perPlug };
        });

        const maxVal = Math.max(
          100,
          ...merged.map((m) => Math.max(
            hiddenSeries.has('total') ? 0 : m.plugsW,
            (!hiddenSeries.has('house') && m.houseW !== null) ? m.houseW : 0,
            ...plugDefs.filter((p) => !hiddenSeries.has(`plug:${p.id}`)).map((p) => m.perPlug[p.id] || 0)
          ))
        );
        ctx.strokeStyle = 'rgba(148,163,184,0.14)';
        ctx.fillStyle = '#94A3B8';
        ctx.font = '10.5px sans-serif';
        for (let i = 0; i <= 4; i++) {
          const y = pad.t + (ch * i) / 4;
          ctx.beginPath(); ctx.moveTo(pad.l, y); ctx.lineTo(w - pad.r, y); ctx.stroke();
          ctx.fillText(`${Math.round(maxVal * (1 - i / 4))}W`, 4, y + 4);
        }
        const xAt = (i) => pad.l + (merged.length === 1 ? cw / 2 : (i / (merged.length - 1)) * cw);
        const yAt = (v) => pad.t + ch - (Math.min(maxVal, Math.max(0, v)) / maxVal) * ch;

        if (merged.some((m) => m.houseW !== null)) {
          if (!hiddenSeries.has('house')) {
            ctx.strokeStyle = '#8B5CF6';
            ctx.lineWidth = 2;
            ctx.beginPath();
            let started = false;
            merged.forEach((m, i) => {
              if (m.houseW === null) return;
              const x = xAt(i), y = yAt(m.houseW);
              if (!started) { ctx.moveTo(x, y); started = true; } else ctx.lineTo(x, y);
            });
            ctx.stroke();
          }

          if (!hiddenSeries.has('other')) {
            ctx.strokeStyle = '#F59E0B';
            ctx.lineWidth = 1.4;
            ctx.setLineDash([4, 4]);
            ctx.beginPath();
            let started = false;
            merged.forEach((m, i) => {
              if (m.otherW === null) return;
              const x = xAt(i), y = yAt(m.otherW);
              if (!started) { ctx.moveTo(x, y); started = true; } else ctx.lineTo(x, y);
            });
            ctx.stroke();
            ctx.setLineDash([]);
          }
        }

        if (!hiddenSeries.has('total')) {
          ctx.strokeStyle = '#38BDF8';
          ctx.lineWidth = 2;
          ctx.beginPath();
          merged.forEach((m, i) => {
            const x = xAt(i), y = yAt(m.plugsW);
            if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
          });
          ctx.stroke();
          ctx.lineTo(xAt(merged.length - 1), pad.t + ch);
          ctx.lineTo(xAt(0), pad.t + ch);
          ctx.closePath();
          ctx.fillStyle = 'rgba(56,189,248,0.10)';
          ctx.fill();
        }

        plugDefs.forEach((p) => {
          if (hiddenSeries.has(`plug:${p.id}`)) return;
          ctx.strokeStyle = p.color;
          ctx.lineWidth = 1.6;
          ctx.beginPath();
          merged.forEach((m, i) => {
            const x = xAt(i), y = yAt(m.perPlug[p.id] || 0);
            if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
          });
          ctx.stroke();
        });

        if (hoverIdx !== null && merged[hoverIdx]) {
          const hx = xAt(hoverIdx);
          const hm = merged[hoverIdx];
          ctx.strokeStyle = 'rgba(241,245,249,0.4)';
          ctx.lineWidth = 1;
          ctx.beginPath();
          ctx.moveTo(hx, pad.t);
          ctx.lineTo(hx, pad.t + ch);
          ctx.stroke();

          if (!hiddenSeries.has('total')) {
            ctx.fillStyle = '#38BDF8';
            ctx.beginPath();
            ctx.arc(hx, yAt(hm.plugsW), 4, 0, Math.PI * 2);
            ctx.fill();
          }
          if (hm.houseW !== null && !hiddenSeries.has('house')) {
            ctx.fillStyle = '#8B5CF6';
            ctx.beginPath();
            ctx.arc(hx, yAt(hm.houseW), 4, 0, Math.PI * 2);
            ctx.fill();
          }
          plugDefs.forEach((p) => {
            if (hiddenSeries.has(`plug:${p.id}`)) return;
            ctx.fillStyle = p.color;
            ctx.beginPath();
            ctx.arc(hx, yAt(hm.perPlug[p.id] || 0), 3.2, 0, Math.PI * 2);
            ctx.fill();
          });
        }

        const labels = Math.min(5, merged.length);
        ctx.fillStyle = '#94A3B8';
        for (let i = 0; i < labels; i++) {
          const idx = labels === 1 ? 0 : Math.round((i / (labels - 1)) * (merged.length - 1));
          const dt = new Date(merged[idx].epoch * 1000);
          const txt = histMode === 'range'
            ? `${dt.getMonth() + 1}/${dt.getDate()} ${String(dt.getHours()).padStart(2, '0')}:00`
            : `${String(dt.getHours()).padStart(2, '0')}:${String(dt.getMinutes()).padStart(2, '0')}`;
          ctx.fillText(txt, Math.max(pad.l, Math.min(w - 58, xAt(idx) - 14)), h - 6);
        }
        histHoverState = { mode: 'line', w, h, pad, cw, entries: merged, plugDefs, xAt };
      }

      histCanvas.addEventListener('mousemove', (ev) => {
        if (!histHoverState || !lastHistData) return;
        const rect = histCanvas.getBoundingClientRect();
        const mx = ev.clientX - rect.left;
        const my = ev.clientY - rect.top;
        const st = histHoverState;

        let idx = -1;
        let anchorX = mx;
        let html = '';

        if (st.mode === 'daily') {
          idx = Math.floor((mx - st.pad.l) / st.slotW);
          if (idx < 0 || idx >= st.entries.length) {
            histTooltip.style.display = 'none';
            return;
          }
          const e = st.entries[idx];
          anchorX = e.x;
          const plugRows = [...(e.perPlug || [])]
            .sort((a, b) => b.kwh - a.kwh)
            .map((p) => `<div style="color:${p.color};">${escapeHtml(p.name)}: <b>${p.kwh.toFixed(2)} kWh</b></div>`)
            .join('');
          html = `<div style="font-weight:700;margin-bottom:4px;color:#F8FAFC;">${escapeHtml(e.date_str)}</div>` +
            `<div style="color:#38BDF8;">Monitored Plugs: <b>${e.tKwh.toFixed(2)} kWh</b></div>` +
            (e.gKwh !== null ? `<div style="color:#8B5CF6;">House Consumption: <b>${e.gKwh.toFixed(2)} kWh</b></div>` : '') +
            (plugRows ? `<div style="border-top:1px solid #334155;margin-top:4px;padding-top:4px;">${plugRows}</div>` : '');
        } else {
          if (st.entries.length === 0) return;
          const ratio = st.entries.length === 1 ? 0 : Math.max(0, Math.min(1, (mx - st.pad.l) / st.cw));
          idx = Math.round(ratio * (st.entries.length - 1));
          const m = st.entries[idx];
          anchorX = st.xAt(idx);
          const dt = new Date(m.epoch * 1000);
          const ts = `${dt.getFullYear()}-${String(dt.getMonth() + 1).padStart(2, '0')}-${String(dt.getDate()).padStart(2, '0')} ${String(dt.getHours()).padStart(2, '0')}:${String(dt.getMinutes()).padStart(2, '0')}`;
          const plugRows = (st.plugDefs || [])
            .map((p) => ({ name: p.name, color: p.color, w: m.perPlug[p.id] || 0 }))
            .sort((a, b) => b.w - a.w)
            .map((p) => `<div style="color:${p.color};">${escapeHtml(p.name)}: <b>${Math.round(p.w)} W</b></div>`)
            .join('');
          html = `<div style="font-weight:700;margin-bottom:4px;color:#F8FAFC;">${ts}</div>` +
            `<div style="color:#38BDF8;">Monitored Plugs: <b>${Math.round(m.plugsW)} W</b></div>` +
            (m.houseW !== null ? `<div style="color:#8B5CF6;">House Load: <b>${Math.round(m.houseW)} W</b></div>` : '') +
            (m.otherW !== null ? `<div style="color:#F59E0B;">Unmonitored: <b>${Math.round(m.otherW)} W</b></div>` : '') +
            (plugRows ? `<div style="border-top:1px solid #334155;margin-top:4px;padding-top:4px;">${plugRows}</div>` : '');
        }

        drawHistoryChart(lastHistData, idx);
        histTooltip.innerHTML = html;
        histTooltip.style.display = 'block';
        const tipW = histTooltip.offsetWidth || 180;
        const leftPos = anchorX + 14 + tipW > st.w ? Math.max(4, anchorX - tipW - 14) : anchorX + 14;
        const topPos = Math.max(8, Math.min(st.h - 90, my - 24));
        histTooltip.style.left = `${leftPos}px`;
        histTooltip.style.top = `${topPos}px`;
      });

      histCanvas.addEventListener('mouseleave', () => {
        histTooltip.style.display = 'none';
        if (lastHistData) drawHistoryChart(lastHistData, null);
      });

      function renderBreakdown(dailyList) {
        const totals = new Map();
        for (const day of dailyList || []) {
          for (const [id, info] of Object.entries(day.per_device || {})) {
            const cur = totals.get(id) || { name: info.name || id, wh: 0 };
            cur.wh += Number(info.energy_wh || 0);
            totals.set(id, cur);
          }
        }
        const sorted = [...totals.values()].sort((a, b) => b.wh - a.wh);
        const grand = sorted.reduce((acc, x) => acc + x.wh, 0);
        if (!sorted.length || grand <= 0) {
          histBreakdown.innerHTML = '';
          return;
        }
        histBreakdown.innerHTML = sorted.map((item) => {
          const pct = Math.round((item.wh / grand) * 100);
          return `
            <div style="padding:8px 10px;border-radius:8px;background:rgba(15,23,42,0.55);border:1px solid #26344D;">
              <div style="display:flex;justify-content:space-between;font-size:12px;margin-bottom:5px;">
                <span style="font-weight:600;color:#F1F5F9;">${escapeHtml(item.name)}</span>
                <span style="color:#94A3B8;">${(item.wh / 1000).toFixed(2)} kWh (${pct}%)</span>
              </div>
              <div style="height:5px;border-radius:999px;background:#1E293B;overflow:hidden;">
                <div style="height:100%;width:${pct}%;background:linear-gradient(90deg,#38BDF8,#3B82F6);"></div>
              </div>
            </div>
          `;
        }).join('');
      }

      function renderCostTable(ledger) {
        if (!costThead || !costTbody || !costTfoot) return;
        const days = Array.isArray(ledger && ledger.days) ? ledger.days : [];
        const sym = (ledger && ledger.currency_symbol) || '£';
        const rateP = Number((ledger && ledger.import_rate_p) || 0);
        const label = (ledger && ledger.import_label) || '';
        const fmtMoney = (v) => `${sym}${Number(v || 0).toFixed(2)}`;

        if (costRateSub) {
          costRateSub.textContent = rateP > 0
            ? `Active Import Rate: ${rateP.toFixed(2)}p/kWh${label ? ` (${label})` : ''}`
            : 'Configure an import tariff in Costs & Tariffs to calculate plug electricity costs';
        }

        if (days.length === 0) {
          costThead.innerHTML = '';
          costTbody.innerHTML = '<tr><td style="text-align:center;color:#94A3B8;">No daily Tapo history recorded yet.</td></tr>';
          costTfoot.innerHTML = '';
          return;
        }

        const plugTotals = new Map();
        for (const d of days) {
          for (const [id, info] of Object.entries(d.per_device || {})) {
            const cur = plugTotals.get(id) || { id, name: (info && info.name) || id, wh: 0 };
            cur.wh += Number((info && info.energy_wh) || 0);
            plugTotals.set(id, cur);
          }
        }
        const plugCols = [...plugTotals.values()].sort((a, b) => b.wh - a.wh);

        costThead.innerHTML = `<tr>` +
          `<th>Date</th>` +
          plugCols.map((p) => `<th title="${escapeHtml(p.name)}">${escapeHtml(p.name)}</th>`).join('') +
          `<th>Net Cost</th>` +
          `<th>Total Cost</th>` +
          `</tr>`;

        const rowCosts = days.map((d) => {
          const perDev = d.per_device || {};
          let netCost = 0;
          const cells = plugCols.map((p) => {
            const info = perDev[p.id];
            const kwh = info ? Number(info.energy_wh || 0) / 1000.0 : 0;
            const cost = (info && typeof info.cost_gbp === 'number')
              ? Number(info.cost_gbp)
              : (kwh * rateP) / 100.0;
            netCost += cost;
            return { id: p.id, kwh, cost };
          });
          return { date_str: d.date_str, cells, netCost };
        });

        // Cumulative running total from oldest row up to each row
        const runningTotals = new Array(rowCosts.length);
        let cum = 0;
        for (let i = rowCosts.length - 1; i >= 0; i--) {
          cum += rowCosts[i].netCost;
          runningTotals[i] = cum;
        }

        costTbody.innerHTML = rowCosts.map((r, idx) => {
          return `<tr>` +
            `<td><b>${escapeHtml(r.date_str)}</b></td>` +
            r.cells.map((c) => `<td title="${c.kwh.toFixed(2)} kWh">${fmtMoney(c.cost)}</td>`).join('') +
            `<td><b>${fmtMoney(r.netCost)}</b></td>` +
            `<td style="color:#38BDF8;"><b>${fmtMoney(runningTotals[idx])}</b></td>` +
            `</tr>`;
        }).join('');

        const colTotals = plugCols.map((p) => {
          let kwh = 0;
          let cost = 0;
          for (const r of rowCosts) {
            const found = r.cells.find((c) => c.id === p.id);
            if (found) { kwh += found.kwh; cost += found.cost; }
          }
          return { kwh, cost };
        });
        const grandNet = rowCosts.reduce((acc, r) => acc + r.netCost, 0);

        costTfoot.innerHTML = `<tr style="font-weight:700;background:rgba(15,23,42,0.8);">` +
          `<td>Total (${days.length}d)</td>` +
          colTotals.map((ct) => `<td title="${ct.kwh.toFixed(2)} kWh">${fmtMoney(ct.cost)}</td>`).join('') +
          `<td>${fmtMoney(grandNet)}</td>` +
          `<td style="color:#38BDF8;">${fmtMoney(grandNet)}</td>` +
          `</tr>`;
      }

      async function fetchHistory() {
        try {
          const res = await fetch(`${sdk.apiBase}/history?mode=${encodeURIComponent(histMode)}`);
          if (res.ok) {
            const data = await res.json();
            if (data.ok) {
              drawHistoryChart(data);
              renderBreakdown(data.daily_plugs || []);
              renderCostTable(data.cost_ledger || {});
            }
          }
        } catch (e) {
          console.error('Tapo history fetch error:', e);
        }
      }

      sdk.onTelemetry((payload) => {
        latestHouseW = getHouseLoadW(payload);
        render();
      });

      fetchSummary();
      fetchHistory();
      setInterval(fetchHistory, 60000);

      this._onActivate = () => {
        if (lastHistData) drawHistoryChart(lastHistData, null);
        else fetchHistory();
      };
    },
    onActivate() {
      if (typeof this._onActivate === 'function') this._onActivate();
    },
  };
})();
