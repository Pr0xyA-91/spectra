import { useState, useEffect, useRef, useCallback } from 'react';

export function useGlobalAiControl({ onDisableAi, onOpenAiConfig }) {
  const [aiEnabled, setAiEnabled] = useState(false);
  const [localTransition, setLocalTransition] = useState(null); // null | 'starting' | 'stopping'
  const [aiModel, setAiModel] = useState(() => {
    try {
      const saved = localStorage.getItem('spectra_ai_model') || localStorage.getItem('spectra_ollama_model') || '';
      return saved === 'llama.cpp' ? '' : saved;
    } catch {
      return '';
    }
  });
  const [aiTask, setAiTask] = useState({ active: false });
  const [aiDownload, setAiDownload] = useState({ active: false });
  const [aiSystem, setAiSystem] = useState(null);
  const [aiAutoUnload, setAiAutoUnload] = useState(true);
  const [aiAutoUpdateModels, setAiAutoUpdateModels] = useState(false);
  const [aiEnableReasoning, setAiEnableReasoning] = useState(false);
  const [aiBenchmarks, setAiBenchmarks] = useState({});
  const [aiBenchmarkRunning, setAiBenchmarkRunning] = useState(false);
  const [aiBusyCount, setAiBusyCount] = useState(0);
  const [showNoModelPromptModal, setShowNoModelPromptModal] = useState(false);
  const [noModelPromptChoice, setNoModelPromptChoice] = useState('');
  const [autoEnableAiAfterPull, setAutoEnableAiAfterPull] = useState(false);
  const [aiToggleError, setAiToggleError] = useState(null);

  const aiModelRef = useRef(aiModel);
  useEffect(() => {
    aiModelRef.current = aiModel;
  }, [aiModel]);

  const aiSystemRef = useRef(aiSystem);
  useEffect(() => {
    aiSystemRef.current = aiSystem;
  }, [aiSystem]);

  const lastFingerprintsRef = useRef({ task: '', download: '', system: '', benchmarks: '' });
  const statusInFlightRef = useRef(false);
  const statusAbortRef = useRef(null);
  const toggleInFlightRef = useRef(false);
  const toggleEpochRef = useRef(0);

  const setIfChanged = (setter, key, nextVal) => {
    let fp = '';
    try {
      fp = JSON.stringify(nextVal);
    } catch {
      setter(nextVal);
      return;
    }
    if (lastFingerprintsRef.current[key] !== fp) {
      lastFingerprintsRef.current[key] = fp;
      setter(nextVal);
    }
  };

  useEffect(() => {
    return () => {
      if (statusAbortRef.current) {
        try { statusAbortRef.current.abort(); } catch {}
        statusAbortRef.current = null;
      }
    };
  }, []);

  const fetchAiGlobalStatus = useCallback(async () => {
    if (statusInFlightRef.current) return;
    statusInFlightRef.current = true;
    const reqEpoch = toggleEpochRef.current;
    const controller = new AbortController();
    statusAbortRef.current = controller;
    try {
      const res = await fetch('/api/ai/status', { signal: controller.signal });
      if (!res.ok) return;
      const data = await res.json();
      if (data && data.success) {
        // Never let a stale status poll (started before a user toggle) overwrite aiEnabled
        if (reqEpoch === toggleEpochRef.current && !toggleInFlightRef.current) {
          setAiEnabled(Boolean(data.ai_enabled));
        }
        if (data.preferred_model && !aiModelRef.current) {
          setAiModel(data.preferred_model);
        }
        if (typeof data.auto_unload === 'boolean') {
          setAiAutoUnload(data.auto_unload);
        }
        if (typeof data.auto_update_models === 'boolean') {
          setAiAutoUpdateModels(data.auto_update_models);
        }
        if (typeof data.enable_reasoning === 'boolean') {
          setAiEnableReasoning(data.enable_reasoning);
        }
        if (data.benchmarks && typeof data.benchmarks === 'object') {
          setIfChanged(setAiBenchmarks, 'benchmarks', data.benchmarks);
        }
        setIfChanged(setAiTask, 'task', data.task || { active: false });
        setIfChanged(setAiDownload, 'download', data.download || { active: false });
        if (data.system) {
          setIfChanged(setAiSystem, 'system', data.system);
        }
      }
    } catch (err) {
      if (err?.name === 'AbortError') return;
    } finally {
      if (statusAbortRef.current === controller) {
        statusInFlightRef.current = false;
      }
    }
  }, []);

  const handleSaveAiConfig = useCallback(async ({ model, auto_unload, auto_update_models, enable_reasoning }) => {
    if (model !== undefined) {
      setAiModel(model);
      try {
        localStorage.setItem('spectra_ai_model', model || '');
      } catch {}
    }
    if (auto_unload !== undefined) {
      setAiAutoUnload(Boolean(auto_unload));
    }
    if (auto_update_models !== undefined) {
      setAiAutoUpdateModels(Boolean(auto_update_models));
    }
    if (enable_reasoning !== undefined) {
      setAiEnableReasoning(Boolean(enable_reasoning));
    }
    try {
      const res = await fetch('/api/ai/config', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ model, auto_unload, auto_update_models, enable_reasoning }),
      });
      if (res.ok) {
        const data = await res.json();
        if (data.preferred_model) setAiModel(data.preferred_model);
        if (typeof data.auto_unload === 'boolean') setAiAutoUnload(data.auto_unload);
        if (typeof data.auto_update_models === 'boolean') setAiAutoUpdateModels(data.auto_update_models);
        if (typeof data.enable_reasoning === 'boolean') setAiEnableReasoning(data.enable_reasoning);
        if (data.system) setAiSystem(data.system);
      }
    } catch {}
  }, []);

  useEffect(() => {
    fetchAiGlobalStatus();
  }, [fetchAiGlobalStatus]);

  const isBackendStarting =
    Boolean(aiSystem?.runtime?.starting) && !Boolean(aiSystem?.runtime?.available);
  const aiTransition = localTransition || (aiEnabled && isBackendStarting ? 'starting' : null);

  useEffect(() => {
    if (!aiTask?.active && !aiDownload?.active && aiBusyCount === 0 && !isBackendStarting) return;
    const pollMs = aiDownload?.active ? 750 : 1000;
    const iv = setInterval(() => {
      if (document.visibilityState === 'hidden') return;
      fetchAiGlobalStatus();
    }, pollMs);
    const handleVisibility = () => {
      if (document.visibilityState === 'visible') {
        fetchAiGlobalStatus();
      }
    };
    document.addEventListener('visibilitychange', handleVisibility);
    return () => {
      clearInterval(iv);
      document.removeEventListener('visibilitychange', handleVisibility);
    };
  }, [aiTask?.active, aiDownload?.active, aiBusyCount, isBackendStarting, fetchAiGlobalStatus]);

  const isNoModelError = (data) => {
    if (!data || typeof data !== 'object') return false;
    if (data.requires_model_install === true || data.no_model === true || data.code === 'no_model') {
      return true;
    }
    const statusModels = data?.status?.system?.runtime?.models;
    if (Array.isArray(statusModels) && statusModels.length === 0) {
      return true;
    }
    if (Array.isArray(data.installed_models) && data.installed_models.length === 0) {
      return true;
    }
    const errMsg = String(data.error || data.message || '').toLowerCase();
    if (
      errMsg &&
      (
        (errMsg.includes('no local') && errMsg.includes('model')) ||
        errMsg.includes('no model') ||
        errMsg.includes('not installed')
      )
    ) {
      return true;
    }
    return false;
  };

  const handleToggleAi = useCallback(async (nextEnabled, modelOverride = null) => {
    const targetEnabled = Boolean(nextEnabled);
    if (toggleInFlightRef.current) {
      return false;
    }
    toggleInFlightRef.current = true;
    toggleEpochRef.current += 1;
    setAiToggleError(null);

    // Abort any earlier mount/poll /api/ai/status so it cannot overwrite toggle state
    if (statusAbortRef.current) {
      try { statusAbortRef.current.abort(); } catch {}
      statusAbortRef.current = null;
      statusInFlightRef.current = false;
    }

    setLocalTransition(targetEnabled ? 'starting' : 'stopping');

    const curSystem = aiSystemRef.current;
    if (!targetEnabled) {
      setAiEnabled(false);
      onDisableAi?.();
    } else if (curSystem) {
      // Fast-path client check only when system status is already known;
      // otherwise let /api/ai/toggle check & start in one atomic round-trip
      const installedNow = Array.isArray(curSystem?.runtime?.models)
        ? curSystem.runtime.models
        : [];
      if (installedNow.length === 0) {
        setAiEnabled(false);
        setNoModelPromptChoice(
          modelOverride || curSystem?.hardware?.recommended_model || 'gemma4:e2b'
        );
        setShowNoModelPromptModal(true);
        setLocalTransition(null);
        toggleInFlightRef.current = false;
        return false;
      }
    }

    try {
      const res = await fetch('/api/ai/toggle', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          enabled: targetEnabled,
          model: modelOverride || aiModelRef.current || undefined,
        }),
      });
      if (!res.ok) {
        let errMsg = `HTTP ${res.status}`;
        try {
          const errData = await res.json();
          if (errData?.error || errData?.message) {
            errMsg = errData.error || errData.message;
          }
        } catch {}
        setAiToggleError(errMsg);
        console.error('[SPECTRA AI] Toggle HTTP error:', errMsg);
        if (targetEnabled) setAiEnabled(false);
        return false;
      }

      const data = await res.json();
      if (data?.status?.system) setIfChanged(setAiSystem, 'system', data.status.system);

      if (targetEnabled && (data?.requires_model_install || !data?.success)) {
        setAiEnabled(false);
        if (isNoModelError(data)) {
          setNoModelPromptChoice(
            modelOverride || data?.status?.system?.hardware?.recommended_model || 'gemma4:e2b'
          );
          setShowNoModelPromptModal(true);
        } else {
          const errMsg = data?.error || data?.message || 'Failed to enable Local AI';
          setAiToggleError(errMsg);
          console.error('[SPECTRA AI] Toggle failed:', errMsg);
        }
        return false;
      }

      if (!targetEnabled && data?.success === false) {
        const errMsg = data?.error || data?.message || 'Failed to disable Local AI';
        setAiToggleError(errMsg);
        console.error('[SPECTRA AI] Toggle failed:', errMsg);
        return false;
      }

      const finalEnabled = Boolean(data?.status?.ai_enabled ?? data?.ai_enabled ?? targetEnabled);
      setAiEnabled(finalEnabled);
      setAiToggleError(null);
      if (data?.preferred_model) setAiModel(data.preferred_model);
      if (data?.status) {
        setIfChanged(setAiTask, 'task', data.status.task || { active: false });
        setIfChanged(setAiDownload, 'download', data.status.download || { active: false });
      }
      return finalEnabled;
    } catch (err) {
      const errMsg = err?.message || 'Network error while toggling Local AI';
      setAiToggleError(errMsg);
      console.error('[SPECTRA AI] Toggle request error:', err);
      if (targetEnabled) setAiEnabled(false);
      return false;
    } finally {
      setLocalTransition(null);
      toggleInFlightRef.current = false;
    }
  }, [onDisableAi]);

  const handleStartPullFromNoModelPrompt = useCallback(async (chosenModel) => {
    const modelTag = (chosenModel || aiSystemRef.current?.hardware?.recommended_model || 'gemma4:e2b').trim();
    setShowNoModelPromptModal(false);
    setAiToggleError(null);
    setAutoEnableAiAfterPull(true);
    onOpenAiConfig?.();
    await handleSaveAiConfig({ model: modelTag, auto_unload: aiAutoUnload });
    try {
      await fetch('/api/ai/control', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action: 'pull', model: modelTag }),
      });
      fetchAiGlobalStatus();
    } catch {}
  }, [aiAutoUnload, handleSaveAiConfig, fetchAiGlobalStatus, onOpenAiConfig]);

  useEffect(() => {
    if (!autoEnableAiAfterPull) return;
    if (
      !aiDownload?.active &&
      aiDownload?.status === 'COMPLETED' &&
      !aiDownload?.is_engine &&
      aiDownload?.model !== 'llama.cpp'
    ) {
      setAutoEnableAiAfterPull(false);
      handleToggleAi(true, aiDownload.model || noModelPromptChoice);
    } else if (!aiDownload?.active && ['ERROR', 'CANCELLED'].includes(aiDownload?.status)) {
      setAutoEnableAiAfterPull(false);
    }
  }, [autoEnableAiAfterPull, aiDownload, noModelPromptChoice, handleToggleAi]);

  const beginAiWork = useCallback(() => {
    setAiBusyCount((c) => c + 1);
    fetchAiGlobalStatus();
  }, [fetchAiGlobalStatus]);

  const endAiWork = useCallback(() => {
    setAiBusyCount((c) => Math.max(0, c - 1));
    fetchAiGlobalStatus();
  }, [fetchAiGlobalStatus]);

  const handleRunAiBenchmark = useCallback(async (modelOverride = null) => {
    setAiBenchmarkRunning(true);
    setAiBusyCount((c) => c + 1);
    try {
      const res = await fetch('/api/ai/benchmark', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ model: modelOverride || aiModelRef.current || undefined }),
      });
      const data = await res.json();
      if (data?.benchmarks && typeof data.benchmarks === 'object') {
        setAiBenchmarks(data.benchmarks);
      }
      await fetchAiGlobalStatus();
      return data;
    } catch (err) {
      return { success: false, error: err?.message || 'Benchmark request failed' };
    } finally {
      setAiBenchmarkRunning(false);
      setAiBusyCount((c) => Math.max(0, c - 1));
    }
  }, [fetchAiGlobalStatus]);

  return {
    aiEnabled,
    aiTransition,
    aiModel,
    setAiModel,
    aiTask,
    aiDownload,
    aiSystem,
    aiAutoUnload,
    aiAutoUpdateModels,
    aiEnableReasoning,
    aiBenchmarks,
    aiBenchmarkRunning,
    aiBusyCount,
    showNoModelPromptModal,
    setShowNoModelPromptModal,
    noModelPromptChoice,
    setNoModelPromptChoice,
    aiToggleError,
    setAiToggleError,
    fetchAiGlobalStatus,
    handleSaveAiConfig,
    handleToggleAi,
    handleRunAiBenchmark,
    handleStartPullFromNoModelPrompt,
    beginAiWork,
    endAiWork,
  };
}
