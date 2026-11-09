import { normalizeEf } from './efScale';
import { DamageFilters, DamageSnapshot } from '../../../types';

export function passesDamageFilters(
  props: any,
  filters: DamageFilters,
  attachments: DamageSnapshot['attachments'],
): boolean {
  if (filters.wfo && String(props?.wfo || '').toUpperCase() !== filters.wfo.toUpperCase()) return false;
  if (filters.damageType) {
    const haystack = `${props?.damage_txt || ''} ${props?.dod_txt || ''} ${props?.event_id || ''}`.toLowerCase();
    if (!haystack.includes(filters.damageType.trim().toLowerCase())) return false;
  }
  if (filters.qcOnly) {
    const qc = String(props?.qc ?? '').trim().toLowerCase();
    if (!qc || ['0', 'false', 'no', 'n', 'null'].includes(qc)) return false;
  }
  if (filters.hasPhoto && props?.dat_layer === 'points') {
    const oid = props?.objectid != null ? String(props.objectid) : '';
    if (!oid || !(attachments?.[oid]?.length > 0)) return false;
  }
  return true;
}

export function filterDamageFeatures(
  features: GeoJSON.Feature[], efEnabled: Set<string>, timeMax: number | null,
  filters: DamageFilters, attachments: DamageSnapshot['attachments'],
): GeoJSON.Feature[] {
  return features.filter((feature) => {
    const props = feature.properties;
    if (!efEnabled.has(normalizeEf(props?.efscale))) return false;
    if (timeMax != null && typeof props?.stormdate === 'number' && props.stormdate > timeMax) return false;
    return passesDamageFilters(props, filters, attachments);
  });
}
