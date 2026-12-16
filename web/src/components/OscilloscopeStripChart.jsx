import React, { useState, useEffect, useRef, useMemo } from 'react';
import { Play, Pause, Trash2, Download, Activity } from 'lucide-react';
import { createTranslator } from '../i18n/translations';

/**
 * Real-Time Rolling Strip Chart Graph (Oscilloscope Widget)
 * - Auto-resets traces whenever `selectedPort` changes (zero cross-machine trace bleed)
 * - Right-aligns samples to the 'Now' edge with real elapsed-time X-axis labels
 * - Handles dual-heater/dual-boiler models (TB1 + TB2) and displays a clear protocol
 *   notice on Smart Connect (@TF:-only) devices where numeric temps/flow are not exposed.
 */
function OscilloscopeStripChart({
  theme,
  lang = 'en',
  liveData,
  selectedPort = '',
  maxSamples = 60,
}) {
  const t = useMemo(() => createTranslator(lang), [lang]);
  const [series, setSeries] = useState({
    tb1: [],
    tb2: [],
    flow: [],
    times: [],
  });
  const [isPaused, setIsPaused] = useState(false);
  const [canvasSize, setCanvasSize] = useState({ w: 0, h: 0, dpr: 1 });

  const canvasRef = useRef(null);
  const tb1Data = series.tb1;
  const tb2Data = series.tb2;
  const flowData = series.flow;
  const sampleTimes = series.times;

  // Extract latest readings & capabilities
  const telem = liveData?.telemetry || {};
  const caps = liveData?.capabilities || {};
  const protocol = liveData?.protocol || caps.protocol || '';
  const currentTb1 = telem.heater_coffee_c != null ? Number(telem.heater_coffee_c) : null;
  const currentTb2 = telem.heater_steam_c != null ? Number(telem.heater_steam_c) : null;
  const hasFlowmeter = caps.has_flowmeter !== false;
  const currentFlow = hasFlowmeter
    ? (telem.flow_rate_ml_s != null ? Number(telem.flow_rate_ml_s) : 0.0)
    : null;
  const hasTb2 = Boolean(caps.has_steam_temp || telem.is_dual_heater);
  const isNumericUnsupported = Boolean(
    protocol &&
    caps.has_coffee_temp === false &&
    caps.has_flowmeter === false
  );

  // Track canvas container dimensions via ResizeObserver (avoids per-tick backing store reallocation)
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;

    const updateSize = () => {
      const rect = canvas.getBoundingClientRect();
      const dpr = window.devicePixelRatio || 1;
      const w = Math.max(0, rect.width);
      const h = Math.max(0, rect.height);
      const targetW = Math.round(w * dpr);
      const targetH = Math.round(h * dpr);
      if (canvas.width !== targetW) canvas.width = targetW;
      if (canvas.height !== targetH) canvas.height = targetH;
      setCanvasSize((prev) =>
        prev.w === w && prev.h === h && prev.dpr === dpr ? prev : { w, h, dpr }
      );
    };

    updateSize();
    if (typeof ResizeObserver !== 'undefined') {
      const observer = new ResizeObserver(updateSize);
      observer.observe(canvas);
      window.addEventListener('resize', updateSize);
      return () => {
        observer.disconnect();
        window.removeEventListener('resize', updateSize);
      };
    }
    window.addEventListener('resize', updateSize);
    return () => window.removeEventListener('resize', updateSize);
  }, []);

  // Auto-clear rolling buffers whenever the user switches ports / machines
  useEffect(() => {
    setSeries({ tb1: [], tb2: [], flow: [], times: [] });
  }, [selectedPort]);

  // Append new sample on each liveData update in a single batched state update
  useEffect(() => {
    if (isPaused || currentTb1 === null) return;
    const nowMs = Date.now();
    const trim = (arr, item) => {
      const next = [...arr, item];
      return next.length > maxSamples ? next.slice(next.length - maxSamples) : next;
    };

    setSeries((prev) => ({
      tb1: trim(prev.tb1, currentTb1),
      tb2: trim(prev.tb2, currentTb2),
      flow: trim(prev.flow, currentFlow),
      times: trim(prev.times, nowMs),
    }));
  }, [liveData, isPaused, currentTb1, currentTb2, currentFlow, maxSamples]);

  const handleClear = () => {
    setSeries({ tb1: [], tb2: [], flow: [], times: [] });
  };

  const handleExportCSV = () => {
    if (tb1Data.length === 0) return;
    const header = hasFlowmeter
      ? 'Sample_Index,Timestamp_ISO,Elapsed_Sec,TB1_Coffee_C,TB2_Steam_C,Flow_Rate_ml_s\n'
      : 'Sample_Index,Timestamp_ISO,Elapsed_Sec,TB1_Coffee_C,TB2_Steam_C\n';
    const lastMs = sampleTimes[sampleTimes.length - 1] || Date.now();
    const rows = tb1Data
      .map((t1, i) => {
        const tsMs = sampleTimes[i] || lastMs;
        const secAgo = Math.round((lastMs - tsMs) / 1000);
        const t2 = tb2Data[i] ?? '';
        if (hasFlowmeter) {
          const fl = flowData[i] ?? 0;
          return `${i},${new Date(tsMs).toISOString()},-${secAgo}s,${t1},${t2},${fl}`;
        }
        return `${i},${new Date(tsMs).toISOString()},-${secAgo}s,${t1},${t2}`;
      })
      .join('\n');

    const blob = new Blob([header + rows], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `spectra_stripchart_${new Date().toISOString().replace(/[:.]/g, '-')}.csv`;
    a.click();
    URL.revokeObjectURL(url);
  };

  // High-DPI Canvas Rendering (uses cached dimensions without reallocating canvas.width/height per tick)
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;

    const dpr = canvasSize.dpr || window.devicePixelRatio || 1;
    let w = canvasSize.w;
    let h = canvasSize.h;
    if (!w || !h) {
      const rect = canvas.getBoundingClientRect();
      w = rect.width;
      h = rect.height;
      const targetW = Math.round(w * dpr);
      const targetH = Math.round(h * dpr);
      if (canvas.width !== targetW) canvas.width = targetW;
      if (canvas.height !== targetH) canvas.height = targetH;
    }
    if (!w || !h) return;

    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    // Background
    ctx.fillStyle = theme.canvasBg || '#070B10';
    ctx.fillRect(0, 0, w, h);

    const padLeft = 46;
    const padRight = 20;
    const padTop = 26;
    const padBottom = 26;
    const plotW = Math.max(10, w - padLeft - padRight);
    const plotH = Math.max(10, h - padTop - padBottom);

    const tempMin = 20.0;
    const tempMax = 160.0;
    const tempSteps = [20, 60, 90, 110, 140, 160];

    // Shaded nominal brew target band (90°C - 95°C)
    const brewY1 = padTop + (1.0 - (95 - tempMin) / (tempMax - tempMin)) * plotH;
    const brewY2 = padTop + (1.0 - (90 - tempMin) / (tempMax - tempMin)) * plotH;
    ctx.fillStyle = 'rgba(16, 185, 129, 0.12)';
    ctx.fillRect(padLeft, brewY1, plotW, brewY2 - brewY1);

    ctx.font = '9.5px monospace';
    ctx.textAlign = 'right';
    ctx.textBaseline = 'middle';

    tempSteps.forEach((tVal) => {
      const normY = 1.0 - (tVal - tempMin) / (tempMax - tempMin);
      const gy = padTop + normY * plotH;

      ctx.strokeStyle = tVal === 90 ? 'rgba(16, 185, 129, 0.4)' : (theme.gridColor || 'rgba(255,255,255,0.08)');
      ctx.lineWidth = tVal === 90 ? 1.5 : 1;
      ctx.beginPath();
      ctx.moveTo(padLeft, gy);
      ctx.lineTo(padLeft + plotW, gy);
      ctx.stroke();

      ctx.fillStyle = tVal === 90 ? '#10B981' : (theme.textMuted || '#6c7086');
      ctx.fillText(`${tVal}°C`, padLeft - 6, gy);
    });

    // Dynamic Time Window Axis (computed from real sample timestamps, right-aligned to 'Now')
    const nPts = tb1Data.length;
    const nowLabel = t('oscNow');
    let spanSec = 50;
    if (sampleTimes.length >= 2) {
      const actualSpan = Math.max(5, Math.round((sampleTimes[sampleTimes.length - 1] - sampleTimes[0]) / 1000));
      spanSec = nPts >= maxSamples ? actualSpan : Math.max(actualSpan, 50);
    }
    const timeLabels = [
      `-${spanSec}s`,
      `-${Math.round(spanSec * 0.8)}s`,
      `-${Math.round(spanSec * 0.6)}s`,
      `-${Math.round(spanSec * 0.4)}s`,
      `-${Math.round(spanSec * 0.2)}s`,
      nowLabel,
    ];
    ctx.textAlign = 'center';
    ctx.font = '9.5px monospace';
    timeLabels.forEach((label, i) => {
      const gx = padLeft + (i / 5.0) * plotW;

      ctx.strokeStyle = theme.gridColor || 'rgba(255,255,255,0.08)';
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(gx, padTop);
      ctx.lineTo(gx, padTop + plotH);
      ctx.stroke();

      ctx.fillStyle = label === nowLabel ? (theme.textPrimary || '#FCEE09') : (theme.textMuted || '#6c7086');
      ctx.fillText(label, gx, h - 10);
    });

    // Empty or Unsupported Protocol state
    if (nPts === 0) {
      ctx.textAlign = 'left';
      ctx.font = 'bold 10px monospace';
      ctx.fillStyle = '#f38ba8';
      ctx.fillText('■ TB1: ---', padLeft, 14);

      ctx.fillStyle = '#fab387';
      ctx.fillText(hasTb2 ? '■ TB2: ---' : t('oscTb2Single'), padLeft + 110, 14);

      ctx.fillStyle = hasFlowmeter ? '#74c7ec' : (theme.textMuted || '#6c7086');
      ctx.fillText(
        hasFlowmeter ? `${t('oscFlowPrefix')} ---` : `${t('oscFlowPrefix')} N/A`,
        padLeft + 260,
        14
      );

      ctx.textAlign = 'center';
      ctx.fillStyle = isNumericUnsupported ? '#FBBF24' : (theme.textMuted || '#6c7086');
      ctx.font = isNumericUnsupported ? 'bold 11px monospace' : '11px monospace';
      if (isNumericUnsupported) {
        ctx.fillText(t('oscUnsupportedTitle'), padLeft + plotW / 2, padTop + plotH / 2 - 8);
        ctx.fillStyle = theme.textMuted || '#94A3B8';
        ctx.font = '10px monospace';
        ctx.fillText(t('oscUnsupportedSub'), padLeft + plotW / 2, padTop + plotH / 2 + 10);
      } else {
        ctx.fillText(t('oscAwaiting'), padLeft + plotW / 2, padTop + plotH / 2);
      }
      return;
    }

    // Right-align samples to 'Now' (right edge) so traces scroll leftward naturally
    const total = Math.max(2, maxSamples);
    const ptX = (idx) => {
      const offsetFromRight = nPts - 1 - idx;
      return padLeft + plotW - (offsetFromRight / (total - 1)) * plotW;
    };

    const ptYTemp = (val) => {
      const clamped = Math.max(tempMin, Math.min(tempMax, val));
      const norm = 1.0 - (clamped - tempMin) / (tempMax - tempMin);
      return padTop + norm * plotH;
    };

    const ptYFlow = (fl) => {
      const clamped = Math.max(0.0, Math.min(10.0, fl));
      const norm = 1.0 - (clamped / 10.0) * 0.35;
      return padTop + norm * plotH;
    };

    // 1. Water Flow Rate Curve (Cyan / Dashed)
    if (hasFlowmeter && flowData.length > 0) {
      ctx.strokeStyle = '#74c7ec';
      ctx.lineWidth = 1.8;
      ctx.setLineDash([4, 2]);
      ctx.beginPath();
      let flowStarted = false;
      flowData.forEach((fl, idx) => {
        if (fl == null) return;
        const x = ptX(idx);
        const y = ptYFlow(fl);
        if (!flowStarted) {
          ctx.moveTo(x, y);
          flowStarted = true;
        } else {
          ctx.lineTo(x, y);
        }
      });
      ctx.stroke();
      ctx.setLineDash([]);
    }

    // 2. TB2 Steam/Instant Boiler Curve (Orange)
    if (hasTb2 && tb2Data.length > 0) {
      ctx.strokeStyle = '#fab387';
      ctx.lineWidth = 2.0;
      ctx.beginPath();
      let started = false;
      tb2Data.forEach((t2, idx) => {
        if (t2 == null) return;
        const x = ptX(idx);
        const y = ptYTemp(t2);
        if (!started) {
          ctx.moveTo(x, y);
          started = true;
        } else {
          ctx.lineTo(x, y);
        }
      });
      ctx.stroke();
    }

    // 3. TB1 Coffee Boiler Curve (Pink / Theme Primary)
    if (tb1Data.length > 0) {
      ctx.strokeStyle = theme.primary || '#f38ba8';
      ctx.lineWidth = 2.5;
      ctx.beginPath();
      tb1Data.forEach((t1, idx) => {
        const x = ptX(idx);
        const y = ptYTemp(t1);
        if (idx === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      });
      ctx.stroke();
    }

    // Latest Value Dots at 'Now' right edge
    const lx = ptX(nPts - 1);
    const lastTb1 = tb1Data[nPts - 1];
    const lastTb2 = hasTb2 ? tb2Data[nPts - 1] : null;
    const lastFlow = flowData[nPts - 1];

    if (lastTb1 != null) {
      ctx.fillStyle = theme.primary || '#f38ba8';
      ctx.beginPath();
      ctx.arc(lx, ptYTemp(lastTb1), 4, 0, Math.PI * 2);
      ctx.fill();
    }

    if (lastTb2 != null) {
      ctx.fillStyle = '#fab387';
      ctx.beginPath();
      ctx.arc(lx, ptYTemp(lastTb2), 4, 0, Math.PI * 2);
      ctx.fill();
    }

    // Top Legend HUD Header
    ctx.textAlign = 'left';
    ctx.font = 'bold 10px monospace';

    ctx.fillStyle = theme.primary || '#f38ba8';
    ctx.fillText(`■ TB1: ${lastTb1 != null ? lastTb1.toFixed(1) : '---'}°C`, padLeft, 14);

    ctx.fillStyle = '#fab387';
    if (hasTb2 && lastTb2 != null) {
      ctx.fillText(`■ TB2: ${lastTb2.toFixed(1)}°C`, padLeft + 115, 14);
    } else {
      ctx.fillText(t('oscTb2Single'), padLeft + 115, 14);
    }

    ctx.fillStyle = hasFlowmeter ? '#74c7ec' : (theme.textMuted || '#6c7086');
    ctx.fillText(
      hasFlowmeter
        ? `${t('oscFlowPrefix')} ${lastFlow != null ? lastFlow.toFixed(1) : '---'} ml/s`
        : `${t('oscFlowPrefix')} N/A`,
      padLeft + 275,
      14
    );
  }, [tb1Data, tb2Data, flowData, sampleTimes, canvasSize, theme, hasTb2, hasFlowmeter, isNumericUnsupported, maxSamples, lang, t]);

  return (
    <div className={`p-3 border rounded ${theme.surfaceClass} space-y-2`}>
      {/* Title & Control Bar */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-gray-800 pb-1.5 text-xs">
        <div className="flex items-center space-x-2">
          <span className="font-bold text-gray-200 uppercase tracking-wider flex items-center space-x-1.5">
            <Activity className="w-4 h-4 text-emerald-400" />
            <span>{t('oscTitle')}</span>
          </span>
          <span className="text-[10px] text-gray-500 font-mono">
            {t('oscAxes')}
          </span>
        </div>

        <div className="flex items-center space-x-1.5">
          <button
            onClick={() => setIsPaused(!isPaused)}
            className={`px-2 py-0.5 rounded text-[11px] font-bold font-mono flex items-center space-x-1 ${
              isPaused
                ? 'bg-amber-600 text-white'
                : 'bg-emerald-950/80 text-emerald-300 border border-emerald-600'
            }`}
          >
            {isPaused ? <Play className="w-3 h-3" /> : <Pause className="w-3 h-3" />}
            <span>{isPaused ? t('btnResume') : t('btnPause')}</span>
          </button>

          <button
            onClick={handleClear}
            className="px-2 py-0.5 rounded text-[11px] font-bold font-mono bg-gray-800 hover:bg-gray-700 text-gray-300 flex items-center space-x-1"
          >
            <Trash2 className="w-3 h-3" />
            <span>{t('btnClear')}</span>
          </button>

          <button
            onClick={handleExportCSV}
            disabled={tb1Data.length === 0}
            className="px-2 py-0.5 rounded text-[11px] font-bold font-mono bg-purple-950/80 hover:bg-purple-900 text-purple-200 border border-purple-700 flex items-center space-x-1 disabled:opacity-40"
          >
            <Download className="w-3 h-3" />
            <span>CSV</span>
          </button>
        </div>
      </div>

      {/* Canvas */}
      <div className="relative">
        <canvas
          ref={canvasRef}
          className="w-full h-[220px] block rounded"
        />
        {isPaused && (
          <div className="absolute top-2 right-2 px-2 py-0.5 rounded bg-amber-600/90 text-white text-[10px] font-bold font-mono">
            {t('oscPausedBadge')}
          </div>
        )}
      </div>
    </div>
  );
}

export default React.memo(OscilloscopeStripChart);
