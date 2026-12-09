import React, { useEffect } from 'react';
import { Unplug, Trash2, FileCheck2, X } from 'lucide-react';

export default function DisconnectModal({
  isOpen,
  onClose,
  onDisconnectKeep,
  onDisconnectClear,
  selectedPort,
  machineModel,
  t,
}) {
  useEffect(() => {
    if (!isOpen) return;
    const onKeyDown = (e) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [isOpen, onClose]);

  if (!isOpen) return null;

  return (
    <div
      className="fixed inset-0 z-[90] flex items-center justify-center bg-black/75 backdrop-blur-sm p-4"
      onClick={onClose}
    >
      <div
        className="w-full max-w-md rounded-lg border border-rose-500/50 bg-[#0d0d14] shadow-2xl overflow-hidden font-mono"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between px-4 py-3 border-b border-zinc-800 bg-rose-950/30">
          <div className="flex items-center space-x-2 text-rose-300">
            <Unplug className="w-4 h-4 text-rose-400" />
            <h2 className="text-xs font-extrabold uppercase tracking-wider">
              {t('disconnectModalTitle')}
            </h2>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="text-zinc-400 hover:text-white transition-colors"
            aria-label={t('disconnectCancel')}
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="p-4 space-y-3 text-xs text-zinc-300">
          <p className="leading-relaxed">
            {t('disconnectModalDesc', {
              port: selectedPort || '---',
              model: machineModel ? ` (${machineModel})` : '',
            })}
          </p>

          <div className="space-y-2 pt-1">
            <button
              type="button"
              onClick={onDisconnectKeep}
              className="w-full flex items-start space-x-3 p-3 rounded border border-cyan-600/60 bg-cyan-950/30 hover:bg-cyan-900/40 text-left transition-colors cursor-pointer"
            >
              <FileCheck2 className="w-4 h-4 text-cyan-400 shrink-0 mt-0.5" />
              <div>
                <div className="text-xs font-extrabold text-cyan-200 uppercase tracking-wider">
                  {t('disconnectKeepBtn')}
                </div>
                <div className="text-[11px] text-zinc-400 mt-0.5">
                  {t('disconnectKeepHint')}
                </div>
              </div>
            </button>

            <button
              type="button"
              onClick={onDisconnectClear}
              className="w-full flex items-start space-x-3 p-3 rounded border border-rose-600/60 bg-rose-950/30 hover:bg-rose-900/45 text-left transition-colors cursor-pointer"
            >
              <Trash2 className="w-4 h-4 text-rose-400 shrink-0 mt-0.5" />
              <div>
                <div className="text-xs font-extrabold text-rose-200 uppercase tracking-wider">
                  {t('disconnectClearBtn')}
                </div>
                <div className="text-[11px] text-zinc-400 mt-0.5">
                  {t('disconnectClearHint')}
                </div>
              </div>
            </button>
          </div>
        </div>

        <div className="flex justify-end px-4 py-2.5 border-t border-zinc-800 bg-black/40">
          <button
            type="button"
            onClick={onClose}
            className="px-3 py-1 text-xs font-bold text-zinc-300 hover:text-white bg-zinc-800/70 hover:bg-zinc-700/70 border border-zinc-700 rounded transition-colors cursor-pointer"
          >
            {t('disconnectCancel')}
          </button>
        </div>
      </div>
    </div>
  );
}
