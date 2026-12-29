import React from 'react';
import {
  Search,
  CheckCircle2,
  AlertTriangle,
  Send,
  Coffee,
  Wrench,
  Info,
} from 'lucide-react';
import {
  txVal,
  txBeverageName,
  txMaintenanceLabel,
} from '../../i18n/translations';

export const BeveragesTabView = React.memo(function BeveragesTabView({
  theme,
  lang,
  t,
  statsData,
  selectedPort,
  isInterrogating,
  onRunInterrogation,
  bevSearch,
  setBevSearch,
  filteredBeverages,
  totalPreps,
}) {
  return (
    <div className={`p-4 border rounded ${theme.surfaceClass} space-y-3`}>
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-gray-800 pb-2">
        <span className="text-xs font-bold text-gray-300 uppercase tracking-wider flex items-center space-x-1.5">
          <Coffee className="w-4 h-4 text-amber-400" />
          <span>{t('bevRegistryTitle')}</span>
        </span>
        <div className="flex items-center space-x-2">
          <div className="relative">
            <Search className="w-3.5 h-3.5 text-gray-400 absolute left-2.5 top-2" />
            <input
              type="text"
              value={bevSearch}
              onChange={(e) => setBevSearch(e.target.value)}
              placeholder={t('bevSearchPlaceholder')}
              disabled={!statsData}
              className="pl-8 pr-3 py-1 bg-black/40 border border-gray-800 rounded text-xs text-white placeholder-gray-500 outline-none w-48 font-mono disabled:opacity-40"
            />
          </div>
          <span className="text-xs font-mono text-gray-400">
            {statsData ? t('bevSpecialtiesCount', { count: filteredBeverages.length }) : t('bevAwaitingRead')}
          </span>
        </div>
      </div>

      {!statsData ? (
        <div className="p-8 text-center space-y-4 font-mono">
          <div className="w-14 h-14 rounded-full bg-black/40 border border-[#FCEE09]/30 flex items-center justify-center mx-auto text-[#FCEE09]">
            <Coffee className="w-7 h-7 animate-pulse" />
          </div>
          <div className="space-y-1">
            <h3 className="text-sm font-bold text-white uppercase tracking-wider">
              {t('bevEmptyTitle')}
            </h3>
            <p className="text-xs text-zinc-400 max-w-md mx-auto">
              {t('bevEmptyDesc', { port: selectedPort || t('serialPortFallback') })}
            </p>
          </div>
          <div className="pt-1">
            <button
              onClick={onRunInterrogation}
              disabled={isInterrogating || !selectedPort}
              className="px-5 py-2.5 bg-[#FCEE09] hover:bg-yellow-300 text-black font-mono font-bold text-xs uppercase tracking-wider rounded transition-colors disabled:opacity-50"
            >
              {isInterrogating ? t('btnReadingEeprom') : t('btnInterrogateShort')}
            </button>
          </div>
        </div>
      ) : filteredBeverages.length === 0 ? (
        <div className="p-8 text-center text-xs text-zinc-500 font-mono">
          {t('bevNoRecords')}
        </div>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs font-mono">
            <thead>
              <tr className="border-b border-gray-800 text-gray-500 text-[10px] uppercase">
                <th className="py-2 px-3">{t('colCode')}</th>
                <th className="py-2 px-3">{t('colSpecialty')}</th>
                <th className="py-2 px-3">{t('colQty')}</th>
                <th className="py-2 px-3">{t('colShare')}</th>
                <th className="py-2 px-3">{t('colCategory')}</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-gray-800/60">
              {filteredBeverages.map((bev) => {
                const rawCode = bev?.code;
                const hasNumericCode =
                  rawCode !== '' &&
                  rawCode != null &&
                  typeof rawCode !== 'boolean' &&
                  String(rawCode).trim() !== '' &&
                  Number.isFinite(Number(rawCode));
                const codeLabel = hasNumericCode
                  ? `0x${Number(rawCode).toString(16).padStart(2, '0').toUpperCase()}`
                  : String(rawCode || '--').toUpperCase();
                const bevCat = bev?.type || bev?.category || '';
                return (
                <tr key={bev.code} className="hover:bg-white/5 transition-colors">
                  <td className="py-2 px-3 text-gray-500">{codeLabel}</td>
                  <td className="py-2 px-3 font-bold text-white">{txBeverageName(lang, bev.name)}</td>
                  <td className="py-2 px-3 text-amber-400 font-bold">{Number(bev?.count ?? 0).toLocaleString()}</td>
                  <td className="py-2 px-3 text-gray-300">
                    {bev.share || (totalPreps > 0 ? `${((bev.count / totalPreps) * 100).toFixed(1)}%` : '0.0%')}
                  </td>
                  <td className="py-2 px-3">
                    <span className={`px-2 py-0.5 rounded text-[10px] font-bold ${
                      bevCat === 'Milk'
                        ? 'bg-purple-950 text-purple-300 border border-purple-800'
                        : bevCat === 'Water'
                        ? 'bg-cyan-950 text-cyan-300 border border-cyan-800'
                        : bev.is_double || bevCat === 'Double'
                        ? 'bg-amber-950 text-amber-300 border border-amber-800'
                        : 'bg-zinc-800 text-zinc-300 border border-zinc-700'
                    }`}>
                      {txVal(lang, bevCat || (bev.is_double ? 'Double' : 'Single'))}
                    </span>
                  </td>
                </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
});

export const MaintenanceTabView = React.memo(function MaintenanceTabView({
  theme,
  lang,
  t,
  statsData,
  selectedPort,
  isInterrogating,
  onRunInterrogation,
  cleanCount,
  decalcCount,
  totalPreps,
  filterSw,
}) {
  const protoStr = String(statsData?.protocol_mode || statsData?.telemetry?.protocol || '').toLowerCase();
  const isJuraBle = protoStr.includes('ble');
  const isJuraAscii = protoStr.includes('ascii');
  const maintList = Array.isArray(statsData?.maintenance) ? statsData.maintenance : [];
  const cleanEntry = maintList.find((m) => {
    const k = String(m.name || m.label || '').toLowerCase();
    return k === 'cleaning' || (k.includes('clean') && !k.includes('cappu') && !k.includes('milk'));
  });
  const decalcEntry = maintList.find((m) => {
    const k = String(m.name || m.label || '').toLowerCase();
    return k.includes('decalc') || k.includes('descal');
  });
  const filterEntry = maintList.find((m) => {
    const k = String(m.name || m.label || '').toLowerCase();
    return k.includes('filter');
  });

  // Normalize to 0..100 wear% (0 = fresh, 100 = due/red).
  // Jura Smart Connect BLE mode 0x0008 and universal ASCII EEPROM wear counters report wear% directly (100 = due/red);
  // encrypted Smart Connect @TG:C0 reports life remaining% (0 = due/red).
  const toWearPct = (entry) => {
    const raw = entry?.percent ?? entry?.percentage;
    if (raw === null || raw === undefined || Number.isNaN(Number(raw))) return null;
    const clamped = Math.max(0, Math.min(100, Number(raw)));
    return (isJuraBle || isJuraAscii) ? clamped : 100 - clamped;
  };
  const wearStyle = (pct, fallbackBar, fallbackText) => {
    if (pct === null) return { bar: fallbackBar, text: fallbackText };
    if (pct >= 90) return { bar: 'bg-rose-500', text: 'text-rose-400' };
    if (pct >= 70) return { bar: 'bg-amber-500', text: 'text-amber-400' };
    return { bar: 'bg-emerald-500', text: 'text-emerald-400' };
  };

  const cleanWear = toWearPct(cleanEntry);
  const decalcWear = toWearPct(decalcEntry);
  const filterWear = toWearPct(filterEntry);
  const cleanColors = wearStyle(cleanWear, 'bg-emerald-500', 'text-emerald-400');
  const decalcColors = wearStyle(decalcWear, 'bg-amber-500', 'text-amber-400');
  const filterColors = wearStyle(filterWear, 'bg-sky-500', 'text-sky-400');

  return (
    <div className={`p-4 border rounded ${theme.surfaceClass} space-y-4`}>
      <div className="text-xs font-bold text-gray-300 uppercase tracking-wider border-b border-gray-800 pb-2 flex items-center space-x-1.5">
        <Wrench className="w-4 h-4 text-sky-400" />
        <span>{t('maintTitle')}</span>
      </div>

      {!statsData ? (
        <div className="p-8 text-center space-y-4 font-mono">
          <div className="w-14 h-14 rounded-full bg-black/40 border border-[#FCEE09]/30 flex items-center justify-center mx-auto text-[#FCEE09]">
            <Wrench className="w-7 h-7 animate-pulse" />
          </div>
          <div className="space-y-1">
            <h3 className="text-sm font-bold text-white uppercase tracking-wider">
              {t('maintEmptyTitle')}
            </h3>
            <p className="text-xs text-zinc-400 max-w-md mx-auto">
              {t('maintEmptyDesc', { port: selectedPort || t('serialPortFallback') })}
            </p>
          </div>
          <div className="pt-1">
            <button
              onClick={onRunInterrogation}
              disabled={isInterrogating || !selectedPort}
              className="px-5 py-2.5 bg-[#FCEE09] hover:bg-yellow-300 text-black font-mono font-bold text-xs uppercase tracking-wider rounded transition-colors disabled:opacity-50"
            >
              {isInterrogating ? t('btnReadingEeprom') : t('btnInterrogateShort')}
            </button>
          </div>
        </div>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          {/* Wear Percentages or Nivona Real EFSP Counters */}
          {statsData?.vendor === 'Nivona' || statsData?.telemetry?.decalc_counter !== undefined ? (
            <div className="p-3 bg-black/40 border border-gray-800 rounded space-y-2">
              <div className="text-xs font-bold text-gray-400 uppercase font-mono mb-2">
                NIVONA EFSP SERVICE &amp; CALIBRATION COUNTERS
              </div>
              <div className="space-y-1.5 font-mono text-xs">
                {[
                  {
                    label: 'Descaling Counter',
                    val: statsData?.telemetry?.decalc_counter,
                    cls: 'text-amber-400',
                  },
                  {
                    label: 'Brew Unit Cleaning Counter',
                    val: statsData?.telemetry?.cleaning_counter_bu,
                    cls: 'text-emerald-400',
                  },
                  {
                    label: 'Foamer Cleaning Counter',
                    val: statsData?.telemetry?.cleaning_counter_foamer,
                    cls: 'text-emerald-400',
                  },
                  {
                    label: 'Filter Quantity',
                    val:
                      statsData?.telemetry?.filter_qty_ml != null
                        ? `${Number(statsData.telemetry.filter_qty_ml).toLocaleString()} ml`
                        : undefined,
                    cls: 'text-sky-400',
                  },
                  {
                    label: 'Grinder Calibration Correction',
                    val: statsData?.telemetry?.grinding_corr_pct,
                    cls: 'text-cyan-300',
                  },
                  {
                    label: 'Water Hardness Setting',
                    val:
                      statsData?.telemetry?.water_hardness != null
                        ? `${statsData.telemetry.water_hardness}`
                        : undefined,
                    cls: 'text-white',
                  },
                ].map((row) => (
                  <div key={row.label} className="flex justify-between py-1 border-b border-gray-800/60 last:border-0">
                    <span className="text-gray-400">{row.label}:</span>
                    <strong className={row.cls}>
                      {row.val !== undefined && row.val !== null ? String(row.val) : '---'}
                    </strong>
                  </div>
                ))}
              </div>
            </div>
          ) : (
            <div className="p-3 bg-black/40 border border-gray-800 rounded space-y-3">
              <div className="text-xs font-bold text-gray-400 uppercase font-mono">
                {t('maintWearBarsTitle')}
              </div>

              {/* Cleaning */}
              <div className="space-y-1">
                <div className="flex justify-between text-xs font-mono">
                  <span className="text-gray-300">{t('maintCoffeeClean')}</span>
                  <span className={`${cleanColors.text} font-bold`}>
                    {cleanWear != null
                      ? `${cleanWear}%${cleanCount != null ? ` · ${t('maintTotalCycles', { count: cleanCount })}` : ''}`
                      : cleanCount != null
                      ? t('maintTotalCycles', { count: cleanCount })
                      : t('maintNominal')}
                  </span>
                </div>
                <div className="w-full h-2 bg-gray-800 rounded-full overflow-hidden">
                  <div
                    className={`h-full ${cleanColors.bar} transition-all`}
                    style={{
                      width: `${
                        cleanWear != null
                          ? cleanWear
                          : Math.min(100, Math.max(15, totalPreps ? (totalPreps % 180) / 1.8 : 25))
                      }%`,
                    }}
                  />
                </div>
              </div>

              {/* Descaling */}
              <div className="space-y-1">
                <div className="flex justify-between text-xs font-mono">
                  <span className="text-gray-300">{t('maintTbDescaling')}</span>
                  <span className={`${decalcColors.text} font-bold`}>
                    {decalcWear != null
                      ? `${decalcWear}%${decalcCount != null ? ` · ${t('maintTotalCycles', { count: decalcCount })}` : ''}`
                      : decalcCount != null
                      ? t('maintTotalCycles', { count: decalcCount })
                      : t('maintNominal')}
                  </span>
                </div>
                <div className="w-full h-2 bg-gray-800 rounded-full overflow-hidden">
                  <div
                    className={`h-full ${decalcColors.bar} transition-all`}
                    style={{
                      width: `${
                        decalcWear != null
                          ? decalcWear
                          : Math.min(100, Math.max(20, totalPreps ? (totalPreps % 350) / 3.5 : 40))
                      }%`,
                    }}
                  />
                </div>
              </div>

              {/* Filter */}
              {(() => {
                const clarisSetting = statsData?.machine_settings?.claris_filter_active;
                const clarisActiveFromEeprom =
                  clarisSetting && typeof clarisSetting === 'object'
                    ? Boolean(clarisSetting.active)
                    : false;
                const isFilterActive = Boolean(filterSw?.active) || clarisActiveFromEeprom;
                return (
                  <div className="space-y-1">
                    <div className="flex justify-between text-xs font-mono">
                      <span className="text-gray-300">{t('maintClarisFilter')}</span>
                      <span className={`${filterColors.text} font-bold`}>
                        {filterWear != null
                          ? `${filterWear}%${filterEntry?.count != null ? ` · ${t('maintTotalCycles', { count: filterEntry.count })}` : ''}`
                          : isFilterActive
                          ? t('maintFilterActive')
                          : t('maintFilterBypass')}
                      </span>
                    </div>
                    <div className="w-full h-2 bg-gray-800 rounded-full overflow-hidden">
                      <div
                        className={`h-full ${filterColors.bar} transition-all`}
                        style={{
                          width: `${filterWear != null ? filterWear : isFilterActive ? 60 : 0}%`,
                        }}
                      />
                    </div>
                  </div>
                );
              })()}
            </div>
          )}

          {/* Maintenance Counters */}
          <div className="p-3 bg-black/40 border border-gray-800 rounded space-y-2">
            <div className="text-xs font-bold text-gray-400 uppercase font-mono mb-2">
              {t('maintCounterAuditTitle')}
            </div>
            <div className="space-y-1.5 font-mono text-xs">
              {statsData.maintenance && statsData.maintenance.length > 0 ? (
                statsData.maintenance.map((m, idx) => {
                  const rowWear = toWearPct(m);
                  const rowColors = wearStyle(rowWear, '', 'text-zinc-400');
                  return (
                    <div key={idx} className="flex justify-between py-1 border-b border-gray-800/60 last:border-0">
                      <span className="text-gray-400">{txMaintenanceLabel(lang, m.label || m.name)}:</span>
                      <strong className="text-white">
                        {m.count?.toLocaleString() ?? 0} {t('maintCyclesSuffix')}
                        {rowWear != null && (
                          <span className={`ml-2 ${rowColors.text}`}>({rowWear}%)</span>
                        )}
                      </strong>
                    </div>
                  );
                })
              ) : (
                <div className="text-zinc-500 text-xs py-2">{t('maintNoRecords')}</div>
              )}
            </div>
          </div>

          {/* Extended Mechanical & Wear Telemetry (EEPROM 74-EF catalog) */}
          {(() => {
            const wt = statsData?.wear_telemetry && typeof statsData.wear_telemetry === 'object'
              ? statsData.wear_telemetry
              : {};
            const tel = statsData?.telemetry && typeof statsData.telemetry === 'object'
              ? statsData.telemetry
              : {};
            const buInits = wt.bu_initializations ?? tel.bu_initializations;
            const buRatio = wt.bu_inits_per_100_cups ?? tel.bu_inits_per_100_cups;
            const opHours = wt.operating_hours ?? tel.operating_hours;
            const switchOns = wt.switch_ons ?? tel.switch_ons;
            const grinderFmt = wt.grinder_formatted ?? tel.grinder_formatted;
            const grinderSec = wt.grinder_seconds ?? tel.grinder_seconds;
            const coffeeWaterL = wt.coffee_water_liters ?? tel.coffee_water_liters ?? tel.water_dispensed_liters;
            const filterWaterL = wt.filter_water_liters ?? tel.filter_water_liters;
            const waterHard = wt.water_hardness_dh ?? tel.water_hardness_dh;

            const wearCards = [
              buInits != null && {
                key: 'bu',
                label: 'Brew Unit Initializations',
                val: `${Number(buInits).toLocaleString()} cycles`,
                sub: buRatio != null ? `${buRatio} / 100 cups` : null,
                cls: buRatio != null && buRatio > 180 ? 'text-amber-300' : 'text-sky-300',
              },
              opHours != null && {
                key: 'hours',
                label: 'Machine Operating Time',
                val: `${Number(opHours).toLocaleString()} h`,
                sub: null,
                cls: 'text-emerald-300',
              },
              (grinderFmt || grinderSec != null) && {
                key: 'grinder',
                label: 'Grinder Runtime',
                val: grinderFmt || `${Number(grinderSec).toLocaleString()} s`,
                sub: grinderSec != null ? `${Number(grinderSec).toLocaleString()} sec` : null,
                cls: grinderSec != null && Number(grinderSec) >= 36000 ? 'text-amber-300' : 'text-white',
              },
              switchOns != null && {
                key: 'switchons',
                label: 'Machine Switch-Ons',
                val: `${Number(switchOns).toLocaleString()} cycles`,
                sub: null,
                cls: 'text-zinc-200',
              },
              coffeeWaterL != null && {
                key: 'cwater',
                label: 'Total Coffee Water',
                val: `${Number(coffeeWaterL).toLocaleString()} L`,
                sub: null,
                cls: 'text-cyan-300',
              },
              filterWaterL != null && {
                key: 'fwater',
                label: 'Filter Water Consumed',
                val: `${Number(filterWaterL).toLocaleString()} L`,
                sub: null,
                cls: 'text-cyan-300',
              },
              waterHard != null && Number(waterHard) > 0 && {
                key: 'hardness',
                label: 'Water Hardness',
                val: `${waterHard} °dH`,
                sub: null,
                cls: 'text-zinc-200',
              },
            ].filter(Boolean);

            if (wearCards.length === 0) return null;
            return (
              <div className="md:col-span-2 p-3 bg-black/40 border border-gray-800 rounded space-y-2">
                <div className="text-xs font-bold text-gray-400 uppercase font-mono">
                  Extended Mechanical &amp; Wear Telemetry
                </div>
                <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 gap-2 font-mono text-xs">
                  {wearCards.map((c) => (
                    <div key={c.key} className="p-2.5 bg-black/50 border border-gray-800/80 rounded space-y-0.5">
                      <div className="text-[10px] text-gray-400 uppercase">{c.label}</div>
                      <div className={`text-sm font-bold ${c.cls}`}>{c.val}</div>
                      {c.sub && <div className="text-[10px] text-gray-500">{c.sub}</div>}
                    </div>
                  ))}
                </div>
              </div>
            );
          })()}
        </div>
      )}
    </div>
  );
});

export const AlertsTabView = React.memo(function AlertsTabView({
  theme,
  t,
  statsData,
  selectedPort,
  isInterrogating,
  onRunInterrogation,
}) {
  return (
    <div className={`p-4 border rounded ${theme.surfaceClass} space-y-3`}>
      <div className="text-xs font-bold text-gray-300 uppercase tracking-wider border-b border-gray-800 pb-2 flex items-center space-x-1.5">
        <AlertTriangle className="w-4 h-4 text-rose-400" />
        <span>{t('alertsTitle')}</span>
      </div>

      {!statsData ? (
        <div className="p-8 text-center space-y-4 font-mono">
          <div className="w-14 h-14 rounded-full bg-black/40 border border-[#FCEE09]/30 flex items-center justify-center mx-auto text-[#FCEE09]">
            <AlertTriangle className="w-7 h-7 animate-pulse" />
          </div>
          <div className="space-y-1">
            <h3 className="text-sm font-bold text-white uppercase tracking-wider">
              {t('alertsEmptyTitle')}
            </h3>
            <p className="text-xs text-zinc-400 max-w-md mx-auto">
              {t('alertsEmptyDesc', { port: selectedPort || t('serialPortFallback') })}
            </p>
          </div>
          <div className="pt-1">
            <button
              onClick={onRunInterrogation}
              disabled={isInterrogating || !selectedPort}
              className="px-5 py-2.5 bg-[#FCEE09] hover:bg-yellow-300 text-black font-mono font-bold text-xs uppercase tracking-wider rounded transition-colors disabled:opacity-50"
            >
              {isInterrogating ? t('btnReadingEeprom') : t('btnInterrogateShort')}
            </button>
          </div>
        </div>
      ) : (
        <div className="space-y-2 text-xs font-mono">
          {statsData.alerts && statsData.alerts.length > 0 ? (
            statsData.alerts.map((al, idx) => {
              const isBlocking = al && typeof al === 'object' ? al.blocking !== false : true;
              const alertText =
                typeof al === 'string'
                  ? al
                  : (al?.name || al?.message || al?.title || String(al));
              const badgeText =
                (al && typeof al === 'object' && al.severity) ||
                (isBlocking ? 'ALARM' : t('alertsReadyBadge'));
              return (
                <div
                  key={idx}
                  className={`flex items-center justify-between p-3 bg-black/40 border rounded ${
                    isBlocking ? 'border-rose-900/60' : 'border-emerald-900/60'
                  }`}
                >
                  <div className="flex items-center space-x-2">
                    {isBlocking ? (
                      <AlertTriangle className="w-4 h-4 text-rose-400" />
                    ) : (
                      <CheckCircle2 className="w-4 h-4 text-emerald-400" />
                    )}
                    <span className={`font-bold ${isBlocking ? 'text-rose-300' : 'text-emerald-300'}`}>
                      {alertText}
                    </span>
                  </div>
                  <span
                    className={`px-2 py-0.5 rounded text-[10px] font-bold border ${
                      isBlocking
                        ? 'bg-rose-950 text-rose-400 border-rose-700'
                        : 'bg-emerald-950 text-emerald-400 border-emerald-700'
                    }`}
                  >
                    {badgeText}
                  </span>
                </div>
              );
            })
          ) : (
            <div className="flex items-center justify-between p-3 bg-black/40 border border-emerald-900/60 rounded">
              <div className="flex items-center space-x-2">
                <CheckCircle2 className="w-4 h-4 text-emerald-400" />
                <span className="font-bold text-emerald-300">{t('alertsReadyNominal')}</span>
              </div>
              <span className="px-2 py-0.5 rounded text-[10px] font-bold bg-emerald-950 text-emerald-400 border border-emerald-700">
                {t('alertsReadyBadge')}
              </span>
            </div>
          )}

          {(() => {
            const rawErrObj =
              statsData?.error_counters && typeof statsData.error_counters === 'object' && Object.keys(statsData.error_counters).length > 0
                ? statsData.error_counters
                : statsData?.live_sensors?.error_counters && typeof statsData.live_sensors.error_counters === 'object'
                  ? statsData.live_sensors.error_counters
                  : null;
            const errEntries = rawErrObj ? Object.entries(rawErrObj) : [];
            const historyList = Array.isArray(statsData?.error_history) ? statsData.error_history : [];
            const bitModeLabels = new Set(
              historyList.filter((h) => h && h.mode === 'bit' && h.tripped).map((h) => h.label)
            );
            const tel = statsData?.telemetry || {};
            const nivonaFaults = [
              { key: 'ntc_faults', label: 'NTC Sensor Faults', val: tel.ntc_faults },
              { key: 'brew_unit_faults', label: 'Brew Unit Faults', val: tel.brew_unit_faults },
              { key: 'no_heat_faults', label: 'No-Heat Faults', val: tel.no_heat_faults },
              { key: 'motor_valve_faults', label: 'Motor / Valve Faults', val: tel.motor_valve_faults },
              { key: 'system_errors', label: 'System Errors', val: tel.system_errors },
            ].filter((r) => r.val !== undefined && r.val !== null);
            const faultRows =
              errEntries.length > 0
                ? errEntries.map(([label, val]) => ({
                    key: label,
                    label,
                    val: bitModeLabels.has(label) ? 'Latched' : val,
                    isTripped: bitModeLabels.has(label) || (Number.isFinite(Number(val)) && Number(val) > 0),
                  }))
                : nivonaFaults.map((r) => ({
                    ...r,
                    isTripped: Number.isFinite(Number(r.val)) && Number(r.val) > 0,
                  }));
            if (faultRows.length === 0) return null;
            return (
              <div className="p-3 bg-black/40 border border-gray-800 rounded space-y-2">
                <div className="text-gray-400 font-bold uppercase text-[11px]">
                  Recorded Hardware Fault Counters
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                  {faultRows.map((row) => {
                    const hasFaults = Boolean(row.isTripped);
                    return (
                      <div
                        key={row.key}
                        className={`flex items-center justify-between px-2.5 py-1.5 rounded border ${
                          hasFaults
                            ? 'bg-amber-950/30 border-amber-700/60 text-amber-200'
                            : 'bg-black/40 border-gray-800/80 text-gray-300'
                        }`}
                      >
                        <span>{row.label}</span>
                        <strong className={hasFaults ? 'text-amber-300' : 'text-emerald-400'}>
                          {row.val}
                        </strong>
                      </div>
                    );
                  })}
                </div>
              </div>
            );
          })()}

          <div className="p-3 bg-black/40 border border-gray-800 rounded space-y-1">
            <div className="text-gray-400 font-bold">{t('alertsHistTitle')}</div>
            <div className="text-gray-500 text-[11px]">
              {t('alertsHistDesc', { model: statsData.machine_model || 'Appliance' })}
            </div>
          </div>
        </div>
      )}
    </div>
  );
});

export const SystemIdentityTabView = React.memo(function SystemIdentityTabView({
  theme,
  t,
  statsData,
  liveData,
  selectedPort,
  isInterrogating,
  onRunInterrogation,
  onConfirmModel,
}) {
  return (
    <div className={`p-4 border rounded ${theme.surfaceClass} space-y-4`}>
      <div className="text-xs font-bold text-gray-300 uppercase tracking-wider border-b border-gray-800 pb-2 flex items-center space-x-1.5">
        <Info className="w-4 h-4 text-sky-400" />
        <span>{t('identityTitle')}</span>
      </div>

      {!statsData ? (
        <div className="p-8 text-center space-y-4 font-mono">
          <div className="w-14 h-14 rounded-full bg-black/40 border border-[#FCEE09]/30 flex items-center justify-center mx-auto text-[#FCEE09]">
            <Info className="w-7 h-7 animate-pulse" />
          </div>
          <div className="space-y-1">
            <h3 className="text-sm font-bold text-white uppercase tracking-wider">
              {t('identityEmptyTitle')}
            </h3>
            <p className="text-xs text-zinc-400 max-w-md mx-auto">
              {t('identityEmptyDesc', { port: selectedPort || t('serialPortFallback') })}
            </p>
          </div>
          <div className="pt-1">
            <button
              onClick={onRunInterrogation}
              disabled={isInterrogating || !selectedPort}
              className="px-5 py-2.5 bg-[#FCEE09] hover:bg-yellow-300 text-black font-mono font-bold text-xs uppercase tracking-wider rounded transition-colors disabled:opacity-50"
            >
              {isInterrogating ? t('btnReadingEeprom') : t('btnInterrogateShort')}
            </button>
          </div>
        </div>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4 text-xs font-mono">
          <div className="p-3 bg-black/40 border border-gray-800 rounded space-y-2">
            <div className="text-gray-500 font-bold uppercase text-[10px]">{t('electronicIdentity')}</div>
            <div className="flex justify-between items-center py-1 border-b border-gray-800/60 gap-2">
              <span className="text-gray-400">{t('lblMachineModel')}</span>
              <span className="flex items-center gap-1.5">
                <strong className="text-white">{statsData?.machine_model || '---'}</strong>
                {statsData?.article_number && statsData.article_number !== 'N/A' && statsData.article_number !== 'Unknown' && (
                  <span className="text-[10px] px-1.5 py-0.5 rounded bg-sky-950/70 border border-sky-700/60 text-sky-300">
                    #{statsData.article_number}
                  </span>
                )}
                {statsData?.detection_confidence && (
                  <span
                    className={`text-[9px] px-1.5 py-0.5 rounded border uppercase ${
                      statsData.detection_confidence === 'high'
                        ? 'bg-emerald-950/70 border-emerald-700/60 text-emerald-300'
                        : statsData.detection_confidence === 'medium'
                          ? 'bg-amber-950/70 border-amber-700/60 text-amber-300'
                          : 'bg-rose-950/70 border-rose-700/60 text-rose-300'
                    }`}
                    title={statsData.detection_source || ''}
                  >
                    {statsData.detection_source || statsData.detection_confidence}
                  </span>
                )}
              </span>
            </div>
            <div className="flex justify-between py-1 border-b border-gray-800/60">
              <span className="text-gray-400">{t('lblFirmwareString')}</span>
              <strong className="text-sky-400">{statsData?.firmware_string || '---'}</strong>
            </div>
            {statsData?.telemetry?.software_version_display &&
              statsData.telemetry.software_version_display !== 'N/A' && (
              <div className="flex justify-between items-center py-1 border-b border-gray-800/60 gap-2">
                <span className="text-gray-400">Display / Sub-MCU (TY$:):</span>
                <span className="flex items-center gap-1.5">
                  <strong className="text-cyan-300">{statsData.telemetry.software_version_display}</strong>
                  {(() => {
                    const bi = statsData?.board_interlock || statsData?.telemetry?.board_interlock;
                    if (!bi || !bi.status || bi.status === 'not_applicable') return null;
                    const badgeCfg =
                      bi.status === 'mismatch'
                        ? { cls: 'bg-rose-950/80 border-rose-600 text-rose-300', label: 'INTERLOCK MISMATCH' }
                        : bi.status === 'warning'
                          ? { cls: 'bg-amber-950/80 border-amber-600 text-amber-300', label: 'REVISION WARN' }
                          : bi.status === 'verified'
                            ? { cls: 'bg-emerald-950/80 border-emerald-600 text-emerald-300', label: 'INTERLOCK OK' }
                            : { cls: 'bg-sky-950/70 border-sky-700/60 text-sky-300', label: 'FAMILY MATCH' };
                    return (
                      <span
                        className={`text-[9px] px-1.5 py-0.5 rounded border font-bold uppercase ${badgeCfg.cls}`}
                        title={bi.message || ''}
                      >
                        {badgeCfg.label}
                      </span>
                    );
                  })()}
                </span>
              </div>
            )}
            <div className="flex justify-between py-1 border-b border-gray-800/60">
              <span className="text-gray-400">{t('lblEfCode')}</span>
              <strong className="text-amber-400">{statsData?.ef_code || '---'}</strong>
            </div>
            <div className={`flex justify-between py-1 ${statsData?.telemetry?.bf_version ? 'border-b border-gray-800/60' : ''}`}>
              <span className="text-gray-400">{t('lblProtocolMode')}</span>
              <strong className="text-emerald-400">{statsData?.protocol_mode || '---'}</strong>
            </div>
            {statsData?.telemetry?.bf_version && (
              <div className="flex justify-between py-1">
                <span className="text-gray-400">{t('lblDongleFw')}</span>
                <strong className="text-cyan-300">{statsData.telemetry.bf_version}</strong>
              </div>
            )}
          </div>

          <div className="p-3 bg-black/40 border border-gray-800 rounded space-y-2">
            <div className="text-gray-500 font-bold uppercase text-[10px]">{t('electricalSpecs')}</div>
            <div className="flex justify-between py-1 border-b border-gray-800/60">
              <span className="text-gray-400">{t('lblPowerRating')}</span>
              <strong className="text-white">{statsData?.power_spec || '---'}</strong>
            </div>
            <div className="flex justify-between items-center py-1 border-b border-gray-800/60 gap-2">
              <span className="text-gray-400">{t('lblSerialEan')}</span>
              <span className="flex items-center gap-1.5">
                <strong className="text-white">{statsData?.serial_number || '---'}</strong>
                {statsData?.serial_read_status === 'failed' && (
                  <span className="text-[9px] px-1.5 py-0.5 rounded bg-amber-950/70 border border-amber-700/60 text-amber-300">
                    {t('serialReadFailedBadge')}
                  </span>
                )}
                {statsData?.serial_read_status === 'partial' && (
                  <span className="text-[9px] px-1.5 py-0.5 rounded bg-amber-950/70 border border-amber-700/60 text-amber-300">
                    {t('serialReadPartialBadge')}
                  </span>
                )}
              </span>
            </div>
            {((statsData?.ean_code && statsData.ean_code !== 'N/A') ||
              (statsData?.telemetry?.ean_code && statsData.telemetry.ean_code !== 'N/A')) && (
              <div className="flex justify-between py-1 border-b border-gray-800/60 gap-2">
                <span className="text-gray-400">{t('lblEanCode')}</span>
                <strong className="text-gray-200 font-mono text-[11px] truncate max-w-[240px]" title={statsData?.ean_code || statsData?.telemetry?.ean_code}>
                  {statsData?.ean_code && statsData.ean_code !== 'N/A' ? statsData.ean_code : statsData.telemetry.ean_code}
                </strong>
              </div>
            )}
            {((statsData?.production_date && statsData.production_date !== 'N/A') ||
              (statsData?.telemetry?.production_date && statsData.telemetry.production_date !== 'N/A')) && (
              <div className="flex justify-between py-1 border-b border-gray-800/60">
                <span className="text-gray-400">{t('lblProductionDate')}</span>
                <strong className="text-white">
                  {statsData?.production_date && statsData.production_date !== 'N/A' ? statsData.production_date : statsData.telemetry.production_date}
                </strong>
              </div>
            )}
            {statsData?.telemetry?.uchi_production_date && statsData.telemetry.uchi_production_date !== 'N/A' && (
              <div className="flex justify-between py-1 border-b border-gray-800/60">
                <span className="text-gray-400">{t('lblUchiDate')}</span>
                <strong className="text-gray-300">{statsData.telemetry.uchi_production_date}</strong>
              </div>
            )}
            {!(
              statsData?.vendor === 'Nivona' ||
              String(statsData?.protocol_mode || liveData?.protocol || liveData?.capabilities?.protocol || '')
                .toLowerCase()
                .includes('efsp')
            ) ? (
              <div className="flex justify-between py-1 border-b border-gray-800/60">
                <span className="text-gray-400">{t('lblRawHz')}</span>
                <strong className="text-gray-400 truncate max-w-[200px]">{liveData?.raw_status || '---'}</strong>
              </div>
            ) : (
              <div className="flex justify-between py-1 border-b border-gray-800/60">
                <span className="text-gray-400">Vendor / Live Bus:</span>
                <strong className="text-cyan-300 truncate max-w-[220px]">
                  {statsData?.vendor || 'Nivona'} ({liveData?.raw_frames?.primary_cmd || 'EFSP'})
                </strong>
              </div>
            )}
            <div className="flex justify-between py-1">
              <span className="text-gray-400">{t('lblActivePort')}</span>
              <strong className="text-white">{selectedPort}</strong>
            </div>
          </div>
          {(() => {
            const bi = statsData?.board_interlock || statsData?.telemetry?.board_interlock;
            if (!bi || (bi.status !== 'mismatch' && bi.status !== 'warning')) return null;
            const isErr = bi.status === 'mismatch';
            return (
              <div
                className={`md:col-span-2 p-3 rounded border flex items-start gap-2.5 ${
                  isErr
                    ? 'bg-rose-950/40 border-rose-600/70 text-rose-200'
                    : 'bg-amber-950/30 border-amber-600/60 text-amber-200'
                }`}
              >
                <AlertTriangle className={`w-4 h-4 shrink-0 mt-0.5 ${isErr ? 'text-rose-400' : 'text-amber-400'}`} />
                <div className="space-y-0.5">
                  <div className="text-[11px] font-bold uppercase tracking-wider">
                    {isErr ? 'Board Interlock Mismatch Detected' : 'Board Interlock Firmware Revision Warning'}
                  </div>
                  <div className="text-xs opacity-90">{bi.message}</div>
                </div>
              </div>
            );
          })()}
          {(() => {
            const ms = statsData?.machine_settings && typeof statsData.machine_settings === 'object'
              ? Object.entries(statsData.machine_settings).filter(([, v]) => v && typeof v === 'object' && v.value != null)
              : [];
            if (ms.length === 0) return null;
            return (
              <div className="md:col-span-2 p-3 bg-black/40 border border-gray-800 rounded space-y-2">
                <div className="text-gray-500 font-bold uppercase text-[10px]">
                  Machine Settings Snapshot (EEPROM Configuration)
                </div>
                <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 gap-2">
                  {ms.map(([k, item]) => (
                    <div key={k} className="p-2 bg-black/50 border border-gray-800/80 rounded space-y-0.5">
                      <div className="text-[10px] text-gray-400 uppercase truncate" title={item.label || k}>
                        {item.label || k}
                      </div>
                      <div
                        className={`text-xs font-bold truncate ${
                          k === 'claris_filter_active'
                            ? (item.active ? 'text-emerald-300' : 'text-zinc-400')
                            : 'text-white'
                        }`}
                        title={String(item.value)}
                      >
                        {String(item.value)}
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            );
          })()}
          {Array.isArray(statsData?.candidate_models) && statsData.candidate_models.length > 1 && onConfirmModel && (
            <div className={`md:col-span-2 p-3 rounded border space-y-2 ${
              statsData?.detection_confidence !== 'high'
                ? 'bg-amber-950/30 border-amber-600/60'
                : 'bg-black/40 border-gray-800'
            }`}>
              <div className="flex items-center justify-between gap-2">
                <span className="text-[10px] font-bold uppercase tracking-wider text-amber-300">
                  {statsData?.detection_confidence !== 'high'
                    ? 'Shared EF Firmware — Confirm Exact Model Variant'
                    : 'Shared EF Firmware Variants (1-Click Switch)'}
                </span>
                <span className="text-[10px] text-gray-400">{statsData?.ef_code}</span>
              </div>
              <div className="flex flex-wrap gap-2">
                {statsData.candidate_models.map((cand) => {
                  const isCurrent = String(statsData?.article_number || '') === String(cand.article_number || '');
                  return (
                    <button
                      key={`${cand.ef_code}-${cand.article_number}`}
                      type="button"
                      onClick={() => onConfirmModel(cand)}
                      className={`px-2.5 py-1 rounded text-[11px] font-mono border transition-colors ${
                        isCurrent
                          ? 'bg-emerald-900/50 border-emerald-500 text-emerald-200 font-bold'
                          : 'bg-black/50 border-gray-700 text-gray-200 hover:border-amber-400 hover:text-amber-200'
                      }`}
                    >
                      {cand.model_family} {cand.article_number ? `(#${cand.article_number})` : ''}
                    </button>
                  );
                })}
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
});

export const CommandInjectorTabView = React.memo(function CommandInjectorTabView({
  theme,
  t,
  liveData,
  statsData,
  txCommand,
  setTxCommand,
  txResponseHistory,
  onTransmitCommand,
}) {
  const isEfsp =
    String(liveData?.capabilities?.protocol || liveData?.protocol || '').toLowerCase().includes('efsp') ||
    statsData?.vendor === 'Nivona';
  const presetCmds = isEfsp
    ? ['SVE', 'SF', 'SEL', 'SEQ', 'SER 01', 'SMA 01', 'SMI 0B', 'SMI 07', 'SMI 03', 'SMI 09']
    : ['TY:', 'HZ:', 'AS:', 'CS:', 'IC:', 'RT:', 'RE:0028'];

  return (
    <div className="space-y-3">
      <div className={`p-4 border rounded ${theme.surfaceClass} space-y-3`}>
        <div className="text-xs font-bold text-gray-300 uppercase tracking-wider flex items-center space-x-1.5">
          <Send className="w-4 h-4 text-sky-400" />
          <span>{t('injectorTitle')}</span>
        </div>

        {/* Quick Preset Buttons */}
        <div className="flex flex-wrap gap-1.5 text-xs font-mono">
          {presetCmds.map((cmd) => (
            <button
              key={cmd}
              onClick={() => onTransmitCommand(cmd)}
              className="px-2.5 py-1 bg-gray-800 hover:bg-gray-700 text-sky-300 font-bold rounded border border-gray-700"
            >
              {cmd}
            </button>
          ))}
        </div>

        {/* Custom Input */}
        <div className="flex items-center space-x-2">
          <input
            type="text"
            value={txCommand}
            onChange={(e) => setTxCommand(e.target.value)}
            placeholder={
              isEfsp
                ? 'Enter read-only EFSP command (e.g. SVE, SER 01, SMA 01, SMI 0B)'
                : t('injectorPlaceholder')
            }
            className="flex-1 px-3 py-1.5 bg-black/40 border border-gray-800 rounded text-xs text-white font-mono outline-none"
          />
          <button
            onClick={() => onTransmitCommand()}
            className="px-4 py-1.5 bg-sky-600 hover:bg-sky-500 text-white font-bold text-xs rounded font-mono"
          >
            {t('btnSendWireCmd')}
          </button>
        </div>

        {/* Response Log */}
        {txResponseHistory.length > 0 && (
          <div className="space-y-1 pt-2 border-t border-gray-800 font-mono text-xs">
            <div className="text-gray-500 text-[10px] uppercase font-bold">{t('txHistoryTitle')}</div>
            {txResponseHistory.map((h, i) => (
              <div key={i} className="flex justify-between p-1.5 bg-black/40 border border-gray-800/60 rounded">
                <span className="text-sky-300">TX: <strong>{h.cmd}</strong></span>
                <span className="text-emerald-400 font-bold">RX: {h.reply}</span>
                <span className="text-gray-500 text-[10px]">{h.timestamp}</span>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
});
