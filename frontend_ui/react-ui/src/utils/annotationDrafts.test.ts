import { annotationDrafts, removeMatchingAnnotationDraft, storeAnnotationDraft } from './annotationDrafts';
const fc = (id: string): GeoJSON.FeatureCollection => ({ type: 'FeatureCollection', features: [{ type: 'Feature', id, properties: {}, geometry: { type: 'Point', coordinates: [0, 0] } }] });
beforeEach(() => localStorage.clear());
test('a delayed older cache write cannot replace the latest recoverable draft', async () => {
  const base = { key: 'a:p:layer:tab', actorId: 'a', projectKey: 'p', layerId: 'layer', tabId: 'tab', baseRevision: 1 };
  await storeAnnotationDraft({ ...base, updatedAt: 200, features: fc('newest') });
  await storeAnnotationDraft({ ...base, updatedAt: 100, features: fc('old') });
  expect((await annotationDrafts('a', 'p', 'layer'))[0].features).toEqual(fc('newest'));
  await removeMatchingAnnotationDraft(base.key, fc('old'));
  expect(await annotationDrafts('a', 'p', 'layer')).toHaveLength(1);
  await removeMatchingAnnotationDraft(base.key, fc('newest'));
  expect(await annotationDrafts('a', 'p', 'layer')).toEqual([]);
});
test('another analyst cannot receive a retained draft from the same browser storage', async () => {
  await storeAnnotationDraft({ key: 'a:p:l:t', actorId: 'a', projectKey: 'p', layerId: 'l', tabId: 't', baseRevision: 2, features: fc('private'), updatedAt: 1 });
  expect(await annotationDrafts('b', 'p', 'l')).toEqual([]);
});
