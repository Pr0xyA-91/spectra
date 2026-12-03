// Shared fallback catalogs, locale lists, and pure helpers for HmiInspectorTab

export const FALLBACK_MODEL_CATALOG = [
  { id: 'gemma3:1b', name: 'Gemma 3 1B (Google Ultra-Light)', min_ram_mb: 1100, disk_mb: 815, languages: '140+ Multilingual (CS/DE/EN)', speed_cpu: 'Fast (~2s/prompt)', supports_vision: false, compatibility: 'COMPATIBLE' },
  { id: 'gemma3:4b', name: 'Gemma 3 4B (Google Lightweight Vision)', min_ram_mb: 3600, disk_mb: 3300, languages: '140+ Multilingual + Photos', speed_cpu: 'Balanced (Vision-Capable)', supports_vision: true, compatibility: 'RECOMMENDED' },
  { id: 'gemma4:e2b', name: 'Gemma 4 E2B (Google Edge Vision + 128K)', min_ram_mb: 6000, disk_mb: 5500, languages: '140+ Multimodal (Text + Photo)', speed_cpu: 'Fast Edge Multimodal (128K ctx)', supports_vision: true, compatibility: 'COMPATIBLE' },
  { id: 'gemma4:e4b', name: 'Gemma 4 E4B (Google Workshop Vision + 128K)', min_ram_mb: 10200, disk_mb: 9600, languages: '140+ High-Accuracy + Photos', speed_cpu: 'Best on >=10GB VRAM / 16GB+ RAM', supports_vision: true, compatibility: 'HEAVY_FOR_CPU' },
  { id: 'gemma4:26b', name: 'Gemma 4 26B MoE (Google Fast Workstation, 4B Active)', min_ram_mb: 19000, disk_mb: 18000, languages: '140+ MoE Workstation + 256K ctx', speed_cpu: '26B Quality at ~4B Speed', supports_vision: true, compatibility: 'HEAVY_FOR_CPU' },
  { id: 'gemma4:31b', name: 'Gemma 4 31B Dense (Google Studio Frontier)', min_ram_mb: 22000, disk_mb: 20000, languages: '140+ Frontier Dense + 256K ctx', speed_cpu: 'Requires >=20GB VRAM / 32GB+ RAM', supports_vision: true, compatibility: 'HEAVY_FOR_CPU' },
];

export const FALLBACK_LANGUAGES = [
  { locale: 'cs-CZ', phrase_count: 651 },
  { locale: 'de-DE', phrase_count: 651 },
  { locale: 'en-GB', phrase_count: 651 },
  { locale: 'fr-FR', phrase_count: 651 },
  { locale: 'it-IT', phrase_count: 651 },
  { locale: 'es-ES', phrase_count: 651 },
  { locale: 'zh-CN', phrase_count: 651 },
];

export const AUDIT_FALLBACK_LOCALES = [
  'cs-CZ', 'en-GB', 'de-DE', 'da-DK', 'el-GR', 'es-ES', 'fr-FR',
  'hr-HR', 'hu-HU', 'it-IT', 'ja-JP', 'ko-KR', 'nl-NL', 'pl-PL',
  'pt-PT', 'ru-RU', 'sv-SE', 'zh-CN', 'zh-TW',
];

export function buildEffectiveModelCatalog(aiStatus) {
  const catalogMap = new Map();

  // 1. Preload all standard fallback models
  FALLBACK_MODEL_CATALOG.forEach((m) => {
    catalogMap.set(m.id, { ...m, is_installed: false, is_recommended: false });
  });

  // 2. Overlay backend hardware telemetry catalog
  if (aiStatus?.hardware?.model_catalog && Array.isArray(aiStatus.hardware.model_catalog)) {
    aiStatus.hardware.model_catalog.forEach((m) => {
      const existing = catalogMap.get(m.id) || {};
      catalogMap.set(m.id, { ...existing, ...m });
    });
  }

  // 3. Overlay any locally installed models detected in local llama.cpp runtime
  const installed = aiStatus?.runtime?.models || [];
  installed.forEach((ins) => {
    const insId = typeof ins === 'string' ? ins : ins?.name || '';
    if (!insId) return;
    if (catalogMap.has(insId)) {
      catalogMap.get(insId).is_installed = true;
    } else {
      catalogMap.set(insId, {
        id: insId,
        name: `Custom Local: ${insId}`,
        min_ram_mb: 2048,
        disk_mb: 0,
        languages: 'Local Custom Model',
        speed_cpu: 'Custom',
        compatibility: 'COMPATIBLE',
        is_installed: true,
        is_recommended: false,
      });
    }
  });

  // Mark recommended model if matching backend recommendation
  const recId = aiStatus?.hardware?.recommended_model || 'gemma3:4b';
  if (catalogMap.has(recId)) {
    catalogMap.get(recId).is_recommended = true;
  }

  return Array.from(catalogMap.values());
}
