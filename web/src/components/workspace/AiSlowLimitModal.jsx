import React from 'react';
import { AlertTriangle, Power, Play, X, Clock, Cpu } from 'lucide-react';

function formatElapsed(totalSeconds) {
  const sec = Math.max(0, Math.floor(Number(totalSeconds) || 0));
  const mins = Math.floor(sec / 60);
  const rem = sec % 60;
  return `${mins}m ${String(rem).padStart(2, '0')}s`;
}

function formatLimit(limitSeconds) {
  const sec = Math.max(0, Math.round(Number(limitSeconds) || 240));
  if (sec >= 60 && sec % 60 === 0) {
    return `${sec / 60}m`;
  }
  return formatElapsed(sec);
}

/**
 * Non-blocking popup shown when a Local AI inference task exceeds the soft time
 * limit on slower hardware. Inference continues in the background without a hard
 * timeout, and the user can either dismiss to keep waiting or terminate immediately.
 */
export default function AiSlowLimitModal({
  show,
  theme,
  t,
  aiTask,
  onContinue,
  onTerminate,
}) {
  if (!show || !aiTask?.active) return null;

  const limitLabel = formatLimit(aiTask.time_limit_seconds || 240);
  const elapsedLabel = formatElapsed(aiTask.elapsed_seconds);
  const tps = Number(aiTask.tok_per_sec || 0);
  const model = aiTask.model || 'Local AI';
  const taskLabel = aiTask.task_label || t('aiTaskDefault');
  const detail = aiTask.detail || aiTask.step || t('aiWorkingDefault');

  return (
    <div
      className="fixed inset-0 z-[70] flex items-center justify-center bg-black/80 backdrop-blur-sm p-4"
      role="dialog"
      aria-modal="true"
      aria-labelledby="ai-slow-limit-title"
    >
      <div className={`w-full max-w-lg border-2 border-amber-500/80 ${theme.panelBg} rounded-xl shadow-[0_0_40px_rgba(245,158,11,0.28)] overflow-hidden font-mono text-xs`}>
        <div className="flex items-center justify-between px-4 py-3 bg-[#18140d] border-b border-amber-500/40">
          <div className="flex items-center gap-2 min-w-0">
            <AlertTriangle className="w-4 h-4 text-amber-400 shrink-0" />
            <span
              id="ai-slow-limit-title"
              className="font-extrabold text-amber-300 uppercase tracking-wider truncate"
            >
              {t('aiSlowLimitModalTitle')}
            </span>
          </div>
          <button
            type="button"
            onClick={onContinue}
            className="text-zinc-400 hover:text-white p-1 rounded hover:bg-zinc-800 cursor-pointer"
            title={t('aiSlowLimitBtnContinue')}
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="p-4 space-y-3">
          <p className="text-zinc-200 leading-relaxed">
            {t('aiSlowLimitModalDesc', { limit: limitLabel, model })}
          </p>

          <div className="p-3 bg-black/60 border border-amber-800/60 rounded space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2 text-[11px]">
              <div className="flex items-center gap-1.5 text-amber-200 font-bold">
                <Cpu className="w-3.5 h-3.5 text-[#FCEE09]" />
                <span>{taskLabel}</span>
                <span className="px-1.5 py-0.5 text-[10px] rounded bg-purple-950/90 border border-purple-600/60 text-purple-200">
                  {model}
                </span>
              </div>
              <div className="flex items-center gap-2 text-amber-400 font-bold">
                <Clock className="w-3.5 h-3.5" />
                <span>{elapsedLabel}</span>
                {tps > 0 && (
                  <span className="text-[#00F0FF]">
                    • {tps.toFixed(1)} tok/s
                  </span>
                )}
              </div>
            </div>
            <div className="text-[11px] text-zinc-400 truncate">
              {detail}
            </div>
          </div>

          <p className="text-[11px] text-zinc-400 leading-relaxed">
            {t('aiSlowLimitModalTip')}
          </p>
        </div>

        <div className="px-4 py-3 bg-[#101016] border-t border-zinc-800 flex flex-wrap items-center justify-end gap-2">
          <button
            type="button"
            onClick={onContinue}
            className="px-3 py-1.5 bg-zinc-900 hover:bg-zinc-800 border border-emerald-500/70 text-emerald-300 font-bold rounded flex items-center gap-1.5 cursor-pointer"
          >
            <Play className="w-3.5 h-3.5" />
            <span>{t('aiSlowLimitBtnContinue')}</span>
          </button>
          <button
            type="button"
            onClick={onTerminate}
            className="px-3 py-1.5 bg-rose-950 hover:bg-rose-800 border border-rose-500 text-rose-100 font-extrabold rounded flex items-center gap-1.5 cursor-pointer"
          >
            <Power className="w-3.5 h-3.5" />
            <span>{t('aiSlowLimitBtnTerminate')}</span>
          </button>
        </div>
      </div>
    </div>
  );
}
