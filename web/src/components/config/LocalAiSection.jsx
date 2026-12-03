import React, { useMemo } from 'react';
import { Power, Play, Square, RefreshCw, Download, Trash2 } from 'lucide-react';

const LocalAiSection = React.memo(function LocalAiSection({
  t,
  aiEnabled,
  aiModel,
  aiSystem,
  aiDownload,
  autoUnload,
  autoUpdateModels = false,
  enableReasoning = false,
  aiBenchmarks = {},
  aiBenchmarkRunning = false,
  onRunAiBenchmark = null,
  runtimeInfo = {},
  aiUpdates = {},
  hardware,
  installedModels,
  loadedModels,
  catalog,
  selectableModels,
  effectiveDefaultModel,
  promptUnpulledTarget,
  promptUnpulledMeta,
  pendingUnpulledModel,
  setPendingUnpulledModel,
  pullModelInput,
  setPullModelInput,
  aiBusy,
  isModelInstalled,
  onToggleAi,
  onSaveAiConfig,
  onRefreshAiStatus,
  runAiAction,
  handleSelectDefaultModel,
  handlePullAndUseSelectedModel,
}) {
  const engineTag = aiSystem?.engine_tag || runtimeInfo?.engine_tag || null;
  const latestEngineTag = aiSystem?.latest_engine_tag || aiUpdates?.latest_engine_tag || null;
  const engineUpdateAvail = Boolean(aiUpdates?.engine_update_available);
  const modelUpdatesMap = useMemo(
    () =>
      new Map(
        (Array.isArray(aiUpdates?.model_updates) ? aiUpdates.model_updates : []).map((u) => [u.id, u])
      ),
    [aiUpdates?.model_updates]
  );

  return (
    <div className="space-y-4">
      {/* Master AI Power Card */}
      <div className="p-3.5 bg-black/40 border border-zinc-800 rounded space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <div className="font-bold text-white flex flex-wrap items-center gap-2">
              <span>{t('cfgGlobalAiTitle')}</span>
              <span
                className={`text-[10px] px-1.5 py-0.5 rounded font-bold ${
                  aiEnabled
                    ? 'bg-emerald-950 text-emerald-400 border border-emerald-700'
                    : 'bg-zinc-900 text-zinc-400 border border-zinc-700'
                }`}
              >
                {aiEnabled ? t('cfgAiActiveBadge') : t('cfgAiOffBadge')}
              </span>
              <span className="text-[10px] px-1.5 py-0.5 rounded font-mono bg-cyan-950/60 text-cyan-300 border border-cyan-800">
                llama.cpp {engineTag || 'direct'}{aiSystem?.vulkan_available ? ' • Vulkan GPU' : ' • CPU'}
              </span>
            </div>
            <div className="text-[11px] text-zinc-400 mt-0.5">
              {t('cfgRuntimeLabel')}{' '}
              <strong className={runtimeInfo.available ? 'text-emerald-400' : 'text-zinc-400'}>
                {runtimeInfo.available ? t('cfgRuntimeOnline') : aiSystem?.binary_installed ? t('cfgRuntimeStopped') : t('cfgRuntimeNotInstalled')}
              </strong>
              {hardware?.memory?.ram_total_mb ? (
                <span className="text-zinc-500">
                  {' '}
                  • RAM: {Math.round(hardware.memory.ram_total_mb / 1024)} GB ({hardware.tier || 'CPU'})
                </span>
              ) : null}
            </div>
          </div>

          <button
            type="button"
            onClick={() => onToggleAi(!aiEnabled)}
            className={`px-3 py-1.5 rounded font-extrabold text-[11px] flex items-center space-x-1.5 border cursor-pointer ${
              aiEnabled
                ? 'bg-red-950/70 hover:bg-red-900/80 border-red-600 text-red-200'
                : 'bg-purple-700 hover:bg-purple-600 border-purple-400 text-white'
            }`}
          >
            <Power className="w-3.5 h-3.5" />
            <span>{aiEnabled ? t('btnTurnAiOff') : t('cfgBtnEnableAi')}</span>
          </button>
        </div>

        {/* Runtime Controls */}
        <div className="flex flex-wrap items-center gap-2 pt-2 border-t border-zinc-800/70">
          {!aiSystem?.binary_installed ? (
            <button
              type="button"
              disabled={aiBusy || aiDownload?.active}
              onClick={() => runAiAction('install_engine')}
              className="px-2.5 py-1 bg-cyan-700 hover:bg-cyan-600 disabled:opacity-40 text-white rounded text-[11px] font-bold flex items-center gap-1 cursor-pointer"
            >
              <Download className="w-3 h-3" />
              <span>Install llama.cpp Engine</span>
            </button>
          ) : engineUpdateAvail ? (
            <button
              type="button"
              disabled={aiBusy || aiDownload?.active}
              onClick={() => runAiAction('update_engine')}
              className="px-2.5 py-1 bg-emerald-700 hover:bg-emerald-600 disabled:opacity-40 text-white rounded text-[11px] font-bold flex items-center gap-1 cursor-pointer"
            >
              <Download className="w-3 h-3" />
              <span>Update Engine ({latestEngineTag})</span>
            </button>
          ) : null}
          <button
            type="button"
            disabled={aiBusy}
            onClick={() => runAiAction('start', effectiveDefaultModel || null)}
            className="px-2.5 py-1 bg-zinc-800 hover:bg-zinc-700 disabled:opacity-40 border border-zinc-700 text-emerald-300 rounded text-[11px] font-bold flex items-center gap-1 cursor-pointer"
          >
            <Play className="w-3 h-3" />
            <span>{t('cfgBtnStartEngine')}</span>
          </button>
          <button
            type="button"
            disabled={aiBusy}
            onClick={() => runAiAction('unload')}
            className="px-2.5 py-1 bg-zinc-800 hover:bg-zinc-700 disabled:opacity-40 border border-zinc-700 text-amber-300 rounded text-[11px] font-bold cursor-pointer"
          >
            {t('cfgBtnUnloadRam')}
          </button>
          <button
            type="button"
            disabled={aiBusy}
            onClick={() => runAiAction('stop')}
            className="px-2.5 py-1 bg-zinc-800 hover:bg-zinc-700 disabled:opacity-40 border border-zinc-700 text-rose-300 rounded text-[11px] font-bold flex items-center gap-1 cursor-pointer"
          >
            <Square className="w-3 h-3" />
            <span>{t('cfgBtnStopEngine')}</span>
          </button>
          <button
            type="button"
            disabled={aiBusy}
            onClick={() => runAiAction('check_updates')}
            className="px-2.5 py-1 bg-zinc-900 hover:bg-zinc-800 disabled:opacity-40 border border-cyan-800/70 text-cyan-300 rounded text-[11px] font-bold flex items-center gap-1 cursor-pointer"
          >
            <RefreshCw className={`w-3 h-3 ${aiBusy ? 'animate-spin' : ''}`} />
            <span>Check Model Updates</span>
          </button>
          <button
            type="button"
            disabled={aiBusy}
            onClick={() => onRefreshAiStatus && onRefreshAiStatus()}
            className="ml-auto px-2.5 py-1 bg-zinc-900 hover:bg-zinc-800 border border-zinc-700 text-zinc-300 rounded text-[11px] flex items-center gap-1 cursor-pointer"
          >
            <RefreshCw className={`w-3 h-3 ${aiBusy ? 'animate-spin' : ''}`} />
            <span>{t('cfgBtnRefresh')}</span>
          </button>
        </div>
      </div>

      {/* Legacy / Deprecated Non-Gemma Model Migration Prompt */}
      {Array.isArray(hardware?.deprecated_installed_models) && hardware.deprecated_installed_models.length > 0 && (
        <div className="p-3 bg-amber-950/35 border border-amber-500/60 rounded space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="text-xs font-bold text-amber-300">
              Legacy Models Detected — Switch to Google Gemma 3 / 4
            </div>
            <div className="flex flex-wrap items-center gap-1.5">
              {hardware?.recommended_model && !isModelInstalled(hardware.recommended_model) && (
                <button
                  type="button"
                  disabled={aiBusy || aiDownload?.active}
                  onClick={() => runAiAction('pull', hardware.recommended_model)}
                  className="px-2.5 py-1 bg-cyan-700 hover:bg-cyan-600 disabled:opacity-40 text-white font-bold rounded text-[10px] cursor-pointer"
                >
                  Download {hardware.recommended_model}
                </button>
              )}
              <button
                type="button"
                disabled={aiBusy}
                onClick={async () => {
                  for (const dep of hardware.deprecated_installed_models) {
                    await runAiAction('delete', dep);
                  }
                }}
                className="px-2.5 py-1 bg-rose-900/70 hover:bg-rose-800 disabled:opacity-40 border border-rose-500/60 text-rose-100 font-bold rounded text-[10px] cursor-pointer"
              >
                Delete Legacy ({hardware.deprecated_installed_models.length})
              </button>
            </div>
          </div>
          <div className="text-[11px] text-amber-200/80">
            SPECTRA runs Google Gemma 3 &amp; Gemma 4 GGUF directly via llama.cpp. Unused legacy models:{' '}
            <span className="font-mono text-amber-100">{hardware.deprecated_installed_models.join(', ')}</span>
          </div>
        </div>
      )}

      {/* Global Default Model Selector */}
      <div className="p-3.5 bg-black/40 border border-zinc-800 rounded space-y-2.5">
        <div className="flex items-center justify-between">
          <label className="font-bold text-white uppercase text-[11px]">
            {t('cfgDefaultModelLabel')}
          </label>
          {hardware?.recommended_model && (
            <span className="text-[10px] text-cyan-400">
              {t('cfgRecommended', { model: hardware.recommended_model })}
            </span>
          )}
        </div>

        <select
          value={effectiveDefaultModel}
          onChange={(e) => handleSelectDefaultModel(e.target.value)}
          className="w-full bg-zinc-950 border border-zinc-700 rounded px-2.5 py-2 text-xs text-white outline-none focus:border-[#00F0FF]"
        >
          {selectableModels.map((mId) => {
            const cat = catalog.find((c) => c.id === mId);
            const isInstalled = isModelInstalled(mId);
            const tagParts = [
              isInstalled ? t('cfgInstalledTag') : t('cfgNotPulledTag'),
              cat?.is_recommended ? t('cfgRecommendedTag') : cat?.compatibility || ''
            ].filter(Boolean);
            return (
              <option key={mId} value={mId}>
                {cat ? `${cat.name} [${mId}]` : mId} — {tagParts.join(' • ')}
              </option>
            );
          })}
        </select>

        {promptUnpulledTarget && !aiDownload?.active && (
          <div className="p-2.5 bg-amber-950/35 border border-amber-500/60 rounded space-y-2">
            <div className="flex flex-wrap items-start justify-between gap-2">
              <div>
                <div className="font-bold text-amber-200 text-[11px]">
                  {t('cfgUnpulledPromptTitle', { model: promptUnpulledTarget })}
                </div>
                <div className="text-[10px] text-amber-200/80 mt-0.5">
                  {t('cfgUnpulledPromptDesc', {
                    size: promptUnpulledMeta?.disk_mb ? ` (~${promptUnpulledMeta.disk_mb} MB)` : '',
                  })}
                </div>
              </div>
              <div className="flex items-center gap-1.5 shrink-0">
                <button
                  type="button"
                  disabled={aiBusy}
                  onClick={() => handlePullAndUseSelectedModel(promptUnpulledTarget)}
                  className="px-2.5 py-1 bg-[#FCEE09] hover:bg-yellow-300 disabled:opacity-40 text-black font-extrabold rounded text-[11px] flex items-center gap-1 cursor-pointer"
                >
                  <Download className="w-3.5 h-3.5" />
                  <span>{t('cfgBtnPullSelectedNow', { model: promptUnpulledTarget })}</span>
                </button>
                {pendingUnpulledModel && (
                  <button
                    type="button"
                    onClick={() => setPendingUnpulledModel(null)}
                    className="px-2 py-1 bg-zinc-900 hover:bg-zinc-800 border border-zinc-700 text-zinc-300 rounded text-[11px] cursor-pointer"
                  >
                    {t('cfgBtnKeepCurrentModel')}
                  </button>
                )}
              </div>
            </div>
          </div>
        )}

        <label className="flex items-center space-x-2 text-[11px] text-zinc-300 cursor-pointer pt-1">
          <input
            type="checkbox"
            checked={Boolean(autoUnload)}
            onChange={(e) =>
              onSaveAiConfig && onSaveAiConfig({ model: aiModel, auto_unload: e.target.checked })
            }
            className="rounded bg-black border-zinc-700 text-cyan-500"
          />
          <span>{t('cfgAutoUnloadLabel')}</span>
        </label>

        <label className="flex items-center space-x-2 text-[11px] text-zinc-300 cursor-pointer">
          <input
            type="checkbox"
            checked={Boolean(autoUpdateModels)}
            onChange={(e) =>
              onSaveAiConfig && onSaveAiConfig({ model: aiModel, auto_update_models: e.target.checked })
            }
            className="rounded bg-black border-zinc-700 text-cyan-500"
          />
          <span>Auto-update installed Gemma GGUF models when new verified revisions are released</span>
        </label>

        <label className="flex items-center space-x-2 text-[11px] text-zinc-300 cursor-pointer">
          <input
            type="checkbox"
            checked={Boolean(enableReasoning)}
            onChange={(e) =>
              onSaveAiConfig && onSaveAiConfig({ model: aiModel, enable_reasoning: e.target.checked })
            }
            className="rounded bg-black border-zinc-700 text-purple-500"
          />
          <span>
            Enable deep reasoning / thinking mode{' '}
            <span className="text-zinc-500">(Gemma 4 — better for offset calibration &amp; fault triage; slower on CPU)</span>
          </span>
        </label>

        {/* Quick 32-token Hardware Speed Benchmark */}
        {(() => {
          const benchKey =
            (effectiveDefaultModel && isModelInstalled(effectiveDefaultModel) ? effectiveDefaultModel : '') ||
            (aiModel && isModelInstalled(aiModel) ? aiModel : '') ||
            installedModels[0] ||
            '';
          const bench = benchKey ? aiBenchmarks?.[benchKey] : null;
          return (
            <div className="mt-2 pt-2.5 border-t border-zinc-800/80 flex flex-wrap items-center justify-between gap-2">
              <div className="text-[11px] text-zinc-400 min-w-0 flex-1">
                {bench ? (
                  <div className="space-y-0.5">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="font-bold text-zinc-200">
                        Speed ({bench.model}): {bench.tok_per_sec} tok/s
                      </span>
                      <span
                        className={`px-1.5 py-0.5 rounded text-[9px] font-bold uppercase border ${
                          bench.speed_tier === 'fast'
                            ? 'bg-emerald-950/70 text-emerald-300 border-emerald-700/60'
                            : bench.speed_tier === 'moderate'
                            ? 'bg-cyan-950/70 text-cyan-300 border-cyan-700/60'
                            : 'bg-amber-950/70 text-amber-300 border-amber-700/60'
                        }`}
                      >
                        {bench.speed_tier}
                      </span>
                      <span className="text-[10px] text-zinc-500">
                        prompt {bench.prompt_tok_per_sec} tok/s • timeout {Math.round((bench.recommended_wall_time_sec || 600) / 60)}m
                      </span>
                    </div>
                    <div className="text-[10px] text-zinc-400">{bench.recommendation}</div>
                  </div>
                ) : (
                  <span>
                    Run a quick 5–10s speed test to auto-tune timeouts &amp; slow-CPU warnings for{' '}
                    <span className="text-zinc-200 font-bold">{benchKey || 'your model'}</span>.
                  </span>
                )}
              </div>
              <button
                type="button"
                disabled={aiBenchmarkRunning || installedModels.length === 0 || !onRunAiBenchmark}
                onClick={() => onRunAiBenchmark && onRunAiBenchmark(benchKey || null)}
                className="px-2.5 py-1 bg-zinc-900 hover:bg-zinc-800 disabled:opacity-40 border border-cyan-700/70 text-cyan-300 font-bold rounded text-[10px] uppercase tracking-wider cursor-pointer shrink-0"
              >
                {aiBenchmarkRunning ? 'Benchmarking...' : bench ? 'Re-run Benchmark' : 'Run Speed Benchmark'}
              </button>
            </div>
          );
        })()}
      </div>

      {/* Manage Installed Local Models + Download New */}
      <div className="p-3.5 bg-black/40 border border-zinc-800 rounded space-y-3">
        <div className="font-bold text-white uppercase text-[11px]">
          {t('cfgLocalModelsTitle', { count: installedModels.length })}
        </div>

        {installedModels.length === 0 ? (
          <div className="p-2.5 bg-zinc-950/70 border border-zinc-800 rounded text-[11px] text-zinc-400">
            {t('cfgNoModelsInstalled')}
          </div>
        ) : (
          <div className="max-h-40 overflow-y-auto space-y-1.5 pr-1">
            {installedModels.map((m) => {
              const isLoaded = loadedModels.includes(m);
              const isDefault = m === aiModel;
              const hasUpdate = modelUpdatesMap.has(m);
              return (
                <div
                  key={m}
                  className="flex items-center justify-between gap-2 px-2.5 py-1.5 bg-zinc-950 border border-zinc-800 rounded text-[11px]"
                >
                  <div className="flex items-center gap-2 min-w-0">
                    <span className="text-zinc-100 font-bold truncate">{m}</span>
                    {isDefault && (
                      <span className="px-1.5 py-0.5 bg-cyan-950 text-cyan-300 border border-cyan-700 rounded text-[9px] font-bold">
                        {t('cfgBadgeDefault')}
                      </span>
                    )}
                    {isLoaded && (
                      <span className="px-1.5 py-0.5 bg-emerald-950 text-emerald-300 border border-emerald-700 rounded text-[9px] font-bold animate-pulse">
                        {t('cfgBadgeInRam')}
                      </span>
                    )}
                    {hasUpdate && (
                      <span className="px-1.5 py-0.5 bg-amber-950 text-amber-300 border border-amber-700 rounded text-[9px] font-bold">
                        Update Available
                      </span>
                    )}
                  </div>
                  <div className="flex items-center gap-1.5 shrink-0">
                    {hasUpdate && (
                      <button
                        type="button"
                        disabled={aiBusy || aiDownload?.active}
                        onClick={() => runAiAction('update_model', m)}
                        className="px-2 py-0.5 bg-emerald-700 hover:bg-emerald-600 text-white rounded text-[10px] font-bold cursor-pointer"
                      >
                        Update
                      </button>
                    )}
                    {!isDefault && (
                      <button
                        type="button"
                        onClick={() => handleSelectDefaultModel(m)}
                        className="px-2 py-0.5 bg-zinc-800 hover:bg-zinc-700 text-cyan-300 rounded text-[10px] font-bold cursor-pointer"
                      >
                        {t('cfgBtnUse')}
                      </button>
                    )}
                    {isLoaded && (
                      <button
                        type="button"
                        disabled={aiBusy}
                        onClick={() => runAiAction('unload', m)}
                        className="px-2 py-0.5 bg-amber-950/60 hover:bg-amber-900/70 border border-amber-700 text-amber-300 rounded text-[10px] font-bold cursor-pointer"
                      >
                        {t('cfgBtnUnload')}
                      </button>
                    )}
                    <button
                      type="button"
                      disabled={aiBusy}
                      onClick={() => runAiAction('delete', m)}
                      className="p-1 text-rose-400 hover:text-rose-300 hover:bg-rose-950/40 rounded cursor-pointer"
                      title={t('cfgDeleteModelTitle', { model: m })}
                    >
                      <Trash2 className="w-3.5 h-3.5" />
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        )}

        {/* Download / Pull New Model */}
        <div className="pt-2 border-t border-zinc-800/80 space-y-2">
          <div className="text-[11px] text-zinc-400 font-bold uppercase">{t('cfgPullTitle')}</div>
          <div className="flex gap-2">
            <input
              type="text"
              value={pullModelInput}
              onChange={(e) => setPullModelInput(e.target.value)}
              placeholder={t('cfgPullPlaceholder')}
              className="flex-1 bg-zinc-950 border border-zinc-700 rounded px-2.5 py-1.5 text-xs text-white outline-none focus:border-[#00F0FF]"
            />
            {aiDownload?.active ? (
              <button
                type="button"
                onClick={() => runAiAction('cancel')}
                className="px-3 py-1.5 bg-red-700 hover:bg-red-600 text-white font-bold rounded text-xs cursor-pointer"
              >
                {t('cfgBtnCancelPull')}
              </button>
            ) : (
              <button
                type="button"
                disabled={aiBusy || !pullModelInput.trim()}
                onClick={() => runAiAction('pull', pullModelInput.trim())}
                className="px-3 py-1.5 bg-cyan-700 hover:bg-cyan-600 disabled:opacity-40 text-white font-bold rounded text-xs flex items-center gap-1.5 cursor-pointer"
              >
                <Download className="w-3.5 h-3.5" />
                <span>{t('cfgBtnPullModel')}</span>
              </button>
            )}
          </div>
          <div className="flex flex-wrap gap-1.5">
            {['gemma3:1b', 'gemma3:4b', 'gemma4:e2b', 'gemma4:e4b', 'gemma4:26b', 'gemma4:31b'].map((preset) => (
              <button
                key={preset}
                type="button"
                onClick={() => setPullModelInput(preset)}
                className={`px-2 py-0.5 border rounded text-[10px] cursor-pointer ${
                  pullModelInput === preset
                    ? 'bg-cyan-950/70 border-cyan-500 text-cyan-200 font-bold'
                    : 'bg-zinc-900 hover:bg-zinc-800 border-zinc-700 text-zinc-300'
                }`}
              >
                {preset}{preset !== 'gemma3:1b' ? ' (Vision)' : ''}
              </button>
            ))}
          </div>

          {/* Live Inline Engine Install & Model Download Progress */}
          {aiDownload && (aiDownload.active || ['COMPLETED', 'ERROR', 'CANCELLED'].includes(aiDownload.status)) && (
            <div className="mt-2 p-3 bg-zinc-950/90 border border-cyan-500/40 rounded space-y-1.5">
              <div className="flex items-center justify-between text-[11px]">
                <span className="font-bold text-cyan-300">
                  {aiDownload.phase_label || t('cfgInstallingAi')}
                </span>
                <span className="text-zinc-300 font-bold">
                  {Math.round(aiDownload.percent || 0)}%
                </span>
              </div>
              <div className="w-full h-2 bg-zinc-800 rounded-full overflow-hidden">
                <div
                  className={`h-full transition-all duration-300 ${
                    aiDownload.status === 'ERROR'
                      ? 'bg-rose-500'
                      : aiDownload.status === 'COMPLETED'
                      ? 'bg-emerald-500'
                      : 'bg-gradient-to-r from-cyan-500 to-purple-500'
                  }`}
                  style={{ width: `${Math.max(4, Math.min(100, aiDownload.percent || 0))}%` }}
                />
              </div>
              <div className="flex items-center justify-between text-[10px] text-zinc-400">
                <span className="truncate pr-2">
                  {aiDownload.error || aiDownload.status_text || t('cfgWorking')}
                </span>
                {aiDownload.active && aiDownload.speed_mbps > 0 && (
                  <span className="shrink-0 text-cyan-400">
                    {aiDownload.speed_mbps} MB/s {aiDownload.eta_sec > 0 ? `• ETA ${aiDownload.eta_sec}s` : ''}
                  </span>
                )}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
});

export default LocalAiSection;
