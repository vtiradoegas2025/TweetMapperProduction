import { act, render, renderHook, screen, waitFor } from '@testing-library/react';
import { jobsAPI, radarAPI } from '../../../services/api';
import { useRadarLoop } from './useRadarLoop';

jest.mock('../../../services/api', () => ({ radarAPI: { get: jest.fn(), sites: jest.fn(), listLoops: jest.fn(), render: jest.fn() }, jobsAPI: { getStatus: jest.fn() } }));
function Harness() {
  const radar = useRadarLoop('draft-project');
  return <><span>{radar.loop?.loop_id}</span><span>{radar.loops.length} saved loops</span><p>{radar.error}</p></>;
}
test('frozen loops remain readable when live site discovery rejects a draft domain', async () => {
  localStorage.clear();
  (radarAPI.get as jest.Mock).mockResolvedValue({ data: { success: true, loop: { loop_id: 'frozen-loop', frames: [] } } });
  (radarAPI.listLoops as jest.Mock).mockResolvedValue({ data: { success: true, loops: [{ loop_id: 'frozen-loop' }] } });
  (radarAPI.sites as jest.Mock).mockRejectedValue({ response: { status: 400, data: { error: 'Execute a domain before querying radar sites.' } } });
  render(<Harness />);
  await screen.findByText('frozen-loop');
  expect(screen.getByText('1 saved loops')).toBeInTheDocument();
  expect(screen.getByText('Execute a domain before querying radar sites.')).toBeInTheDocument();
});

test('saved loops open immediately while external archive availability is still pending',async()=>{
  localStorage.clear();jest.clearAllMocks();
  (radarAPI.get as jest.Mock).mockResolvedValue({data:{success:true,loop:{loop_id:'saved-now',frames:[]}}});
  (radarAPI.listLoops as jest.Mock).mockResolvedValue({data:{success:true,loops:[]}});
  (radarAPI.sites as jest.Mock).mockReturnValue(new Promise(()=>{}));
  const hook=renderHook(()=>useRadarLoop('offline-saved'));
  await waitFor(()=>expect(hook.result.current.loop?.loop_id).toBe('saved-now'));
  expect(hook.result.current.loading).toBe(false);
  expect(hook.result.current.sitesLoading).toBe(true);
  expect(radarAPI.render).not.toHaveBeenCalled();hook.unmount();
});

const eventWindow = { start:'2025-03-15T02:00:00Z', end:'2025-03-15T03:15:00Z' };
const domainBounds = [-93.56,31.14,-86.84,41.5];
const savedLoop = (id: string, site: string, bbox = domainBounds): any => ({loop_id:id,site,bbox,window:eventWindow,frames:[],fields:['reflectivity']});
async function stationHook(history: any[], getSaved: (id: string) => any) {
  localStorage.clear(); jest.clearAllMocks();
  (radarAPI.get as jest.Mock).mockImplementation((_project, id) => id ? getSaved(id) : Promise.resolve({data:{success:true,loop:savedLoop('initial','KLSX')}}));
  (radarAPI.sites as jest.Mock).mockResolvedValue({data:{success:true,candidates:[],default_site:'KLSX',window:eventWindow}});
  (radarAPI.listLoops as jest.Mock).mockResolvedValue({data:{success:true,loops:history}});
  const hook=renderHook(() => useRadarLoop('station-choice',eventWindow));
  await waitFor(() => expect(hook.result.current.loop?.loop_id).toBe('initial'));
  return hook;
}

test('station selection opens saved evidence only for its current window and geographic extent', async () => {
  const full=savedLoop('full','KPAH');
  const cropped=savedLoop('cropped','KPAH',[-91,38,-90,39]);
  const hook=await stationHook([full,cropped], id=>Promise.resolve({data:{success:true,loop:id==='full'?full:cropped}}));
  let opened=false;
  await act(async () => { opened=await hook.result.current.selectSite('KPAH',domainBounds); });
  expect(opened).toBe(true);
  expect(hook.result.current.loop?.loop_id).toBe('full');
});

test('a station without saved evidence leaves the displayed source intact for an explicit render', async () => {
  const hook=await stationHook([],()=>{throw Error('Unexpected read');});
  let opened=true;
  await act(async () => { opened=await hook.result.current.selectSite('KPAH',domainBounds); });
  expect(opened).toBe(false);
  expect(hook.result.current.loop?.site).toBe('KLSX');
  expect(hook.result.current.loading).toBe(false);
});

test('a later station choice wins over an older delayed saved-loop response', async () => {
  let finishFirst: (value: any) => void = () => {};
  const pending=new Promise(resolve=>{finishFirst=resolve;});
  const first=savedLoop('first','KPAH'),second=savedLoop('second','KILX');
  const hook=await stationHook([first,second],id=>id==='first'?pending:Promise.resolve({data:{success:true,loop:second}}));
  let older=Promise.resolve(false);
  await act(async () => { older=hook.result.current.selectSite('KPAH',domainBounds); });
  await act(async () => { await hook.result.current.selectSite('KILX',domainBounds); });
  await act(async () => { finishFirst({data:{success:true,loop:first}}); await older; });
  expect(hook.result.current.loop?.loop_id).toBe('second');
});

test.each([undefined, { current: 0, total: 0 }])('render polling preserves queued status without completed work (%j)', async (progress) => {
  jest.useFakeTimers('legacy');
  const hook = await stationHook([], () => Promise.resolve({ data: { success: true, loop: null } }));
  (radarAPI.render as jest.Mock).mockResolvedValue({ data: { success: true, job_id: 'queued-radar' } });
  (jobsAPI.getStatus as jest.Mock).mockResolvedValueOnce({ data: { job: { status: 'pending', progress } } }).mockResolvedValueOnce({ data: { job: { status: 'cancelled' } } });
  try {
    let work!: Promise<void>;
    await act(async () => { work = hook.result.current.render({ site: 'KNQA' }); });
    await act(async () => { jest.advanceTimersByTime(2000); });
    expect(hook.result.current.progress).toEqual({ status: 'pending', current: 0, total: 0 });
    expect(hook.result.current.rendering).toBe(true);
    await act(async () => { jest.advanceTimersByTime(2000); await work; });
  } finally { hook.unmount(); jest.useRealTimers(); }
});

test('playback waits for a large requested frame to be displayed before advancing again', async () => {
  jest.useFakeTimers('legacy');
  const hook=await stationHook([],()=>Promise.resolve({data:{success:true,loop:null}}));
  const large={...savedLoop('initial','KLSX'),quality:'maximum',render_px:8192,frames:[{},{},{}]};
  (radarAPI.get as jest.Mock).mockResolvedValue({data:{success:true,loop:large}});
  await act(async()=>{await hook.result.current.reload();});
  try{
    act(()=>{hook.result.current.togglePlay();});
    act(()=>{jest.advanceTimersByTime(1000);});
    expect(hook.result.current.frameIndex).toBe(1);
    act(()=>{hook.result.current.setBuffering(true);});
    act(()=>{jest.advanceTimersByTime(5000);});
    expect(hook.result.current.frameIndex).toBe(1);
    act(()=>{hook.result.current.setBuffering(false);});
    act(()=>{jest.advanceTimersByTime(5000);});
    expect(hook.result.current.frameIndex).toBe(1);
    act(()=>{hook.result.current.setDisplayedFrameIndex(1);});
    act(()=>{jest.advanceTimersByTime(1000);});
    expect(hook.result.current.frameIndex).toBe(2);
  }finally{hook.unmount();jest.useRealTimers();}
});

test('a completed cache response opens its immutable loop without polling or creating another job',async()=>{
  const complete=savedLoop('cached-loop','KLSX');
  const hook=await stationHook([],()=>Promise.resolve({data:{success:true,loop:complete}}));
  (radarAPI.render as jest.Mock).mockResolvedValue({data:{success:true,cache_hit:true,loop_id:'cached-loop'}});
  await act(async()=>{await hook.result.current.render({site:'KLSX',quality:'maximum'});});
  expect(hook.result.current.loop?.loop_id).toBe('cached-loop');
  expect(hook.result.current.rendering).toBe(false);
  expect(jobsAPI.getStatus).not.toHaveBeenCalled();
});

test('reopening a map resumes the existing render and preserves its selected field without a new POST or lease',async()=>{
  jest.useFakeTimers('legacy');localStorage.clear();jest.clearAllMocks();
  const initial={...savedLoop('initial','KLSX'),fields:['reflectivity','velocity','cc','zdr']};
  const complete={...initial,loop_id:'finished-loop'};
  (radarAPI.get as jest.Mock).mockImplementation((_key,id)=>Promise.resolve({data:{success:true,loop:id==='finished-loop'?complete:initial}}));
  (radarAPI.sites as jest.Mock).mockResolvedValue({data:{success:true,candidates:[],default_site:'KLSX',window:eventWindow}});
  (radarAPI.listLoops as jest.Mock).mockResolvedValue({data:{success:true,loops:[]}});
  (radarAPI.render as jest.Mock).mockResolvedValue({data:{success:true,job_id:'job_20261110_090000_aabbccdd'}});
  (jobsAPI.getStatus as jest.Mock).mockResolvedValueOnce({data:{job:{status:'pending'}}}).mockResolvedValue({data:{job:{status:'completed',result:{loop_id:'finished-loop'}}}});
  const first=renderHook(()=>useRadarLoop('resume-project',eventWindow,{viewRestored:true,canRender:true}));
  let reopened:typeof first|null=null;
  try{
    await waitFor(()=>expect(first.result.current.loop?.loop_id).toBe('initial'));
    act(()=>first.result.current.setField('velocity'));
    let work:Promise<void>=Promise.resolve();
    await act(async()=>{work=first.result.current.render({site:'KLSX',quality:'maximum'});});
    first.unmount();
    reopened=renderHook(()=>useRadarLoop('resume-project',eventWindow,{viewRestored:true,canRender:false}));
    await act(async()=>{await Promise.resolve();jest.advanceTimersByTime(2000);await work;});
    await act(async()=>{jest.advanceTimersByTime(2000);await Promise.resolve();});
    await waitFor(()=>expect(reopened!.result.current.loop?.loop_id).toBe('finished-loop'));
    expect(reopened.result.current.field).toBe('velocity');
    expect(radarAPI.render).toHaveBeenCalledTimes(1);
  }finally{first.unmount();reopened?.unmount();jest.clearAllTimers();jest.useRealTimers();}
});
