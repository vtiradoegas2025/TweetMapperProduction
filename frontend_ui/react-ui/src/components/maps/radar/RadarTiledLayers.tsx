import { useCallback, useEffect, useLayoutEffect, useRef } from 'react';
import { useMap } from 'react-leaflet';
import L from 'leaflet';
import { RadarDisplayTiles, RadarFieldKey, RadarReflectivityDisplay } from '../../../types';
import { UseRadarLoop } from './useRadarLoop';
import { aborted, displayTemplate, forgetPreparedRadarTiles, prepareRadarTiles } from './radarTileClient';
import { normalizeReflectivityFloor, reflectivityTileUrl, supportedReflectivityFloor } from './radarReflectivity';
import './radarTiles.css';

const LEFT='radarTilesLeft',RIGHT='radarTilesRight';
const names:Record<RadarFieldKey,string>={reflectivity:'Reflectivity',velocity:'Velocity',cc:'CC',zdr:'ZDR'};
interface Side { key:string; layer:L.TileLayer; reflectivity:RadarReflectivityDisplay|null }
interface Pair { key:string; frame:number; left:L.TileLayer; right:L.TileLayer|null; leftSide:Side; rightSide:Side|null }

/** Viewport-sized, persistent display tiles. Original 8K PNGs are never decoded. */
export function RadarTiledLayers({radar,display}:{radar:UseRadarLoop;display:RadarDisplayTiles}) {
  const map=useMap();
  const latest=useRef(radar);latest.current=radar;
  const shown=useRef<Pair|null>(null);
  const pending=useRef(new Set<L.TileLayer>());
  const generation=useRef(0),zooming=useRef(false);
  const mounted=useRef(false);
  const refreshClips=useRef<()=>void>(()=>{});
  const {loop,frameIndex,field,compare,compareField,visible,opacity,compareSplit}=radar;
  const requestedFloor=normalizeReflectivityFloor(radar.reflectivityFloor);
  const filterIntent=field==='reflectivity'||(compare&&compareField==='reflectivity')?requestedFloor:0;
  const publishReflectivity=useCallback(()=>{
    latest.current.setReflectivityDisplay?.(shown.current?.leftSide.reflectivity||shown.current?.rightSide?.reflectivity||null);
  },[]);
  const comparisonBadge=useCallback((element:HTMLDivElement|null)=>{
    if(element){L.DomEvent.disableClickPropagation(element);L.DomEvent.disableScrollPropagation(element);}
  },[]);

  useLayoutEffect(()=>{
    mounted.current=true;
    const pendingLayers=pending.current;
    const parent=map.getPane('mapPane')!;
    const owned=[LEFT,RIGHT].map((name,index)=>{
      const wrapper=document.createElement('div');wrapper.className='radar-tile-viewport';
      Object.assign(wrapper.style,{position:'absolute',pointerEvents:'none',zIndex:String(250+index),overflow:'hidden'});
      parent.appendChild(wrapper);
      const pane=map.getPane(name)||map.createPane(name,wrapper);wrapper.appendChild(pane);
      pane.style.pointerEvents='none';return {wrapper,pane};
    });
    const update=()=>{
      const viewport=map.getContainer().getBoundingClientRect(),origin=parent.getBoundingClientRect();
      const x=viewport.left-origin.left,y=viewport.top-origin.top;
      const split=Math.max(0,Math.min(100,latest.current.compareSplit??50));
      owned.forEach(({wrapper,pane},index)=>{
        wrapper.style.left=`${x}px`;wrapper.style.top=`${y}px`;wrapper.style.width=`${viewport.width}px`;wrapper.style.height=`${viewport.height}px`;
        pane.style.left=`${-x}px`;pane.style.top=`${-y}px`;
        wrapper.style.clipPath=latest.current.compare&&shown.current?.right ? index===0?`inset(0 ${100-split}% 0 0)`:`inset(0 0 0 ${split}%)`:'';
      });
    };
    refreshClips.current=update;update();
    const start=()=>{zooming.current=true;};
    const finish=()=>{zooming.current=false;update();};
    map.on('move zoom resize',update);map.on('zoomstart',start);map.on('zoomend',finish);
    return()=>{
      mounted.current=false;generation.current+=1;
      map.off('move zoom resize',update);map.off('zoomstart',start);map.off('zoomend',finish);
      refreshClips.current=()=>{};
      shown.current?.left.remove();shown.current?.right?.remove();shown.current=null;
      pendingLayers.forEach(layer=>layer.remove());pendingLayers.clear();
      owned.forEach(({wrapper})=>wrapper.remove());
    };
  },[map]);

  useLayoutEffect(()=>{
    const leftKey=`${loop?.loop_id}:${field}`;
    if(shown.current&&!shown.current.key.startsWith(leftKey+':')){
      shown.current.left.remove();shown.current.right?.remove();shown.current=null;
    }
    const expected=`${leftKey}:${compare?compareField:'single'}`;
    if(shown.current&&shown.current.key!==expected){shown.current.right?.remove();shown.current.right=null;shown.current.rightSide=null;}
    if(!compare){shown.current?.right?.remove();if(shown.current){shown.current.right=null;shown.current.rightSide=null;}}
    shown.current?.left.setOpacity(opacity);shown.current?.right?.setOpacity(opacity);refreshClips.current();
    publishReflectivity();
  },[loop?.loop_id,field,compare,compareField,opacity,compareSplit,publishReflectivity]);

  useEffect(()=>{
    const pendingLayers=pending.current;
    const version=++generation.current,controller=new AbortController(),signal=controller.signal;
    const state=latest.current;
    const key=`${loop?.loop_id}:${field}:${compare?compareField:'single'}`;
    if(!loop||!visible){shown.current?.left.remove();shown.current?.right?.remove();shown.current=null;publishReflectivity();state.setBuffering(false);state.setFrameError(null);state.setDisplayedFrameIndex(frameIndex);return;}
    const previous=shown.current;
    // A changed product cannot retain an older product under its new label.
    const sameLeft=previous?.key.split(':').slice(0,2).join(':')===`${loop.loop_id}:${field}`;
    if(previous&&!sameLeft){previous.left.remove();previous.right?.remove();shown.current=null;publishReflectivity();refreshClips.current();}
    state.setBuffering(true);
    const stable=()=>new Promise<void>((resolve,reject)=>{
      if(signal.aborted){reject(aborted());return;}
      if(!zooming.current){resolve();return;}
      const finish=()=>{map.off('zoomend',finish);signal.removeEventListener('abort',stop);resolve();};
      const stop=()=>{map.off('zoomend',finish);signal.removeEventListener('abort',stop);reject(aborted());};
      map.on('zoomend',finish);signal.addEventListener('abort',stop,{once:true});
    });
    const loadLayer=async(product:RadarFieldKey,pane:string,existing:Side|null):Promise<Side>=>{
      const sideKey=`${display.version}:${display.prepare_url_template}:${loop.loop_id}:${frameIndex}:${product}:${product==='reflectivity'?filterIntent:0}`;
      if(existing?.key===sideKey)return existing;
      const meta=await prepareRadarTiles(display,frameIndex,product,signal);
      await stable();if(signal.aborted)throw aborted();
      const floor=supportedReflectivityFloor(product,filterIntent,meta.weak_echo_filter);
      const sourceCapability=meta.weak_echo_filter||{supported:false,options:[],unsupported_reason:'This saved palette does not support display filtering.'};
      const unsupportedCutoff=filterIntent!==0&&product==='reflectivity'&&!sourceCapability.options?.includes(filterIntent);
      const capability=unsupportedCutoff?{...sourceCapability,supported:false,unsupported_reason:sourceCapability.unsupported_reason||'This saved palette does not support the requested cutoff.'}:sourceCapability;
      const reflectivity:RadarReflectivityDisplay|null=product==='reflectivity'?{...capability,loopId:loop.loop_id,frameIndex,floor}:null;
      return new Promise((resolve,reject)=>{
        const offset=(window.devicePixelRatio||1)>=1.5&&meta.max_native_zoom>0?1:0,ratio=offset?2:1;
        const layer=L.tileLayer(reflectivityTileUrl(displayTemplate(meta.url_template,frameIndex,product),product,floor),{
          tileSize:meta.tile_size/ratio,zoomOffset:offset,minNativeZoom:Math.max(0,meta.min_zoom-offset),
          maxNativeZoom:Math.max(0,meta.max_native_zoom-offset),minZoom:0,maxZoom:24,
          bounds:L.latLngBounds(meta.bounds),pane,opacity:0,noWrap:true,keepBuffer:0,
          updateWhenIdle:true,updateWhenZooming:false,
        });
        pending.current.add(layer);let error=false,done=false;
        const timeout=window.setTimeout(()=>finish(new Error('Saved radar tiles took too long to load.')),30000);
        const cleanup=()=>{clearTimeout(timeout);layer.off('load',loaded);layer.off('tileerror',failed);signal.removeEventListener('abort',stop);};
        const finish=(failure?:Error)=>{if(done)return;done=true;cleanup();if(failure){pending.current.delete(layer);layer.remove();reject(failure);}else resolve({key:sideKey,layer,reflectivity});};
        const failed=()=>{error=true;forgetPreparedRadarTiles(display,frameIndex,product);};
        const loaded=()=>{if(!layer.isLoading())finish(error?new Error('A saved radar tile could not be loaded.'):undefined);};
        const stop=()=>finish(aborted());
        layer.on('load',loaded);layer.on('tileerror',failed);signal.addEventListener('abort',stop,{once:true});layer.addTo(map);
        requestAnimationFrame(()=>{if(!done&&!layer.isLoading())loaded();});
      });
    };
    const created:L.TileLayer[]=[];
    const track=(side:Side)=>{if(signal.aborted){if(pending.current.delete(side.layer))side.layer.remove();throw aborted();}if(pending.current.has(side.layer))created.push(side.layer);return side;};
    (async()=>{
      try{
        const leftPromise=loadLayer(field,LEFT,shown.current?.leftSide||null).then(track);
        const rightPromise=compare?loadLayer(compareField,RIGHT,shown.current?.rightSide||null).then(track):Promise.resolve(null);
        const [leftSide,rightSide]=await Promise.all([leftPromise,rightPromise]);await stable();
        if(signal.aborted||!mounted.current||version!==generation.current||latest.current.loop?.loop_id!==loop.loop_id||latest.current.frameIndex!==frameIndex||latest.current.field!==field||latest.current.compare!==compare||(compare&&latest.current.compareField!==compareField)||((field==='reflectivity'||(compare&&compareField==='reflectivity'))&&normalizeReflectivityFloor(latest.current.reflectivityFloor)!==filterIntent))throw aborted();
        const left=leftSide.layer,right=rightSide?.layer||null;
        const old=shown.current;left.setOpacity(latest.current.opacity);right?.setOpacity(latest.current.opacity);
        shown.current={key,frame:frameIndex,left,right,leftSide,rightSide};pending.current.delete(left);if(right)pending.current.delete(right);
        if(old?.left!==left)old?.left.remove();if(old?.right!==right)old?.right?.remove();refreshClips.current();publishReflectivity();
        latest.current.setDisplayedFrameIndex(frameIndex);latest.current.setBuffering(false);latest.current.setFrameError(null);
      }catch(error){
        const cancelled=signal.aborted||(error instanceof Error&&error.name==='AbortError');controller.abort();
        created.forEach(layer=>{pending.current.delete(layer);layer.remove();});
        if(!cancelled&&mounted.current&&version===generation.current){latest.current.setBuffering(false);latest.current.setFrameError(error instanceof Error?error.message:'Saved radar could not be displayed.');}
      }
    })();
    return()=>{
      generation.current+=1;controller.abort();
      created.forEach(layer=>{if(pendingLayers.delete(layer))layer.remove();});
    };
  },[map,loop,display,frameIndex,field,compare,compareField,visible,filterIntent,publishReflectivity]);

  if(!compare||!visible)return null;
  const single=()=>{const value=latest.current;if(value.showProduct)value.showProduct(value.field);else value.setCompare(false);};
  return <div ref={comparisonBadge} className="radar-comparison-labels"><span>Left: {names[field]}</span><button className="radar-comparison-exit" type="button" onClick={event=>{event.stopPropagation();single();}} onDoubleClick={event=>event.stopPropagation()}>Single product</button><span>Right: {names[compareField]}</span></div>;
}
