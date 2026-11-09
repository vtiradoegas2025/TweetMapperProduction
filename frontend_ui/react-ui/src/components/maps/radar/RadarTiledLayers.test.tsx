import { act,render,waitFor } from '@testing-library/react';
import L from 'leaflet';
import { RadarLayers } from './RadarLayers';
import { UseRadarLoop } from './useRadarLoop';

let mockMap:L.Map;
jest.mock('react-leaflet',()=>({useMap:()=>mockMap}));
jest.mock('../../../services/api',()=>({api:{defaults:{baseURL:'/gateway/api'}}}));
let container:HTMLDivElement,scenario=0;
let imageSetter:jest.SpyInstance;
const originalFetch=global.fetch;
let fetcher:jest.Mock;
let heldVelocity:HTMLImageElement[]=[];
let holdVelocity=false;
let heldReflectivity:HTMLImageElement[]=[];
let holdReflectivity15=false;
function state():UseRadarLoop {
  const descriptor={version:'test-tiles-v1',scheme:'leaflet-mercator',tile_size:512,min_zoom:0,
    bounds:[[34,-96],[43,-85]],prepare_url_template:`/api/radar/scenario${scenario}/display/loop/{frame}/{field}`,
    url_template:`/api/radar/scenario${scenario}/tile/loop/{frame}/{field}/{z}/{x}/{y}.png`,weak_echo_filter:{supported:true,options:[10,15,20]}};
  return {loop:{loop_id:'tile-loop',display_tiles:descriptor,bounds:descriptor.bounds,render_px:8192,frames:Array.from({length:72},()=>({}))},
    visible:true,frameIndex:0,displayedFrameIndex:0,field:'reflectivity',compare:false,compareField:'velocity',compareSplit:50,opacity:.8,
    reflectivityFloor:15,setReflectivityDisplay:jest.fn(),frameUrl:jest.fn(),setBuffering:jest.fn(),setFrameError:jest.fn(),setDisplayedFrameIndex:jest.fn(),setCompare:jest.fn(),showProduct:jest.fn(),
  } as unknown as UseRadarLoop;
}
beforeEach(()=>{
  scenario+=1;heldVelocity=[];holdVelocity=false;heldReflectivity=[];holdReflectivity15=false;
  container=document.createElement('div');document.body.appendChild(container);
  Object.defineProperties(container,{clientWidth:{value:800},clientHeight:{value:600}});
  container.getBoundingClientRect=()=>({left:0,top:0,width:800,height:600,right:800,bottom:600,x:0,y:0,toJSON:()=>({})});
  mockMap=L.map(container,{zoomAnimation:false}).setView([38.7,-90.6],8);
  fetcher=jest.fn().mockImplementation(()=>Promise.resolve({status:200,headers:{get:()=>null},json:async()=>({
    success:true,status:'ready',...state().loop!.display_tiles,max_native_zoom:10,source_width:6940,source_height:8192,source_sha256:'recorded-test-source',
  })}));global.fetch=fetcher as any;
  const setter=Object.getOwnPropertyDescriptor(HTMLImageElement.prototype,'src')!.set!;
  imageSetter=jest.spyOn(HTMLImageElement.prototype,'src','set').mockImplementation(function(this:HTMLImageElement,url:string){
    setter.call(this,url);
    if(url.includes('/tile/')){
      if(holdVelocity&&url.includes('/velocity/'))heldVelocity.push(this);
      else if(holdReflectivity15&&url.includes('min_dbz=15'))heldReflectivity.push(this);
      else Promise.resolve().then(()=>this.dispatchEvent(new Event('load')));
    }
  });
});
afterEach(()=>{mockMap.remove();container.remove();imageSetter.mockRestore();global.fetch=originalFetch;});
function tiles(){return Array.from(container.querySelectorAll<HTMLImageElement>('img.leaflet-tile'));}

test('a72-frame8Kloop decodes only viewport tiles and never requests a full source PNG',async()=>{
  const radar=state();render(<RadarLayers radar={radar} />);
  await waitFor(()=>expect(radar.setDisplayedFrameIndex).toHaveBeenLastCalledWith(0));
  expect(tiles().length).toBeGreaterThan(0);expect(tiles().length).toBeLessThan(30);
  expect(tiles().every(tile=>tile.src.includes('/gateway/api/radar/'))).toBe(true);
  expect(radar.frameUrl).not.toHaveBeenCalled();
});

test('leaving comparison removes velocity immediately and stale pending tiles cannot bring it back',async()=>{
  const radar=state();const view=render(<RadarLayers radar={radar} />);
  await waitFor(()=>expect(radar.setDisplayedFrameIndex).toHaveBeenLastCalledWith(0));
  holdVelocity=true;view.rerender(<RadarLayers radar={{...radar,compare:true}} />);
  await waitFor(()=>expect(heldVelocity.length).toBeGreaterThan(0));
  view.rerender(<RadarLayers radar={{...radar,compare:false}} />);
  await act(async()=>{heldVelocity.forEach(image=>image.dispatchEvent(new Event('load')));});
  expect(tiles().some(tile=>tile.src.includes('/velocity/'))).toBe(false);
  expect(radar.setFrameError).not.toHaveBeenCalledWith(expect.stringMatching(/could not|cancelled/));
});

test('opacity and comparison-split changes reuse prepared tiles without new image loads',async()=>{
  const radar={...state(),compare:true};const view=render(<RadarLayers radar={radar} />);
  await waitFor(()=>expect(radar.setDisplayedFrameIndex).toHaveBeenLastCalledWith(0));
  const calls=fetcher.mock.calls.length,images=tiles();
  view.rerender(<RadarLayers radar={{...radar,opacity:.4,compareSplit:66}} />);
  expect(fetcher).toHaveBeenCalledTimes(calls);
  expect(tiles()).toEqual(images);
});

test('changing the reflectivity cutoff reuses preparation and the unaffected comparison layer',async()=>{
  const radar={...state(),compare:true};const view=render(<RadarLayers radar={radar} />);
  await waitFor(()=>expect(radar.setReflectivityDisplay).toHaveBeenLastCalledWith(expect.objectContaining({floor:15,supported:true})));
  const velocity=tiles().filter(tile=>tile.src.includes('/velocity/'));
  expect(tiles().filter(tile=>tile.src.includes('/reflectivity/')).every(tile=>tile.src.includes('min_dbz=15'))).toBe(true);
  const preparations=fetcher.mock.calls.length;
  view.rerender(<RadarLayers radar={{...radar,reflectivityFloor:20}} />);
  await waitFor(()=>expect(radar.setReflectivityDisplay).toHaveBeenLastCalledWith(expect.objectContaining({floor:20,supported:true})));
  expect(tiles().filter(tile=>tile.src.includes('/reflectivity/')).every(tile=>tile.src.includes('min_dbz=20'))).toBe(true);
  tiles().filter(tile=>tile.src.includes('/velocity/')).forEach((tile,index)=>expect(tile).toBe(velocity[index]));
  expect(fetcher).toHaveBeenCalledTimes(preparations);
  expect(fetcher.mock.calls.every(([url])=>!url.includes('min_dbz'))).toBe(true);
  expect(radar.frameUrl).not.toHaveBeenCalled();
});

test('the right reflectivity side filters independently and Off restores raw URLs',async()=>{
  const radar={...state(),field:'velocity' as const,compare:true,compareField:'reflectivity' as const};const view=render(<RadarLayers radar={radar} />);
  await waitFor(()=>expect(radar.setReflectivityDisplay).toHaveBeenLastCalledWith(expect.objectContaining({floor:15})));
  const velocity=tiles().filter(tile=>tile.src.includes('/velocity/'));
  view.rerender(<RadarLayers radar={{...radar,reflectivityFloor:0}} />);
  await waitFor(()=>expect(radar.setReflectivityDisplay).toHaveBeenLastCalledWith(expect.objectContaining({floor:0,supported:true})));
  expect(tiles().every(tile=>!tile.src.includes('min_dbz'))).toBe(true);
  tiles().filter(tile=>tile.src.includes('/velocity/')).forEach((tile,index)=>expect(tile).toBe(velocity[index]));
});

test('unsupported prepared palettes remain raw and report unsupported rather than claiming a filter',async()=>{
  fetcher.mockImplementation(()=>Promise.resolve({status:200,headers:{get:()=>null},json:async()=>({success:true,status:'ready',...state().loop!.display_tiles,max_native_zoom:10,source_width:6940,source_height:8192,weak_echo_filter:{supported:false,options:[10,15,20],unsupported_reason:'Unknown saved color scale.'}})}));
  const radar=state();render(<RadarLayers radar={radar} />);
  await waitFor(()=>expect(radar.setReflectivityDisplay).toHaveBeenLastCalledWith(expect.objectContaining({floor:0,supported:false,unsupported_reason:'Unknown saved color scale.'})));
  expect(tiles().every(tile=>!tile.src.includes('min_dbz'))).toBe(true);
});

test('a late older cutoff cannot replace the newest filtered display',async()=>{
  holdReflectivity15=true;const radar=state();const view=render(<RadarLayers radar={radar} />);
  await waitFor(()=>expect(heldReflectivity.length).toBeGreaterThan(0));
  view.rerender(<RadarLayers radar={{...radar,reflectivityFloor:20}} />);
  await waitFor(()=>expect(radar.setReflectivityDisplay).toHaveBeenLastCalledWith(expect.objectContaining({floor:20})));
  await act(async()=>{heldReflectivity.forEach(image=>image.dispatchEvent(new Event('load')));});
  expect(tiles().some(tile=>tile.src.includes('min_dbz=15'))).toBe(false);
  expect(radar.setReflectivityDisplay).toHaveBeenLastCalledWith(expect.objectContaining({floor:20}));
});
