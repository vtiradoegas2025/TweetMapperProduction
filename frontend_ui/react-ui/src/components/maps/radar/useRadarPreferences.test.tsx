import { act, renderHook, waitFor } from '@testing-library/react';
import { radarAPI } from '../../../services/api';
import { useRadarLoop } from './useRadarLoop';
import { browserStorage } from '../../../utils/browserStorage';

jest.mock('../../../services/api',()=>({radarAPI:{get:jest.fn(),sites:jest.fn(),listLoops:jest.fn(),render:jest.fn()}}));
beforeEach(()=>{
  jest.useFakeTimers('legacy');localStorage.clear();jest.clearAllMocks();
  (radarAPI.get as jest.Mock).mockResolvedValue({data:{success:true,loop:null}});
  (radarAPI.sites as jest.Mock).mockResolvedValue({data:{success:true,candidates:[],default_site:null,window:{start:null,end:null}}});
  (radarAPI.listLoops as jest.Mock).mockResolvedValue({data:{success:true,loops:[]}});
});
afterEach(()=>{jest.clearAllTimers();jest.useRealTimers();});

async function preferenceHook(preferences:Record<string,any>,save:jest.Mock){
  const create=()=>renderHook(()=>useRadarLoop('preferences',undefined,{viewRestored:true,preferences,onViewChange:save}));
  let hook!:ReturnType<typeof create>;
  await act(async()=>{hook=create();await Promise.resolve();});
  return hook;
}

test('reflectivity floor defaults to15, preserves Off, and retains the newest unacknowledged choice across reload',async()=>{
  const first=await preferenceHook({radar_reflectivity_floor:0},jest.fn(()=>new Promise<boolean>(()=>{})));
  expect(first.result.current.reflectivityFloor).toBe(0);
  act(()=>first.result.current.setReflectivityFloor!(20));
  expect(JSON.parse(browserStorage.getItem('radar:view-intent:preferences')!).patch.radar_reflectivity_floor).toBe(20);
  first.unmount();
  const save=jest.fn().mockResolvedValue(true),reopened=await preferenceHook({radar_reflectivity_floor:0},save);
  expect(reopened.result.current.reflectivityFloor).toBe(20);
  expect(save).toHaveBeenCalledWith(expect.objectContaining({radar_reflectivity_floor:20}),{baseView:{radar_reflectivity_floor:0}});
  expect(radarAPI.render).not.toHaveBeenCalled();reopened.unmount();
  localStorage.clear();const fresh=await preferenceHook({},jest.fn());
  expect(fresh.result.current.reflectivityFloor).toBe(15);fresh.unmount();
});

test('a legacy unacknowledged comparison intent does not overwrite a newly known canonical Off floor',async()=>{
  browserStorage.setItem('radar:view-intent:preferences',JSON.stringify({id:'old-client',patch:{radar_compare:false},baseView:{radar_compare:true,radar_reflectivity_floor:0}}));
  const save=jest.fn().mockResolvedValue(true),hook=await preferenceHook({radar_compare:true,radar_reflectivity_floor:0},save);
  expect(hook.result.current.reflectivityFloor).toBe(0);
  expect(save).toHaveBeenCalledWith(expect.objectContaining({radar_compare:false,radar_reflectivity_floor:0}),{baseView:{radar_compare:true,radar_reflectivity_floor:0}});
  hook.unmount();
});

test('a rejected floor cannot return from its individual local cache after canonical reload',async()=>{
  const first=await preferenceHook({radar_reflectivity_floor:0},jest.fn().mockResolvedValue('conflict'));
  await act(async()=>{first.result.current.setReflectivityFloor!(20);});first.unmount();
  const save=jest.fn().mockResolvedValue(true),reopened=await preferenceHook({radar_reflectivity_floor:0},save);
  expect(reopened.result.current.reflectivityFloor).toBe(0);
  await act(async()=>{jest.advanceTimersByTime(1000);});
  expect(save.mock.calls.every(([patch])=>patch.radar_reflectivity_floor===0)).toBe(true);
  reopened.unmount();
});

test('a same-field product click exits comparison immediately and cancels an older debounced comparison save',async()=>{
  const save=jest.fn();
  const hook=await preferenceHook({radar_field:'reflectivity',radar_compare:true,radar_opacity:.35},save);
  await waitFor(()=>expect(hook.result.current.compare).toBe(true));
  await waitFor(()=>expect(hook.result.current.sitesLoading).toBe(false));
  act(()=>hook.result.current.setOpacity(.6));
  act(()=>hook.result.current.showProduct!('reflectivity'));
  expect(hook.result.current.compare).toBe(false);
  expect(save).toHaveBeenLastCalledWith(expect.objectContaining({radar_field:'reflectivity',radar_compare:false,radar_opacity:.6}));
  const count=save.mock.calls.length;
  act(()=>jest.advanceTimersByTime(1000));
  expect(save.mock.calls.slice(count).every(([patch])=>patch.radar_compare!==true)).toBe(true);
  expect(radarAPI.render).not.toHaveBeenCalled();
  hook.unmount();
});

test('comparison left selection preserves comparison while a normal product selection persists single mode across remount',async()=>{
  const save=jest.fn();
  const first=await preferenceHook({radar_compare:true},save);
  await waitFor(()=>expect(first.result.current.compare).toBe(true));
  await waitFor(()=>expect(first.result.current.sitesLoading).toBe(false));
  act(()=>first.result.current.setField('cc'));
  expect(first.result.current.compare).toBe(true);
  act(()=>first.result.current.showProduct!('velocity'));
  const saved=save.mock.calls.at(-1)![0];
  first.unmount();
  const reopened=await preferenceHook(saved,save);
  await waitFor(()=>expect(reopened.result.current.field).toBe('velocity'));
  await waitFor(()=>expect(reopened.result.current.sitesLoading).toBe(false));
  expect(reopened.result.current.compare).toBe(false);
  expect(radarAPI.render).not.toHaveBeenCalled();
  reopened.unmount();
});

test('an immediate app reload keeps single mode even before the server save acknowledges it',async()=>{
  const pendingSave=jest.fn(()=>new Promise<boolean>(()=>{}));
  const first=await preferenceHook({radar_field:'reflectivity',radar_compare:true},pendingSave);
  act(()=>first.result.current.showProduct!('reflectivity'));
  first.unmount();
  const retry=jest.fn().mockResolvedValue(true);
  const reopened=await preferenceHook({radar_field:'reflectivity',radar_compare:true},retry);
  expect(reopened.result.current.compare).toBe(false);
  expect(retry).toHaveBeenCalledWith(expect.objectContaining({radar_compare:false,radar_field:'reflectivity'}),
    {baseView:{radar_field:'reflectivity',radar_compare:true}});
  expect(radarAPI.render).not.toHaveBeenCalled();reopened.unmount();
});

test('a rejected conflicting choice is not replayed over the canonical view on another reload',async()=>{
  const first=await preferenceHook({radar_field:'reflectivity',radar_compare:true},jest.fn().mockResolvedValue('conflict'));
  await act(async()=>{first.result.current.showProduct!('reflectivity');});
  expect(first.result.current.compare).toBe(false);
  first.unmount();
  const save=jest.fn().mockResolvedValue(true);
  const reopened=await preferenceHook({radar_field:'velocity',radar_compare:true},save);
  expect(reopened.result.current.compare).toBe(true);
  expect(reopened.result.current.field).toBe('velocity');
  await act(async()=>{jest.advanceTimersByTime(1000);});
  expect(save.mock.calls.every(([patch])=>patch.radar_compare===true&&patch.radar_field==='velocity')).toBe(true);
  expect(save.mock.calls.every(([,replay])=>replay===undefined)).toBe(true);
  act(()=>reopened.result.current.showProduct!('cc'));
  expect(save).toHaveBeenLastCalledWith(expect.objectContaining({radar_field:'cc',radar_compare:false}));
  reopened.unmount();
});

test('a transport failure retains the original base view for a guarded retry after reopening',async()=>{
  const base={radar_field:'reflectivity',radar_compare:false,zoom:8};
  const first=await preferenceHook(base,jest.fn().mockResolvedValue(false));
  await act(async()=>{first.result.current.showProduct!('velocity');});
  first.unmount();
  const retry=jest.fn().mockResolvedValue(true);
  const reopened=await preferenceHook({...base,zoom:9},retry);
  expect(retry).toHaveBeenCalledWith(expect.objectContaining({radar_field:'velocity'}),{baseView:base});
  reopened.unmount();
});

test('a blocked saved-loop choice cannot restore a cached pin when the canonical pin is empty',async()=>{
  const baseline={loop_id:'canonical-default',frames:[],fields:['reflectivity']};
  const rejected={...baseline,loop_id:'rejected-loop'};
  (radarAPI.get as jest.Mock).mockImplementation((_key,id)=>Promise.resolve({data:{success:true,loop:id==='rejected-loop'?rejected:baseline}}));
  const first=renderHook(()=>useRadarLoop('blocked-loop',undefined,{viewRestored:true,initialLoopId:null,onViewChange:jest.fn().mockResolvedValue('conflict')}));
  await waitFor(()=>expect(first.result.current.loop?.loop_id).toBe('canonical-default'));
  await act(async()=>{await first.result.current.activateLoop('rejected-loop');});
  first.unmount();(radarAPI.get as jest.Mock).mockClear();
  (radarAPI.get as jest.Mock).mockImplementation((_key,id)=>Promise.resolve({data:{success:true,loop:id==='rejected-loop'?rejected:null}}));
  const save=jest.fn().mockResolvedValue(true);
  const reopened=renderHook(()=>useRadarLoop('blocked-loop',undefined,{viewRestored:true,initialLoopId:null,preferences:{},onViewChange:save}));
  await waitFor(()=>expect(reopened.result.current.loading).toBe(false));
  await waitFor(()=>expect(reopened.result.current.sitesLoading).toBe(false));
  expect(reopened.result.current.loop).toBeNull();
  await act(async()=>{jest.advanceTimersByTime(1000);});
  expect(radarAPI.get).not.toHaveBeenCalledWith('blocked-loop','rejected-loop');
  expect(save.mock.calls.every(([patch])=>patch.radar_loop_id!=='rejected-loop')).toBe(true);
  reopened.unmount();
  const again=renderHook(()=>useRadarLoop('blocked-loop',undefined,{viewRestored:true,initialLoopId:null,preferences:{},onViewChange:save}));
  await waitFor(()=>expect(again.result.current.loading).toBe(false));
  expect(radarAPI.get).not.toHaveBeenCalledWith('blocked-loop','rejected-loop');
  expect(again.result.current.loop).toBeNull();again.unmount();
});

test('an unacknowledged saved-loop choice survives a reload with an older server pin',async()=>{
  const old={loop_id:'old-loop',frames:[],fields:['reflectivity']},fresh={...old,loop_id:'new-loop'};
  (radarAPI.get as jest.Mock).mockImplementation((_key,id)=>Promise.resolve({data:{success:true,loop:id==='new-loop'?fresh:old}}));
  const pending=jest.fn(()=>new Promise<boolean>(()=>{}));
  const first=renderHook(()=>useRadarLoop('loop-preferences',undefined,{viewRestored:true,initialLoopId:'old-loop',onViewChange:pending}));
  await waitFor(()=>expect(first.result.current.loop?.loop_id).toBe('old-loop'));
  await act(async()=>{await first.result.current.activateLoop('new-loop');});first.unmount();
  const retry=jest.fn().mockResolvedValue(true);
  const reopened=renderHook(()=>useRadarLoop('loop-preferences',undefined,{viewRestored:true,initialLoopId:'old-loop',onViewChange:retry}));
  await waitFor(()=>expect(reopened.result.current.loop?.loop_id).toBe('new-loop'));
  expect(radarAPI.render).not.toHaveBeenCalled();reopened.unmount();
});
