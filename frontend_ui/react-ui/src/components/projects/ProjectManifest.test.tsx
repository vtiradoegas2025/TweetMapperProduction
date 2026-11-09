import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { ProjectManifest } from './ProjectManifest';
import { useApp } from '../../context/AppContext';
import { domainsAPI, exportAPI, mapsAPI, projectsAPI } from '../../services/api';

jest.mock('../../context/AppContext', () => ({
  useApp: jest.fn(),
}));

jest.mock('../../services/api', () => ({
  domainsAPI: { get: jest.fn() },
  projectsAPI: {
    get: jest.fn(),
    update: jest.fn(),
  },
  mapsAPI: {
    getState: jest.fn(),
  },
  exportAPI: {
    downloadProjectBundle: jest.fn(),
    downloadTweets: jest.fn(),
    downloadGeoJSON: jest.fn(),
    downloadJSON: jest.fn(),
    downloadKML: jest.fn(),
    downloadKMZ: jest.fn(),
    geoserver: jest.fn(),
    getProjectLogSummary: jest.fn(),
    downloadProjectLogs: jest.fn(),
  },
}));

const mockedUseApp = useApp as jest.Mock;
const mockedProjectsGet = projectsAPI.get as jest.Mock;
const mockedMapsGetState = mapsAPI.getState as jest.Mock;
const mockedGetProjectLogSummary = exportAPI.getProjectLogSummary as jest.Mock;
const mockedDownloadProjectLogs = exportAPI.downloadProjectLogs as jest.Mock;
const mockedDownloadProjectBundle = exportAPI.downloadProjectBundle as jest.Mock;

describe('ProjectManifest Operational Logs', () => {
  beforeEach(() => {
    (domainsAPI.get as jest.Mock).mockResolvedValue({ data: { success: true, domain: null } });
    mockedUseApp.mockReturnValue({
      state: {
        currentProject: {
          id: 'test-project-123',
          key: 'test-project-123',
          name: 'Test Project',
          date: '2026-03-02',
          status: 'Local',
          description: '',
        },
        activeDomain: null,
        domainState: null,
        tweets: [],
        mapData: null,
      },
      dispatch: jest.fn(),
    });

    mockedProjectsGet.mockResolvedValue({
      data: {
        success: true,
        project: {
          id: 'test-project-123',
          key: 'test-project-123',
          name: 'Test Project',
          date: '2026-03-02',
          status: 'Local',
          description: '',
          has_domain: false,
          domain_count: 0,
          geoserver_exported: false,
          domain_files: [],
        },
      },
    });

    mockedMapsGetState.mockResolvedValue({
      data: {
        success: true,
        state: null,
      },
    });

    mockedGetProjectLogSummary.mockResolvedValue({
      data: {
        success: true,
        summary: {
          project_key: 'test-project-123',
          generated_at: '2026-03-02T20:00:00Z',
          window: {
            from: '2026-03-01T10:00:00Z',
            to: '2026-03-02T19:55:00Z',
          },
          counts: {
            total: 42,
            actions: 33,
            errors: 9,
          },
          by_operation: {
            'tweets.collect_tweets_async': 8,
          },
          by_status: {
            '200': 31,
            '500': 9,
          },
          retention: {
            max_days: 30,
            max_total_bytes: 52428800,
          },
        },
      },
    });

    mockedDownloadProjectLogs.mockResolvedValue({ data: {} });
    mockedDownloadProjectBundle.mockResolvedValue({ data: {} });
  });

  afterEach(() => {
    jest.clearAllMocks();
  });

  it('renders project log summary metrics', async () => {
    render(<ProjectManifest />);

    await waitFor(() => {
      expect(mockedGetProjectLogSummary).toHaveBeenCalledWith('test-project-123');
    });

    expect(screen.getByText('Operational Logs')).toBeInTheDocument();
    expect(await screen.findByText('Total Events')).toBeInTheDocument();
    expect(screen.getByText('Errors')).toBeInTheDocument();
    expect(screen.getByText('42')).toBeInTheDocument();
    expect(screen.getByText('9')).toBeInTheDocument();
  });

  it('exports JSONL logs with errors-only filter when selected', async () => {
    render(<ProjectManifest />);

    await waitFor(() => {
      expect(mockedGetProjectLogSummary).toHaveBeenCalledTimes(1);
    });

    fireEvent.click(await screen.findByRole('checkbox', { name: /errors only/i }));
    fireEvent.click(screen.getByRole('button', { name: 'Download Logs (JSONL)' }));

    await waitFor(() => {
      expect(mockedDownloadProjectLogs).toHaveBeenCalledWith('test-project-123', {
        format: 'jsonl',
        errors_only: true,
      });
    });
  });

  it('can include DAT survey photo binaries in a full bundle', async () => {
    jest.spyOn(window, 'confirm').mockReturnValue(true);
    render(<ProjectManifest />);

    fireEvent.click(await screen.findByRole('checkbox', {
      name: /include size-capped noaa dat survey photos/i,
    }));
    fireEvent.click(screen.getByRole('button', { name: 'Download Bundle' }));

    await waitFor(() => {
      expect(mockedDownloadProjectBundle).toHaveBeenCalledWith(
        'test-project-123',
        { include_dat_attachment_binaries: true },
      );
    });
  });

  const oldGeometry: any = { type: 'FeatureCollection', features: [{ type: 'Feature', properties: { name: 'Old' }, geometry: { type: 'Point', coordinates: [-97,35] } }] };
  const currentGeometry: any = { type: 'FeatureCollection', features: [{ type: 'Feature', properties: { name: 'Current' }, geometry: { type: 'Point', coordinates: [-100,31] } }] };
  const cachedDomain = () => {
    const cached = { layers: [{ key: 'old', geojson: oldGeometry }], visibleLayers: new Set(['old']), selectedLayers: new Set(['old']) };
    const previous = mockedUseApp();
    mockedUseApp.mockReturnValue({ ...previous, state: { ...previous.state, domainState: cached, activeDomain: { geojson: currentGeometry } } });
    return cached;
  };
  const clickDomainExport = () => fireEvent.click(within(screen.getByRole('heading', { name: 'Download GeoJSON' }).closest('.export-card') as HTMLElement).getByRole('button', { name: 'Download' }));

  it('exports the current canonical domain instead of stale browser geometry while retaining the editable draft', async () => {
    const cached = cachedDomain();
    (domainsAPI.get as jest.Mock).mockResolvedValue({ data: { success: true, domain: { geojson: currentGeometry } } });
    render(<ProjectManifest />); clickDomainExport();
    await waitFor(() => expect(exportAPI.downloadGeoJSON).toHaveBeenCalledWith(expect.objectContaining({ geojson: currentGeometry })));
    expect(domainsAPI.get).toHaveBeenCalledWith('test-project-123');
    expect(cached.layers[0].geojson).toEqual(oldGeometry);
  });
  it('retains explicit missing-domain draft recovery without exporting cache on transient server failure', async () => {
    cachedDomain(); (domainsAPI.get as jest.Mock).mockRejectedValue({ response: { status: 500 } });
    const page = render(<ProjectManifest />); clickDomainExport();
    await screen.findByText(/current.*domain.*could not|could not.*current.*domain/i);
    expect(exportAPI.downloadGeoJSON).not.toHaveBeenCalled();
    (domainsAPI.get as jest.Mock).mockRejectedValue({ response: { status: 404 } });
    clickDomainExport();
    await waitFor(() => expect(exportAPI.downloadGeoJSON).toHaveBeenCalledWith(expect.objectContaining({ geojson: oldGeometry })));
    expect(screen.getByText(/Browser draft exported as GeoJSON/)).toBeInTheDocument();
    page.unmount();
  });
});
