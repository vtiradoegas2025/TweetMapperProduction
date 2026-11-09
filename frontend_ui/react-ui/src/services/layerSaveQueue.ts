import { AnnotationLayer } from './workspace';
export type LayerSaveStatus = 'saved' | 'unsaved' | 'saving' | 'failed' | 'conflict';
/** One in-flight write per layer. Later edits use the returned revision. */
export class LayerSaveQueue {
  layer: AnnotationLayer;
  pending: GeoJSON.FeatureCollection | null = null;
  blocked = false;
  private running: Promise<void> | null = null;
  constructor(layer: AnnotationLayer, private save: (layer: AnnotationLayer, features: GeoJSON.FeatureCollection) => Promise<AnnotationLayer>, private notify: (status: LayerSaveStatus, layer: AnnotationLayer, error?: any) => void) { this.layer = layer; }
  submit(features: GeoJSON.FeatureCollection) { this.pending = JSON.parse(JSON.stringify(features)); if (!this.running) this.notify(this.blocked ? 'conflict' : 'unsaved', this.layer); }
  reset(layer: AnnotationLayer) { if (this.running) throw new Error('Wait for the current save before loading another revision.'); this.layer = layer; this.pending = null; this.blocked = false; this.notify('saved', layer); }
  retry() { this.blocked = false; return this.flush(); }
  flush(): Promise<void> {
    if (this.running) return this.running;
    if (this.blocked) return Promise.reject(new Error('This draft conflicts with a newer saved version. Save it as a personal copy or load the latest version.'));
    this.running = (async () => {
      while (this.pending) {
        const next = this.pending; this.pending = null;
        this.notify('saving', this.layer);
        try { this.layer = await this.save(this.layer, next); }
        catch (error: any) {
          this.pending = this.pending || next;
          this.blocked = [409, 412, 423].includes(error?.response?.status);
          this.notify(this.blocked ? 'conflict' : 'failed', this.layer, error);
          throw error;
        }
        this.notify(this.pending ? 'unsaved' : 'saved', this.layer);
      }
    })().finally(() => { this.running = null; });
    return this.running;
  }
}
