import { LayerSaveQueue } from './layerSaveQueue';
import { AnnotationLayer } from './workspace';
const fc = (id: string): GeoJSON.FeatureCollection => ({ type: 'FeatureCollection', features: [{ type: 'Feature', id, properties: { label: id }, geometry: { type: 'Point', coordinates: [-97, 35] } }] });
const layer = (id = 'mine:a'): AnnotationLayer => ({ id, owner_id: 'a', name: 'A', shared: false, revision: 1, features: fc('original') });
function deferred<T>() { let resolve!: (value: T) => void; let reject!: (error: any) => void; const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; }); return { promise, resolve, reject }; }

test('serializes autosaves and coalesces later edits using the returned revision', async () => {
  const first = deferred<AnnotationLayer>(), second = deferred<AnnotationLayer>();
  const save = jest.fn().mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
  const events: string[] = [];
  const queue = new LayerSaveQueue(layer(), save, (state) => events.push(state));
  queue.submit(fc('first')); const finished = queue.flush();
  queue.submit(fc('intermediate')); queue.submit(fc('newest'));
  expect(save).toHaveBeenCalledTimes(1);
  first.resolve({ ...layer(), revision: 2, features: fc('first') });
  await Promise.resolve(); await Promise.resolve();
  expect(save).toHaveBeenCalledTimes(2);
  expect(save.mock.calls[1][0].revision).toBe(2);
  expect(save.mock.calls[1][1]).toEqual(fc('newest'));
  second.resolve({ ...layer(), revision: 3, features: fc('newest') }); await finished;
  expect(queue.layer.revision).toBe(3); expect(queue.pending).toBeNull(); expect(events.at(-1)).toBe('saved');
});

test('a stale revision retains the newest draft and blocks unrequested overwrites', async () => {
  const save = jest.fn().mockRejectedValue({ response: { status: 412 } });
  const notify = jest.fn(); const queue = new LayerSaveQueue(layer(), save, notify);
  queue.submit(fc('retained')); await expect(queue.flush()).rejects.toEqual({ response: { status: 412 } });
  expect(queue.pending).toEqual(fc('retained')); expect(queue.blocked).toBe(true);
  queue.submit(fc('more-local-work')); await expect(queue.flush()).rejects.toThrow(/conflicts/);
  expect(save).toHaveBeenCalledTimes(1); expect(queue.pending).toEqual(fc('more-local-work'));
});

test('a transport failure retries the retained draft with the same safe base revision', async () => {
  const save = jest.fn().mockRejectedValueOnce(new Error('Offline')).mockImplementationOnce(async (base, features) => ({ ...base, revision: 2, features }));
  const queue = new LayerSaveQueue(layer(), save, () => {});
  queue.submit(fc('retained')); await expect(queue.flush()).rejects.toThrow('Offline');
  await queue.retry(); expect(save.mock.calls[1][0].revision).toBe(1); expect(queue.layer.features).toEqual(fc('retained'));
});

test('ten analyst queues remain isolated while saving the same project concurrently', async () => {
  const saved = new Map<string, string>();
  const queues = Array.from({ length: 10 }, (_, index) => {
    const own = { ...layer(`mine:${index}`), owner_id: `analyst:${index}` };
    return new LayerSaveQueue(own, async (base, features) => { saved.set(base.id, String(features.features[0].id)); return { ...base, revision: base.revision + 1, features }; }, () => {});
  });
  await Promise.all(queues.map((queue, index) => { queue.submit(fc(`draft-${index}`)); return queue.flush(); }));
  expect(saved.size).toBe(10); queues.forEach((queue, index) => expect(saved.get(queue.layer.id)).toBe(`draft-${index}`));
});
