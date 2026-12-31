import { useEffect, useRef, useCallback } from 'react';
import { FileText, Printer, Download, ExternalLink, X, AlertTriangle, Loader2 } from 'lucide-react';

export default function ServiceReportModal({
  isOpen,
  onClose,
  html = '',
  loading = false,
  error = '',
  machineModel = '',
  t,
}) {
  const iframeRef = useRef(null);

  useEffect(() => {
    if (!isOpen) return undefined;
    const onKeyDown = (e) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [isOpen, onClose]);

  const handlePrint = useCallback(() => {
    try {
      const win = iframeRef.current?.contentWindow;
      if (win) {
        win.focus();
        win.print();
      }
    } catch {
      // Fallback: ignore if WebView blocks print
    }
  }, []);

  const handleDownloadHtml = useCallback(() => {
    if (!html) return;
    const slug = (machineModel || 'appliance')
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, '_')
      .replace(/^_+|_+$/g, '') || 'appliance';
    const stamp = new Date().toISOString().replace(/[-:T]/g, '').slice(0, 14);
    const blob = new Blob([html], { type: 'text/html;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `spectra_service_report_${slug}_${stamp}.html`;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    setTimeout(() => URL.revokeObjectURL(url), 10000);
  }, [html, machineModel]);

  const handleOpenExternal = useCallback(() => {
    if (!html) return;
    const blobUrl = URL.createObjectURL(new Blob([html], { type: 'text/html;charset=utf-8' }));
    window.open(blobUrl, '_blank', 'noopener,noreferrer');
    setTimeout(() => URL.revokeObjectURL(blobUrl), 60000);
  }, [html]);

  if (!isOpen) return null;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 backdrop-blur-sm p-3 sm:p-5"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="w-full max-w-5xl h-[90vh] flex flex-col bg-zinc-950 border border-zinc-700 rounded-lg shadow-2xl overflow-hidden">
        <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-2.5 bg-zinc-900 border-b border-zinc-800">
          <div className="flex items-center space-x-2 text-sm font-bold text-white">
            <FileText className="w-4 h-4 text-sky-400" />
            <span>{t('reportModalTitle')}</span>
          </div>

          <div className="flex items-center space-x-2">
            {html && !loading && !error && (
              <>
                <button
                  type="button"
                  onClick={handlePrint}
                  className="flex items-center space-x-1.5 px-3 py-1.5 bg-sky-600 hover:bg-sky-500 text-white font-bold text-xs rounded transition-colors cursor-pointer"
                >
                  <Printer className="w-3.5 h-3.5" />
                  <span>{t('reportBtnPrint')}</span>
                </button>
                <button
                  type="button"
                  onClick={handleDownloadHtml}
                  className="flex items-center space-x-1.5 px-2.5 py-1.5 bg-zinc-800 hover:bg-zinc-700 border border-zinc-700 text-zinc-200 font-bold text-xs rounded transition-colors cursor-pointer"
                >
                  <Download className="w-3.5 h-3.5" />
                  <span>{t('reportBtnDownload')}</span>
                </button>
                <button
                  type="button"
                  onClick={handleOpenExternal}
                  className="flex items-center space-x-1.5 px-2.5 py-1.5 bg-zinc-800 hover:bg-zinc-700 border border-zinc-700 text-zinc-300 font-bold text-xs rounded transition-colors cursor-pointer"
                  title={t('reportBtnOpenWindow')}
                >
                  <ExternalLink className="w-3.5 h-3.5" />
                </button>
              </>
            )}
            <button
              type="button"
              onClick={onClose}
              className="p-1.5 text-zinc-400 hover:text-white rounded hover:bg-zinc-800 transition-colors cursor-pointer"
              aria-label="Close"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>

        <div className="flex-1 bg-zinc-900 overflow-hidden relative">
          {loading ? (
            <div className="h-full flex flex-col items-center justify-center space-y-3 text-zinc-300">
              <Loader2 className="w-7 h-7 animate-spin text-sky-400" />
              <div className="text-xs font-mono">{t('reportLoading')}</div>
            </div>
          ) : error ? (
            <div className="h-full flex flex-col items-center justify-center p-6 text-center space-y-3">
              <AlertTriangle className="w-8 h-8 text-amber-400" />
              <div className="text-sm font-bold text-white">{t('reportErrorTitle')}</div>
              <div className="text-xs text-zinc-400 max-w-md font-mono">{error}</div>
            </div>
          ) : (
            <iframe
              ref={iframeRef}
              srcDoc={html}
              title={t('reportModalTitle')}
              className="w-full h-full border-0 bg-white"
            />
          )}
        </div>
      </div>
    </div>
  );
}
