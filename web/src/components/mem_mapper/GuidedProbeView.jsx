import React, { useState, useEffect, useRef, useCallback } from 'react';
import {
  Activity,
  AlertTriangle,
  CheckCircle2,
  Plus,
  RefreshCw,
  ShieldOff,
  SkipForward,
  Sparkles,
  Play,
  Square,
  Sliders,
  ArrowLeftRight,
  UploadCloud,
  ExternalLink,
} from 'lucide-react';
import { safeExternalUrl } from '../../utils/urlSafety';

function GuidedProbeView({
  theme,
  lang = 'en',
  selectedPort,
  machineModel = '',
  efCode = '',
  aiEnabled = false,
  aiModel = '',
  onToggleAi = null,
  beginAiWork = null,
  endAiWork = null,
  onHardwareBusyChange = null,
  onStatusMessage = null,
}) {
  // Catalog & persisted sensor_map
  const [components, setComponents] = useState([]);
  const [sensorMap, setSensorMap] = useState({});
  const [skippedIds, setSkippedIds] = useState({});
  const [selectedCompId, setSelectedCompId] = useState('drip_tray');
  const [customInput, setCustomInput] = useState('');
  const [resolvedEf, setResolvedEf] = useState(efCode || '');
  const [resolvedModel, setResolvedModel] = useState(machineModel || '');

  // Probe config
  const [targetCycles, setTargetCycles] = useState(3);
  const [includeEepromLatch, setIncludeEepromLatch] = useState(false);
  const [eepromBlock, setEepromBlock] = useState('2'); // 0x0020..0x002F
  const [autoLockEnabled, setAutoLockEnabled] = useState(true);

  // Active probe state
  const [stage, setStage] = useState('idle'); // idle | calibrating | listening | live_test
  const [session, setSession] = useState(null);
  const [calibrationInfo, setCalibrationInfo] = useState(null);
  const [liveActivity, setLiveActivity] = useState(null);
  const [zeroChangePrompt, setZeroChangePrompt] = useState(false);
  const [autoLockProgress, setAutoLockProgress] = useState(0);
  const [isBusyAction, setIsBusyAction] = useState(false);

  // Candidate & Live Test state
  const [selectedCandidateIdx, setSelectedCandidateIdx] = useState(0);
  const [invertPolarity, setInvertPolarity] = useState(false);
  const [liveTestData, setLiveTestData] = useState(null);
  const [mappingNotes, setMappingNotes] = useState('');
  const [isSaving, setIsSaving] = useState(false);
  const [isContributing, setIsContributing] = useState(false);
  const [contributeNotice, setContributeNotice] = useState(null);

  // Optional Local AI Co-Pilot state
  const [aiPlanBusy, setAiPlanBusy] = useState(false);
  const [aiPlanHints, setAiPlanHints] = useState({});
  const [aiPlanSummary, setAiPlanSummary] = useState('');
  const [aiPlanError, setAiPlanError] = useState('');

  const [aiAnalyzeBusy, setAiAnalyzeBusy] = useState(false);
  const [aiAnalysis, setAiAnalysis] = useState(null);
  const [aiAnalyzeError, setAiAnalyzeError] = useState('');

  // Refs for polling & auto-lock stability
  const pollInFlightRef = useRef(false);
  const stableSigRef = useRef({ sig: '', count: 0 });
  const autoAnalyzedKeyRef = useRef('');

  const notify = useCallback(
    (msg, type = 'info') => {
      if (onStatusMessage) onStatusMessage(msg, type);
    },
    [onStatusMessage]
  );

  // Pause global /api/sensors polling whenever Guided Probe is actively talking to hardware
  useEffect(() => {
    const busy = stage === 'calibrating' || stage === 'listening' || stage === 'live_test';
    onHardwareBusyChange?.(busy);
    return () => {
      onHardwareBusyChange?.(false);
    };
  }, [stage, onHardwareBusyChange]);

  // Load initial catalog & sensor_map
  const loadProbeStatus = useCallback(async () => {
    try {
      const qs = selectedPort ? `?port=${encodeURIComponent(selectedPort)}` : '';
      const res = await fetch(`/api/mapper/probe/status${qs}`);
      const data = await res.json();
      if (data.success) {
        setComponents(Array.isArray(data.components) ? data.components : []);
        setSensorMap(data.sensor_map && typeof data.sensor_map === 'object' ? data.sensor_map : {});
        if (data.ef_code) setResolvedEf(data.ef_code);
        if (data.model_name) setResolvedModel(data.model_name);
      }
    } catch (err) {
      console.warn('Failed to load probe status:', err);
    }
  }, [selectedPort]);

  useEffect(() => {
    loadProbeStatus();
  }, [loadProbeStatus]);

  // Merge built-in catalog + any custom entries already in sensorMap
  const allComponents = React.useMemo(() => {
    const map = new Map();
    for (const c of components) {
      map.set(c.id, c);
    }
    for (const [cid, entry] of Object.entries(sensorMap || {})) {
      if (!map.has(cid)) {
        map.set(cid, {
          id: cid,
          label: entry?.label || cid.replace(/_/g, ' '),
          actuate_prompt: `Open / remove / actuate ${entry?.label || cid}`,
          restore_prompt: `Close / restore ${entry?.label || cid}`,
          present_label: 'REST',
          actuated_label: 'ACTUATED',
          category: 'custom',
        });
      }
    }
    return Array.from(map.values());
  }, [components, sensorMap]);

  const activeComp = allComponents.find((c) => c.id === selectedCompId) || allComponents[0] || null;
  const existingEntry = activeComp ? sensorMap[activeComp.id] : null;

  // Add a custom component to the queue
  const handleAddCustomComponent = () => {
    const trimmed = customInput.trim();
    if (!trimmed) return;
    const id = trimmed
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, '_')
      .replace(/^_+|_+$/g, '')
      .slice(0, 48) || 'custom_component';
    if (!allComponents.some((c) => c.id === id)) {
      setComponents((prev) => [
        ...prev,
        {
          id,
          label: trimmed,
          actuate_prompt: `Open / remove / actuate ${trimmed}`,
          restore_prompt: `Close / restore ${trimmed}`,
          present_label: 'REST',
          actuated_label: 'ACTUATED',
          category: 'custom',
        },
      ]);
    }
    setSelectedCompId(id);
    setCustomInput('');
    setStage('idle');
  };

  // Optional AI: Tailor Checklist
  const handleAiTailorChecklist = async () => {
    if (!aiEnabled) {
      if (onToggleAi) {
        onToggleAi(true);
        notify('Enabling Local AI — click Tailor Checklist once runtime is ready.', 'info');
      } else {
        setAiPlanError('Local AI is OFF. Enable Local AI first.');
      }
      return;
    }
    setAiPlanBusy(true);
    setAiPlanError('');
    beginAiWork?.();
    try {
      const res = await fetch('/api/mapper/probe/ai_plan', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          machine_model: resolvedModel || machineModel || '',
          ef_code: resolvedEf || efCode || '',
          sensor_map: sensorMap,
          components: allComponents,
          model: aiModel || '',
          lang,
        }),
      });
      const data = await res.json();
      if (!res.ok || !data.success) {
        setAiPlanError(data.error || 'AI probe planning failed.');
      } else {
        if (Array.isArray(data.recommended_order) && data.recommended_order.length > 0) {
          const orderMap = new Map(data.recommended_order.map((id, i) => [id, i]));
          setComponents((prev) =>
            [...prev].sort((a, b) => (orderMap.get(a.id) ?? 999) - (orderMap.get(b.id) ?? 999))
          );
          setSelectedCompId(data.recommended_order[0]);
        }
        setAiPlanHints(data.hints || {});
        setAiPlanSummary(data.summary || '');
      }
    } catch (err) {
      setAiPlanError(err.message || 'AI probe planning failed.');
    } finally {
      setAiPlanBusy(false);
      endAiWork?.();
    }
  };

  // Optional AI: Disambiguate / Explain Candidates
  const runAiAnalyzeCandidates = useCallback(
    async (sessObj) => {
      if (!sessObj || !Array.isArray(sessObj.candidates) || sessObj.candidates.length === 0) return;
      if (!aiEnabled) {
        if (onToggleAi) {
          onToggleAi(true);
          notify('Enabling Local AI — click Analyze once runtime is ready.', 'info');
        } else {
          setAiAnalyzeError('Local AI is OFF. Enable Local AI first.');
        }
        return;
      }
      setAiAnalyzeBusy(true);
      setAiAnalyzeError('');
      beginAiWork?.();
      try {
        const res = await fetch('/api/mapper/probe/ai_analyze', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            component_id: sessObj.component_id,
            component_label: sessObj.label,
            candidates: sessObj.candidates,
            machine_model: resolvedModel || machineModel || '',
            ef_code: resolvedEf || efCode || '',
            model: aiModel || '',
            lang,
          }),
        });
        const data = await res.json();
        if (!res.ok || !data.success) {
          setAiAnalyzeError(data.error || 'AI signal analysis failed.');
        } else {
          setAiAnalysis(data);
          if (typeof data.primary_index === 'number') {
            setSelectedCandidateIdx(data.primary_index);
          }
          if (data.explanation) {
            setMappingNotes((prev) => prev || data.explanation);
          }
        }
      } catch (err) {
        setAiAnalyzeError(err.message || 'AI signal analysis failed.');
      } finally {
        setAiAnalyzeBusy(false);
        endAiWork?.();
      }
    },
    [aiEnabled, aiModel, beginAiWork, efCode, endAiWork, lang, machineModel, notify, onToggleAi, resolvedEf, resolvedModel]
  );

  // Auto-trigger AI analysis when entering live_test if Local AI is ON and (>1 candidate or analog)
  useEffect(() => {
    if (stage !== 'live_test' || !aiEnabled || !session?.candidates?.length) return;
    const hasMultiOrAnalog =
      session.candidates.length > 1 || session.candidates.some((c) => c.kind === 'analog_threshold');
    if (!hasMultiOrAnalog) return;
    const key = `${session.component_id}:${session.candidates.map((c) => c.signal_label).join(',')}`;
    if (autoAnalyzedKeyRef.current === key) return;
    autoAnalyzedKeyRef.current = key;
    runAiAnalyzeCandidates(session);
  }, [stage, aiEnabled, session, runAiAnalyzeCandidates]);

  // Start guided probe + run idle noise calibration
  const handleStartProbe = async (comp = activeComp) => {
    if (!selectedPort || !comp) {
      notify('Connect a machine serial port first.', 'warn');
      return;
    }
    setIsBusyAction(true);
    setZeroChangePrompt(false);
    setLiveActivity(null);
    setLiveTestData(null);
    setAiAnalysis(null);
    setAiAnalyzeError('');
    setInvertPolarity(false);
    setSelectedCandidateIdx(0);
    setMappingNotes('');
    autoAnalyzedKeyRef.current = '';
    stableSigRef.current = { sig: '', count: 0 };
    setAutoLockProgress(0);

    try {
      const startRes = await fetch('/api/mapper/probe/start', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          port: selectedPort,
          component_id: comp.id,
          custom_label: comp.label,
          cycles: targetCycles,
          include_eeprom_latch: includeEepromLatch,
          eeprom_block: includeEepromLatch ? eepromBlock : undefined,
        }),
      });
      const startData = await startRes.json();
      if (!startRes.ok || !startData.success) {
        notify(startData.error || 'Failed to start probe session.', 'warn');
        setStage('idle');
        return;
      }
      setSession(startData.session);
      if (startData.ef_code) setResolvedEf(startData.ef_code);
      if (startData.model_name) setResolvedModel(startData.model_name);
      setStage('calibrating');

      const calRes = await fetch('/api/mapper/probe/calibrate_noise', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ port: selectedPort, samples: 4 }),
      });
      const calData = await calRes.json();
      if (!calRes.ok || !calData.success) {
        notify(calData.error || 'Noise calibration failed.', 'warn');
        setStage('idle');
        return;
      }
      setCalibrationInfo(calData.calibration);
      setSession(calData.session);
      setStage('listening');
    } catch (err) {
      notify(err.message || 'Probe startup failed.', 'warn');
      setStage('idle');
    } finally {
      setIsBusyAction(false);
    }
  };

  // Capture current state (actuate or restore)
  const handleCaptureState = useCallback(
    async (phaseOverride = null) => {
      if (!selectedPort || !session || isBusyAction) return;
      const phase = phaseOverride || session.expected_phase;
      setIsBusyAction(true);
      stableSigRef.current = { sig: '', count: 0 };
      setAutoLockProgress(0);

      try {
        const res = await fetch('/api/mapper/probe/capture', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ port: selectedPort, phase }),
        });
        const data = await res.json();
        if (!res.ok || !data.success) {
          notify(data.error || 'Failed to capture probe state.', 'warn');
          return;
        }
        setSession(data.session);
        setLiveActivity(null);
        setZeroChangePrompt(Boolean(data.zero_changes_detected));

        if (data.complete) {
          if (Array.isArray(data.candidates) && data.candidates.length > 0) {
            setSelectedCandidateIdx(0);
            setStage('live_test');
          } else {
            setZeroChangePrompt(true);
            setStage('idle');
            notify(
              `No consistent signal isolated for ${session.label} across ${session.target_cycles} cycles. You can retry with Backup EEPROM Latch Probe or mark as Not Tracked.`,
              'warn'
            );
          }
        }
      } catch (err) {
        notify(err.message || 'Capture failed.', 'warn');
      } finally {
        setIsBusyAction(false);
      }
    },
    [selectedPort, session, isBusyAction, notify]
  );

  // Live activity polling loop during 'listening' stage
  useEffect(() => {
    if (stage !== 'listening' || !selectedPort || !session) return;
    let cancelled = false;

    const tick = async () => {
      if (cancelled || pollInFlightRef.current || isBusyAction) return;
      pollInFlightRef.current = true;
      try {
        const res = await fetch('/api/mapper/probe/poll', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ port: selectedPort }),
        });
        const data = await res.json();
        if (cancelled || !data.success) return;
        const act = data.activity;
        setLiveActivity(act);

        if (autoLockEnabled && act?.changed && act?.signature) {
          if (stableSigRef.current.sig === act.signature) {
            stableSigRef.current.count += 1;
          } else {
            stableSigRef.current = { sig: act.signature, count: 1 };
          }
          setAutoLockProgress(Math.min(100, Math.round((stableSigRef.current.count / 3) * 100)));
          if (stableSigRef.current.count >= 3) {
            stableSigRef.current = { sig: '', count: 0 };
            setAutoLockProgress(0);
            handleCaptureState(data.expected_phase);
          }
        } else {
          stableSigRef.current = { sig: '', count: 0 };
          setAutoLockProgress(0);
        }
      } catch {
        // Transient poll error; wait for next tick
      } finally {
        pollInFlightRef.current = false;
      }
    };

    const timer = setInterval(tick, 340);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [stage, selectedPort, session, autoLockEnabled, isBusyAction, handleCaptureState]);

  // Live Test polling loop during 'live_test' stage
  useEffect(() => {
    if (stage !== 'live_test' || !selectedPort || !session?.candidates?.length) return;
    let cancelled = false;

    const tick = async () => {
      if (cancelled || pollInFlightRef.current) return;
      pollInFlightRef.current = true;
      try {
        const qs = new URLSearchParams({
          port: selectedPort,
          candidate_index: String(selectedCandidateIdx),
          invert: invertPolarity ? '1' : '0',
        });
        const res = await fetch(`/api/mapper/probe/live_test?${qs.toString()}`);
        const data = await res.json();
        if (!cancelled && data.success) {
          setLiveTestData(data);
        }
      } catch {
        // Ignore transient poll error
      } finally {
        pollInFlightRef.current = false;
      }
    };

    tick();
    const timer = setInterval(tick, 320);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [stage, selectedPort, session, selectedCandidateIdx, invertPolarity]);

  // Advance to next pending component helper
  const advanceToNextPending = useCallback(
    (justFinishedId) => {
      const idx = allComponents.findIndex((c) => c.id === justFinishedId);
      for (let offset = 1; offset <= allComponents.length; offset++) {
        const cand = allComponents[(idx + offset) % allComponents.length];
        if (cand && !sensorMap[cand.id] && !skippedIds[cand.id]) {
          setSelectedCompId(cand.id);
          return;
        }
      }
    },
    [allComponents, sensorMap, skippedIds]
  );

  // Mark Skipped or Not Tracked
  const handleMarkComponent = async (status, comp = activeComp) => {
    if (!comp) return;
    setIsBusyAction(true);
    try {
      const res = await fetch('/api/mapper/probe/mark', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          port: selectedPort,
          component_id: comp.id,
          label: comp.label,
          status,
          notes: status === 'not_tracked' ? 'Marked as not tracked by machine during Guided Probe' : '',
        }),
      });
      const data = await res.json();
      if (data.success) {
        if (status === 'skipped') {
          setSkippedIds((prev) => ({ ...prev, [comp.id]: true }));
          notify(`Skipped '${comp.label}'.`, 'info');
        } else {
          if (data.sensor_map) setSensorMap(data.sensor_map);
          setSkippedIds((prev) => {
            const copy = { ...prev };
            delete copy[comp.id];
            return copy;
          });
          notify(data.message || `Marked '${comp.label}' as Not Tracked.`, 'success');
        }
        setStage('idle');
        setSession(null);
        setZeroChangePrompt(false);
        advanceToNextPending(comp.id);
      } else {
        notify(data.error || 'Failed to update component status.', 'warn');
      }
    } catch (err) {
      notify(err.message || 'Failed to mark component.', 'warn');
    } finally {
      setIsBusyAction(false);
    }
  };

  // Confirm & Save verified mapping
  const handleSaveVerified = async () => {
    if (!selectedPort || !session) return;
    setIsSaving(true);
    try {
      const res = await fetch('/api/mapper/probe/save', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          port: selectedPort,
          candidate_index: selectedCandidateIdx,
          invert_polarity: invertPolarity,
          live_tested: true,
          notes: mappingNotes.trim(),
        }),
      });
      const data = await res.json();
      if (data.success) {
        if (data.sensor_map) setSensorMap(data.sensor_map);
        setSkippedIds((prev) => {
          const copy = { ...prev };
          delete copy[session.component_id];
          return copy;
        });
        notify(data.message || `Saved verified mapping for ${session.label}.`, 'success');
        const finishedId = session.component_id;
        setStage('idle');
        setSession(null);
        setLiveTestData(null);
        advanceToNextPending(finishedId);
      } else {
        notify(data.error || 'Failed to save sensor mapping.', 'warn');
      }
    } catch (err) {
      notify(err.message || 'Save failed.', 'warn');
    } finally {
      setIsSaving(false);
    }
  };

  const handleContributeSensorMap = async () => {
    if (!sensorMap || Object.keys(sensorMap).length === 0) return;
    setIsContributing(true);
    setContributeNotice(null);
    try {
      const res = await fetch('/api/mapper/probe/contribute', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          port: selectedPort || '',
          ef_code: resolvedEf || efCode || '',
          model_name: resolvedModel || machineModel || '',
          sensor_map: sensorMap,
        }),
      });
      const data = await res.json();
      if (data.success) {
        const msg =
          data.message ||
          (lang === 'cs'
            ? 'Mapa senzorů úspěšně odeslána do Pr0xyA-91/spectra-captures.'
            : 'Sensor map contributed to Pr0xyA-91/spectra-captures.');
        setContributeNotice({ msg, error: false, url: data.url || '' });
        notify(msg, 'success');
      } else {
        const errMsg = data.error || data.message || 'Failed to contribute sensor map.';
        setContributeNotice({ msg: errMsg, error: true, url: data.url || '' });
        notify(errMsg, 'warn');
      }
    } catch (err) {
      const errMsg = `Contribute error: ${err.message}`;
      setContributeNotice({ msg: errMsg, error: true, url: '' });
      notify(errMsg, 'warn');
    } finally {
      setIsContributing(false);
    }
  };

  const verifiedCount = Object.values(sensorMap || {}).filter((e) => e?.tracked).length;
  const notTrackedCount = Object.values(sensorMap || {}).filter((e) => e && e.tracked === false).length;
  const totalMappedCount = verifiedCount + notTrackedCount;

  return (
    <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
      {/* LEFT SIDEBAR: Component Queue & Settings */}
      <div className={`lg:col-span-4 p-3.5 border ${theme.border} ${theme.panelBg} space-y-3`}>
        <div className="flex items-center justify-between border-b border-zinc-800 pb-2">
          <div>
            <div className="text-xs font-mono font-black tracking-wider text-[#00F0FF] uppercase">
              COMPONENT PROBE QUEUE
            </div>
            <div className="text-[10px] font-mono text-zinc-400">
              {resolvedEf || 'Machine'} · {verifiedCount} verified · {notTrackedCount} not tracked
            </div>
          </div>
          <button
            type="button"
            disabled={aiPlanBusy || stage !== 'idle'}
            onClick={handleAiTailorChecklist}
            title={aiEnabled ? 'Use Local AI to prioritize checklist for this machine' : 'Enable Local AI to tailor checklist'}
            className="px-2 py-1 text-[10px] font-mono font-bold bg-purple-900/50 hover:bg-purple-800/70 border border-purple-500/50 text-purple-200 rounded flex items-center gap-1 disabled:opacity-40 cursor-pointer"
          >
            <Sparkles className="w-3 h-3" />
            {aiPlanBusy ? 'Planning...' : 'AI Plan'}
          </button>
        </div>

        {aiPlanSummary && (
          <div className="p-2 text-[11px] font-mono bg-purple-950/40 border border-purple-700/50 text-purple-200 rounded">
            {aiPlanSummary}
          </div>
        )}
        {aiPlanError && (
          <div className="p-2 text-[11px] font-mono bg-rose-950/40 border border-rose-700/50 text-rose-300 rounded">
            {aiPlanError}
          </div>
        )}

        {/* Component list */}
        <div className="space-y-1 max-h-[340px] overflow-y-auto pr-1">
          {allComponents.map((comp) => {
            const entry = sensorMap[comp.id];
            const isSkipped = Boolean(skippedIds[comp.id]);
            const isSelected = activeComp?.id === comp.id;

            let badge = <span className="text-[9px] font-mono px-1.5 py-0.5 bg-zinc-800 text-zinc-400 rounded">PENDING</span>;
            if (entry?.tracked === true) {
              badge = <span className="text-[9px] font-mono px-1.5 py-0.5 bg-emerald-950/80 border border-emerald-500/50 text-emerald-300 rounded">VERIFIED</span>;
            } else if (entry?.tracked === false) {
              badge = <span className="text-[9px] font-mono px-1.5 py-0.5 bg-zinc-900 border border-zinc-600 text-zinc-400 rounded">NOT TRACKED</span>;
            } else if (isSkipped) {
              badge = <span className="text-[9px] font-mono px-1.5 py-0.5 bg-amber-950/80 border border-amber-500/50 text-amber-300 rounded">SKIPPED</span>;
            }

            return (
              <button
                key={comp.id}
                type="button"
                disabled={stage !== 'idle'}
                onClick={() => {
                  setSelectedCompId(comp.id);
                  setZeroChangePrompt(false);
                }}
                className={`w-full text-left px-2.5 py-2 border transition-all flex items-center justify-between gap-2 cursor-pointer disabled:opacity-60 ${
                  isSelected
                    ? 'bg-cyan-950/50 border-[#00F0FF] text-white'
                    : 'bg-black/30 border-zinc-800 text-zinc-300 hover:border-zinc-600'
                }`}
              >
                <div className="min-w-0">
                  <div className="text-xs font-mono font-bold truncate">{comp.label}</div>
                  {entry?.tracked && (
                    <div className="text-[10px] font-mono text-emerald-400/90 truncate">
                      {entry.kind === 'analog_threshold'
                        ? `${entry.field} (${entry.direction} ${entry.threshold})`
                        : `${entry.field}.b${entry.bit} (${entry.command})`}
                    </div>
                  )}
                  {!entry && aiPlanHints[comp.id] && (
                    <div className="text-[10px] font-mono text-purple-300/90 truncate">
                      ✦ {aiPlanHints[comp.id]}
                    </div>
                  )}
                </div>
                {badge}
              </button>
            );
          })}
        </div>

        {/* Add Custom Component */}
        <div className="flex gap-1.5 pt-1 border-t border-zinc-800">
          <input
            type="text"
            value={customInput}
            onChange={(e) => setCustomInput(e.target.value)}
            onKeyDown={(e) => e.key === 'Enter' && handleAddCustomComponent()}
            placeholder="Custom component (e.g. Aroma Cover)..."
            className="flex-1 bg-zinc-950 border border-zinc-700 px-2 py-1 text-xs font-mono text-white outline-none focus:border-[#00F0FF]"
          />
          <button
            type="button"
            onClick={handleAddCustomComponent}
            className="px-2.5 py-1 bg-zinc-800 hover:bg-zinc-700 border border-zinc-600 text-xs font-mono text-white flex items-center gap-1 cursor-pointer"
          >
            <Plus className="w-3.5 h-3.5" /> Add
          </button>
        </div>

        {/* Probe Options */}
        <div className="p-2.5 bg-black/40 border border-zinc-800 space-y-2 text-[11px] font-mono">
          <div className="flex items-center justify-between">
            <span className="text-zinc-400 flex items-center gap-1">
              <Sliders className="w-3 h-3" /> Validation Cycles
            </span>
            <div className="flex gap-1">
              {[3, 4].map((n) => (
                <button
                  key={n}
                  type="button"
                  disabled={stage !== 'idle'}
                  onClick={() => setTargetCycles(n)}
                  className={`px-2 py-0.5 border cursor-pointer ${
                    targetCycles === n
                      ? 'bg-[#00F0FF] text-black border-[#00F0FF] font-bold'
                      : 'bg-zinc-900 text-zinc-400 border-zinc-700'
                  }`}
                >
                  {n}×
                </button>
              ))}
            </div>
          </div>

          <label className="flex items-center justify-between text-zinc-300 cursor-pointer">
            <span>Auto-lock on stable change (~1s)</span>
            <input
              type="checkbox"
              checked={autoLockEnabled}
              onChange={(e) => setAutoLockEnabled(e.target.checked)}
              className="accent-[#00F0FF]"
            />
          </label>

          <label className="flex items-center justify-between text-zinc-300 cursor-pointer">
            <span>Backup EEPROM latch probe</span>
            <input
              type="checkbox"
              disabled={stage !== 'idle'}
              checked={includeEepromLatch}
              onChange={(e) => setIncludeEepromLatch(e.target.checked)}
              className="accent-[#FCEE09]"
            />
          </label>

          {includeEepromLatch && (
            <div className="flex items-center justify-between pl-2 border-l-2 border-[#FCEE09]/50">
              <span className="text-zinc-400 text-[10px]">EEPROM Block (16 words)</span>
              <select
                disabled={stage !== 'idle'}
                value={eepromBlock}
                onChange={(e) => setEepromBlock(e.target.value)}
                className="bg-zinc-950 border border-zinc-700 text-xs text-[#FCEE09] px-1.5 py-0.5"
              >
                <option value="2">Block 2 (0x0020–0x002F · Latches)</option>
                <option value="0">Block 0 (0x0000–0x000F)</option>
                <option value="1">Block 1 (0x0010–0x001F)</option>
                <option value="3">Block 3 (0x0030–0x003F)</option>
                <option value="4">Block 4 (0x0040–0x004F)</option>
              </select>
            </div>
          )}
        </div>

        {/* Community Contribution */}
        <div className="pt-1 border-t border-zinc-800 space-y-2">
          <button
            type="button"
            disabled={isContributing || stage !== 'idle' || totalMappedCount === 0}
            onClick={handleContributeSensorMap}
            title={
              totalMappedCount === 0
                ? 'Verify or mark at least one sensor first'
                : 'Upload verified sensor map to Pr0xyA-91/spectra-captures'
            }
            className="w-full px-3 py-2 text-xs font-mono font-bold uppercase tracking-wider bg-emerald-950/60 hover:bg-emerald-900/80 border border-emerald-500/60 text-emerald-200 flex items-center justify-center gap-1.5 disabled:opacity-40 cursor-pointer transition-colors"
          >
            <UploadCloud className="w-3.5 h-3.5" />
            {isContributing
              ? lang === 'cs'
                ? 'Odesílám...'
                : 'Contributing...'
              : lang === 'cs'
              ? `Odeslat mapu senzorů (${totalMappedCount})`
              : `Contribute Sensor Map (${totalMappedCount})`}
          </button>

          {contributeNotice && (
            <div
              className={`p-2 text-[11px] font-mono border space-y-1 ${
                contributeNotice.error
                  ? 'bg-rose-950/40 border-rose-500/50 text-rose-200'
                  : 'bg-emerald-950/40 border-emerald-500/50 text-emerald-200'
              }`}
            >
              <div>{contributeNotice.msg}</div>
              {safeExternalUrl(contributeNotice.url) && (
                <a
                  href={safeExternalUrl(contributeNotice.url)}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex items-center gap-1 underline text-[#00F0FF] hover:text-cyan-200 break-all"
                >
                  <ExternalLink className="w-3 h-3 flex-shrink-0" />
                  {contributeNotice.error ? 'Open GitHub Submission Form' : 'View GitHub Issue'}
                </a>
              )}
            </div>
          )}
        </div>
      </div>

      {/* RIGHT MAIN STAGE: Interactive Wizard & Live Test */}
      <div className={`lg:col-span-8 p-4 border ${theme.border} ${theme.panelBg} space-y-4`}>
        {!selectedPort ? (
          <div className="p-8 text-center font-mono text-zinc-400 border border-dashed border-zinc-700">
            Connect a Jura or Nivona machine serial port (or simulator) to run the Guided Hardware Probe.
          </div>
        ) : !activeComp ? (
          <div className="p-8 text-center font-mono text-zinc-400">Select a component from the queue.</div>
        ) : (
          <>
            {/* Component Header */}
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-zinc-800 pb-3">
              <div>
                <div className="text-[10px] font-mono text-zinc-400 uppercase tracking-widest">
                  GUIDED HARDWARE PROBE · {activeComp.category || 'COMPONENT'}
                </div>
                <h3 className="text-lg font-mono font-black text-white flex items-center gap-2">
                  <Activity className="w-5 h-5 text-[#00F0FF]" />
                  {activeComp.label}
                </h3>
              </div>

              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  disabled={isBusyAction}
                  onClick={() => handleMarkComponent('skipped')}
                  className="px-2.5 py-1.5 text-xs font-mono bg-zinc-900 hover:bg-zinc-800 border border-zinc-600 text-zinc-300 flex items-center gap-1 cursor-pointer"
                >
                  <SkipForward className="w-3.5 h-3.5" /> Skip
                </button>
                <button
                  type="button"
                  disabled={isBusyAction}
                  onClick={() => handleMarkComponent('not_tracked')}
                  className="px-2.5 py-1.5 text-xs font-mono bg-zinc-900 hover:bg-rose-950/60 border border-zinc-600 hover:border-rose-500/60 text-zinc-300 hover:text-rose-200 flex items-center gap-1 cursor-pointer"
                >
                  <ShieldOff className="w-3.5 h-3.5" /> Not Tracked by Machine
                </button>
              </div>
            </div>

            {/* STAGE: IDLE */}
            {stage === 'idle' && (
              <div className="space-y-4">
                {existingEntry && (
                  <div
                    className={`p-3 border font-mono text-xs ${
                      existingEntry.tracked
                        ? 'bg-emerald-950/30 border-emerald-600/50 text-emerald-200'
                        : 'bg-zinc-900/70 border-zinc-700 text-zinc-300'
                    }`}
                  >
                    <div className="font-bold flex items-center gap-1.5">
                      <CheckCircle2 className="w-4 h-4" />
                      {existingEntry.tracked
                        ? `Verified Mapping: ${
                            existingEntry.kind === 'analog_threshold'
                              ? `${existingEntry.field} (${existingEntry.direction} ${existingEntry.threshold})`
                              : `${existingEntry.field}.b${existingEntry.bit} via ${existingEntry.command} (present=${existingEntry.present_value})`
                          }`
                        : 'Marked as Not Tracked by this machine.'}
                    </div>
                    {existingEntry.notes && <div className="text-[11px] opacity-80 mt-1">{existingEntry.notes}</div>}
                  </div>
                )}

                {zeroChangePrompt && (
                  <div className="p-3 bg-amber-950/40 border border-amber-500/60 text-amber-200 font-mono text-xs flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <AlertTriangle className="w-4 h-4 flex-shrink-0" />
                      <span>
                        No consistent signal changed. Try enabling <b>Backup EEPROM latch probe</b> or mark this component as Not Tracked.
                      </span>
                    </div>
                    <button
                      type="button"
                      onClick={() => handleMarkComponent('not_tracked')}
                      className="px-2.5 py-1 bg-amber-700 hover:bg-amber-600 text-white font-bold text-[11px] cursor-pointer"
                    >
                      Mark Not Tracked
                    </button>
                  </div>
                )}

                <div className="p-5 bg-black/40 border border-zinc-800 space-y-3 font-mono">
                  <div className="text-xs text-zinc-300 leading-relaxed">
                    Ensure <b>{activeComp.label}</b> is in its normal resting/installed position before starting.
                    SPECTRA will calibrate the idle noise floor (~1s), then guide you through{' '}
                    <span className="text-[#00F0FF] font-bold">{targetCycles} toggle cycles</span> (
                    <span className="text-amber-300">{activeComp.actuate_prompt}</span> →{' '}
                    <span className="text-emerald-300">{activeComp.restore_prompt}</span>) followed by a{' '}
                    <span className="text-[#FCEE09] font-bold">Live Test</span>.
                  </div>
                  <div className="flex items-center gap-3 pt-2">
                    <button
                      type="button"
                      disabled={isBusyAction}
                      onClick={() => handleStartProbe(activeComp)}
                      className="px-5 py-2.5 bg-[#00F0FF] hover:bg-cyan-300 text-black font-black text-xs tracking-wider uppercase flex items-center gap-2 shadow-[0_0_15px_rgba(0,240,255,0.35)] cursor-pointer disabled:opacity-50"
                    >
                      <Play className="w-4 h-4" />
                      {existingEntry ? 'Re-Probe Component' : 'Start Guided Probe'}
                    </button>
                  </div>
                </div>
              </div>
            )}

            {/* STAGE: CALIBRATING NOISE FLOOR */}
            {stage === 'calibrating' && (
              <div className="p-8 bg-black/50 border border-cyan-500/40 text-center space-y-3 font-mono">
                <RefreshCw className="w-8 h-8 text-[#00F0FF] animate-spin mx-auto" />
                <div className="text-sm font-bold text-white">CALIBRATING IDLE NOISE FLOOR...</div>
                <div className="text-xs text-zinc-400">
                  Do not touch the machine. Sampling idle live frames to mask drifting temperature & heartbeat bits.
                </div>
              </div>
            )}

            {/* STAGE: LISTENING (3-4 CYCLES) */}
            {stage === 'listening' && session && (
              <div className="space-y-4 font-mono">
                {/* Cycle progress pills */}
                <div className="flex items-center justify-between">
                  <div className="flex items-center gap-2">
                    {Array.from({ length: session.target_cycles }).map((_, idx) => {
                      const done = idx < session.completed_cycles;
                      const current = idx === session.completed_cycles;
                      return (
                        <div
                          key={idx}
                          className={`px-3 py-1 text-xs font-bold border ${
                            done
                              ? 'bg-emerald-950/70 border-emerald-500 text-emerald-300'
                              : current
                              ? 'bg-cyan-950/70 border-[#00F0FF] text-[#00F0FF]'
                              : 'bg-zinc-900 border-zinc-700 text-zinc-500'
                          }`}
                        >
                          CYCLE {idx + 1}/{session.target_cycles}
                        </div>
                      );
                    })}
                  </div>
                  <button
                    type="button"
                    onClick={() => {
                      setStage('idle');
                      setSession(null);
                    }}
                    className="px-2.5 py-1 text-xs bg-zinc-900 border border-zinc-700 text-zinc-400 hover:text-white flex items-center gap-1 cursor-pointer"
                  >
                    <Square className="w-3 h-3" /> Cancel
                  </button>
                </div>

                {/* Big Action Prompt Banner */}
                <div
                  className={`p-5 border-2 text-center space-y-2 ${
                    session.expected_phase === 'actuate'
                      ? 'bg-amber-950/30 border-amber-400 text-amber-200'
                      : 'bg-emerald-950/30 border-emerald-400 text-emerald-200'
                  }`}
                >
                  <div className="text-[11px] uppercase tracking-widest opacity-80">
                    CYCLE {session.completed_cycles + 1} OF {session.target_cycles} ·{' '}
                    {session.expected_phase === 'actuate' ? 'STEP A — ACTUATE' : 'STEP B — RESTORE'}
                  </div>
                  <div className="text-xl font-black text-white">
                    {session.expected_phase === 'actuate'
                      ? session.meta?.actuate_prompt
                      : session.meta?.restore_prompt}
                  </div>
                  {calibrationInfo && (
                    <div className="text-[10px] text-zinc-400">
                      Noise mask active ({calibrationInfo.noisy_bits} drifting bit(s) filtered · frames:{' '}
                      {(calibrationInfo.frames_seen || []).join(', ')})
                    </div>
                  )}
                </div>

                {/* Live Signal Activity Monitor */}
                <div className="p-3.5 bg-black/50 border border-zinc-800 space-y-2">
                  <div className="flex items-center justify-between text-xs">
                    <span className="text-zinc-400 flex items-center gap-1.5">
                      <span
                        className={`w-2 h-2 rounded-full ${
                          liveActivity?.changed ? 'bg-[#00F0FF] animate-ping' : 'bg-zinc-600'
                        }`}
                      />
                      {liveActivity?.changed ? 'SIGNAL CHANGE DETECTED' : 'LISTENING FOR WIRE CHANGES...'}
                    </span>
                    {autoLockEnabled && autoLockProgress > 0 && (
                      <span className="text-[#00F0FF] font-bold">Auto-locking {autoLockProgress}%</span>
                    )}
                  </div>

                  {liveActivity?.changed ? (
                    <div className="flex flex-wrap gap-1.5">
                      {(liveActivity.digital_changes || []).map((chg, i) => (
                        <span
                          key={i}
                          className="px-2 py-0.5 text-[11px] bg-cyan-950/70 border border-cyan-500/60 text-cyan-200"
                        >
                          {chg.field} bits [{chg.bits.join(',')}] ({chg.from_hex}→{chg.to_hex})
                        </span>
                      ))}
                      {(liveActivity.analog_changes || []).map((chg, i) => (
                        <span
                          key={`a-${i}`}
                          className="px-2 py-0.5 text-[11px] bg-purple-950/70 border border-purple-500/60 text-purple-200"
                        >
                          {chg.field}: {chg.from_val} → {chg.to_val} (Δ{chg.delta > 0 ? '+' : ''}
                          {chg.delta})
                        </span>
                      ))}
                    </div>
                  ) : (
                    <div className="text-[11px] text-zinc-500">
                      Perform the action on the machine, or click Capture State manually if nothing changes.
                    </div>
                  )}

                  {zeroChangePrompt && (
                    <div className="p-2 bg-amber-950/40 border border-amber-500/50 text-amber-200 text-[11px] flex items-center justify-between">
                      <span>Zero signal changes captured. Is this component tracked by the machine?</span>
                      <button
                        type="button"
                        onClick={() => handleMarkComponent('not_tracked')}
                        className="px-2 py-0.5 bg-amber-700 text-white font-bold cursor-pointer"
                      >
                        Not Tracked
                      </button>
                    </div>
                  )}

                  <div className="pt-2 flex items-center gap-2">
                    <button
                      type="button"
                      disabled={isBusyAction}
                      onClick={() => handleCaptureState()}
                      className="px-4 py-2 bg-[#FCEE09] hover:bg-yellow-300 text-black font-black text-xs uppercase cursor-pointer disabled:opacity-50"
                    >
                      {isBusyAction ? 'Capturing...' : 'I Did It — Capture State'}
                    </button>
                  </div>
                </div>
              </div>
            )}

            {/* STAGE: LIVE TEST & CONFIRMATION */}
            {stage === 'live_test' && session && (
              <div className="space-y-4 font-mono">
                {/* Huge Live Test Virtual Indicator */}
                <div
                  className={`p-5 border-2 flex flex-wrap items-center justify-between gap-4 transition-colors ${
                    liveTestData?.evaluation?.is_present
                      ? 'bg-emerald-950/40 border-emerald-400'
                      : 'bg-amber-950/40 border-amber-400'
                  }`}
                >
                  <div>
                    <div className="text-[10px] uppercase tracking-widest text-zinc-300">
                      LIVE HARDWARE TEST — ACTUATE FREELY TO VERIFY
                    </div>
                    <div className="text-2xl font-black text-white mt-1">
                      {session.label}:{' '}
                      <span
                        className={
                          liveTestData?.evaluation?.is_present ? 'text-emerald-300' : 'text-amber-300'
                        }
                      >
                        [
                        {liveTestData?.evaluation?.available
                          ? liveTestData.evaluation.is_present
                            ? liveTestData.present_label || 'PRESENT'
                            : liveTestData.actuated_label || 'ACTUATED'
                          : 'POLLING...'}
                        ]
                      </span>
                    </div>
                    {liveTestData?.evaluation?.available && (
                      <div className="text-[11px] text-zinc-400 mt-1">
                        Live reading: {String(liveTestData.evaluation.raw_value)}
                        {liveTestData.evaluation.bit_value !== undefined
                          ? ` (bit=${liveTestData.evaluation.bit_value})`
                          : ''}
                      </div>
                    )}
                  </div>

                  <button
                    type="button"
                    onClick={() => setInvertPolarity((v) => !v)}
                    className="px-3 py-2 bg-zinc-900 hover:bg-zinc-800 border border-zinc-600 text-xs text-white flex items-center gap-1.5 cursor-pointer"
                  >
                    <ArrowLeftRight className="w-3.5 h-3.5 text-[#FCEE09]" />
                    Invert Polarity {invertPolarity ? '(Inverted)' : ''}
                  </button>
                </div>

                {/* Deterministic Candidate List */}
                <div className="space-y-1.5">
                  <div className="text-xs font-bold text-zinc-300 uppercase">
                    Isolated Signals ({session.candidates.length}) — Select Primary
                  </div>
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
                    {session.candidates.map((cand, idx) => {
                      const active = idx === selectedCandidateIdx;
                      return (
                        <button
                          key={idx}
                          type="button"
                          onClick={() => setSelectedCandidateIdx(idx)}
                          className={`p-2.5 text-left border cursor-pointer transition-all ${
                            active
                              ? 'bg-cyan-950/50 border-[#00F0FF] text-white'
                              : 'bg-black/40 border-zinc-800 text-zinc-300 hover:border-zinc-600'
                          }`}
                        >
                          <div className="flex items-center justify-between text-xs font-bold">
                            <span>{cand.signal_label}</span>
                            <span className="text-emerald-400">{Math.round(cand.consistency * 100)}%</span>
                          </div>
                          <div className="text-[10px] text-zinc-400 mt-0.5">
                            {cand.kind === 'analog_threshold'
                              ? `rest=${cand.rest_mean} → act=${cand.actuated_mean} (${cand.direction} ${cand.threshold})`
                              : `rest=${cand.present_value} → act=${cand.actuated_value} · ${cand.matched_cycles}/${cand.total_cycles} cycles · ${cand.source}`}
                          </div>
                        </button>
                      );
                    })}
                  </div>
                </div>

                {/* Optional Local AI Co-Pilot Card */}
                <div className="p-3 bg-purple-950/20 border border-purple-700/50 space-y-2">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="text-xs font-bold text-purple-300 flex items-center gap-1.5">
                      <Sparkles className="w-3.5 h-3.5" />
                      LOCAL AI SIGNAL CO-PILOT
                      {aiEnabled ? (
                        <span className="text-[10px] text-emerald-300 font-normal">(Auto-enabled)</span>
                      ) : (
                        <span className="text-[10px] text-zinc-400 font-normal">(AI OFF — Optional)</span>
                      )}
                    </div>
                    <button
                      type="button"
                      disabled={aiAnalyzeBusy}
                      onClick={() => runAiAnalyzeCandidates(session)}
                      className="px-2.5 py-1 text-[11px] bg-purple-700 hover:bg-purple-600 text-white font-bold rounded cursor-pointer disabled:opacity-50"
                    >
                      {aiAnalyzeBusy
                        ? 'Analyzing...'
                        : aiEnabled
                        ? '✦ Re-Analyze Signals'
                        : '✦ Enable & Analyze with Local AI'}
                    </button>
                  </div>

                  {aiAnalyzeError && <div className="text-[11px] text-rose-300">{aiAnalyzeError}</div>}

                  {aiAnalysis && (
                    <div className="text-xs text-zinc-200 space-y-1">
                      <div>{aiAnalysis.explanation}</div>
                      {aiAnalysis.coupling_warning && (
                        <div className="text-[11px] text-amber-300">
                          ⚠ Coupling note: {aiAnalysis.coupling_warning}
                        </div>
                      )}
                      {aiAnalysis.likely_inverted && (
                        <div className="text-[11px] text-cyan-300">
                          ℹ Active-low / inverted polarity flagged — double-check Live Test above.
                        </div>
                      )}
                    </div>
                  )}
                </div>

                {/* Notes & Save Actions */}
                <div className="space-y-2 pt-1">
                  <input
                    type="text"
                    value={mappingNotes}
                    onChange={(e) => setMappingNotes(e.target.value)}
                    placeholder="Optional bench note (saved to local overrides & model spec)..."
                    className="w-full bg-zinc-950 border border-zinc-700 px-2.5 py-1.5 text-xs text-white outline-none focus:border-[#00F0FF]"
                  />
                  <div className="flex flex-wrap items-center gap-2">
                    <button
                      type="button"
                      disabled={isSaving}
                      onClick={handleSaveVerified}
                      className="px-5 py-2 bg-emerald-500 hover:bg-emerald-400 text-black font-black text-xs uppercase flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
                    >
                      <CheckCircle2 className="w-4 h-4" />
                      {isSaving ? 'Saving...' : 'Confirm & Save Mapping'}
                    </button>
                    <button
                      type="button"
                      onClick={() => handleStartProbe(activeComp)}
                      className="px-3.5 py-2 bg-zinc-800 hover:bg-zinc-700 border border-zinc-600 text-xs text-white flex items-center gap-1.5 cursor-pointer"
                    >
                      <RefreshCw className="w-3.5 h-3.5" /> Retry Probe
                    </button>
                  </div>
                </div>
              </div>
            )}
          </>
        )}
      </div>
    </div>
  );
}

export default React.memo(GuidedProbeView);
