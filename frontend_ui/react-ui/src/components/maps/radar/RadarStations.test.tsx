import { fireEvent, render, screen } from '@testing-library/react';
import { RadarStations } from './RadarStations';

const mockPanInside=jest.fn();
const mockFitBounds=jest.fn();
const mockMap={panInside:mockPanInside,fitBounds:mockFitBounds};
let mockMarkers:any[]=[];
jest.mock('react-leaflet',()=>{
  const React=require('react');
  return {
    useMap:()=>mockMap,
    Marker:React.forwardRef((props:any,ref:any)=>{
      const element=React.useRef(null),current=React.useRef(props);current.current=props;
      const layer=React.useRef(null);
      if(!layer.current)layer.current={getElement:()=>element.current,fire:(type:string)=>current.current.eventHandlers[type]?.({target:layer.current})};
      React.useImperativeHandle(ref,()=>layer.current,[]);
      mockMarkers.push(props);
      return <div><div ref={element} role="button" tabIndex={props.keyboard?0:undefined} className={props.icon.options.className}
        onClick={()=>props.eventHandlers.click({target:layer.current})}
        onKeyDown={(event)=>props.eventHandlers.keydown({originalEvent:event.nativeEvent,target:layer.current})}
        dangerouslySetInnerHTML={{__html:props.icon.options.html}} />{props.children}</div>;
    }),
    Popup:({children}:any)=><div>{children}</div>,
    Tooltip:()=>{throw Error('Station names must be the marker, not a separate tooltip');},
  };
});
const sites:any[]=[{icao:'KLSX',lat:38.7,lon:-90.7,has_data:true,available_volumes:11},{icao:'KPAH',lat:37.1,lon:-88.8,has_data:false}];
beforeEach(()=>{jest.clearAllMocks();mockMarkers=[];});

test('radar locations are hidden until enabled',()=>{
  render(<RadarStations sites={sites} visible={false} selectedSite="KLSX" onSelect={jest.fn()} />);
  expect(screen.queryByRole('button',{name:'KLSX'})).not.toBeInTheDocument();
  expect(mockFitBounds).not.toHaveBeenCalled();
});

test('ICAO text is the single map label and selects the same source as the station picker',()=>{
  const choose=jest.fn();
  const view=render(<RadarStations sites={sites} visible selectedSite="KLSX" displayedSite="KLSX" onSelect={choose} />);
  const label=screen.getByRole('button',{name:'KLSX'});
  expect(label.textContent).toBe('KLSX');
  expect(label.querySelector('svg')).toBeNull();
  expect(view.container.querySelector('.radar-station-symbol')).toBeNull();
  expect(label).toHaveAttribute('tabindex','0');
  expect(label).toHaveClass('selected','displayed');
  fireEvent.click(label);
  expect(choose).toHaveBeenCalledWith('KLSX');
  choose.mockClear();
  fireEvent.click(screen.getByRole('button',{name:'KPAH'}));
  expect(choose).not.toHaveBeenCalled();
  expect(screen.getByRole('button',{name:'KPAH'})).toHaveAttribute('aria-disabled','true');
  expect(screen.getByRole('button',{name:'Select KPAH'})).toBeDisabled();
});

test.each(['Enter',' '])('keyboard %p activates the label without scrolling and loading prevents duplicate selections',(key)=>{
  const choose=jest.fn();
  const view=render(<RadarStations sites={sites} visible selectedSite="KLSX" onSelect={choose} />);
  expect(fireEvent.keyDown(screen.getByRole('button',{name:'KLSX'}),{key})).toBe(false);
  expect(choose).toHaveBeenCalledTimes(1);
  expect(choose).toHaveBeenCalledWith('KLSX');
  view.rerender(<RadarStations sites={sites} visible selectedSite="KLSX" selecting onSelect={choose} />);
  fireEvent.click(screen.getByRole('button',{name:'KLSX'}));
  expect(choose).toHaveBeenCalledTimes(1);
});

test('state and metadata changes preserve the native marker icon, geographic tuple and centered anchor',()=>{
  const choose=jest.fn();
  const view=render(<RadarStations sites={sites} visible selectedSite="KLSX" displayedSite="KLSX" onSelect={choose} />);
  const first=mockMarkers.find(marker=>marker.title==='KLSX');
  expect(first.position).toEqual([38.7,-90.7]);
  expect(first.icon.options.iconAnchor).toEqual([24,12]);
  expect(first.icon.options.iconSize).toEqual([48,24]);
  view.rerender(<RadarStations sites={sites.map(site=>({...site}))} visible selectedSite="KPAH" displayedSite="KLSX" selecting onSelect={choose} />);
  const updated=mockMarkers.filter(marker=>marker.title==='KLSX').slice(-1)[0];
  expect(updated.position).toBe(first.position);
  expect(updated.icon).toBe(first.icon);
  expect(screen.getByRole('button',{name:'KLSX'})).not.toHaveClass('selected');
  expect(screen.getByRole('button',{name:'KLSX'})).toHaveClass('displayed');
  expect(mockFitBounds).toHaveBeenCalledTimes(1);
  expect(mockPanInside).toHaveBeenLastCalledWith([37.1,-88.8],expect.anything());
  const pans=mockPanInside.mock.calls.length;
  view.rerender(<RadarStations sites={sites.map(site=>({...site}))} visible selectedSite="KPAH" displayedSite="KLSX" onSelect={choose} />);
  expect(mockPanInside).toHaveBeenCalledTimes(pans);
});

test('turning station labels off removes them and a later enable fits the candidates once',()=>{
  const choose=jest.fn();
  const view=render(<RadarStations sites={sites} visible selectedSite="KLSX" onSelect={choose} />);
  expect(mockFitBounds).toHaveBeenCalledTimes(1);
  view.rerender(<RadarStations sites={sites} visible={false} selectedSite="KLSX" onSelect={choose} />);
  expect(screen.queryByRole('button',{name:'KLSX'})).not.toBeInTheDocument();
  view.rerender(<RadarStations sites={sites} visible selectedSite="KLSX" onSelect={choose} />);
  expect(mockFitBounds).toHaveBeenCalledTimes(2);
});
