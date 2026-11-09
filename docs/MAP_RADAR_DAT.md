# Deployment map, radar and DAT

Run TweetMapper as an internal application with one Gunicorn worker and up to
ten concurrent analysts. Independent annotation layers and personal evidence
selections remain separate from explicitly published project defaults. Configure
gateway identity, credentials, persistent storage and any optional GeoServer
connection for the deployment using [Setup](SETUP.md).

## Weather sources

The map combines these sources for post-event analysis:

- Archived NEXRAD Level II reflectivity, radial velocity, correlation coefficient
  and differential reflectivity, with selectable radar/tilt and preview/analysis
  raster quality, including a maximum-detail mode.
- NOAA DAT survey points, paths, polygons and photo metadata, with immutable
  snapshots, revision comparison, local review notes and assignments.
- Archived NWS warning polygons for the selected event window.
- Typed tornado outlook/watch/warning/discussion/report inputs for optional
  Autopilot, separate from frozen historical evidence.

Radar moments and surveyed damage describe different evidence. NCEI describes
[Level II moments](https://www.ncei.noaa.gov/products/radar/next-generation-weather-radar),
including the source data used to render the radar fields.

DAT coverage depends on the source survey. Missing features, unknown ratings,
preliminary data or incomplete photo metadata must remain visible as source
limitations; the app must not manufacture a survey or silently mark it final.
The optional DAT From/Through controls select whole UTC calendar days, including
the final day's afternoon and evening. The backend still intersects those bounds
with the project's executed event window. Blank bounds use that saved window;
they do not expand it.

## Radar controls

Choose a station from the picker or enable **Show radar stations** and click its
station-code label on the map. Labels distinguish the selected station, the
station supplying the displayed loop, and stations without archived scans for
the event window. The map shows the nearby candidate stations offered by the
picker. Enabling the overlay fits those stations into view; selecting one
highlights it on the map and opens the Radar panel, even when the sidebar was
collapsed.

Choosing a station opens matching saved evidence for the current domain and
event window when available. Otherwise the panel identifies the selected
station separately from the displayed source and offers **Load [station]
radar**. Station selection does not automatically start a download. The owner's
Load action starts shared editing when needed before loading the selected
station. If access is blocked, the card explains the required action. Everyone
can open saved loops.

The main controls show the product, loaded scan time, frame position, playback,
opacity and color scale. **Radar details** contains volume timing, window,
quality, elevation and processing provenance. **Render settings** contains
the fields, quality and requested tilt for a new render. Material fallback or
missing-time warnings remain visible beside the main controls.

### Weak reflectivity returns

**Minimum reflectivity**, below Opacity, reduces weak echoes in the display.
The personal setting defaults to **15 dBZ**, with **Off**, **10**, **15** and
**20 dBZ** choices. It applies only to reflectivity, including either side of
a product comparison. Velocity, CC and ZDR are unchanged.

This can also hide light precipitation and other weak returns. Choose **Off**
to restore the unfiltered display. The legend identifies the applied
**Weak-echo cutoff**. Coarse legacy color bins can retain returns near a cutoff;
unknown colors are retained conservatively. Unsupported saved rasters or
palettes stay unfiltered and show a notice instead of claiming a cutoff.

Changing the cutoff reuses prepared 512px display tiles. It does not download
new NEXRAD volumes or invoke the native renderer. Original PNGs, meteorological
values and radar/project exports remain unfiltered; the saved personal view
records the requested display setting separately.

### High-definition analysis

New renders default to **Analysis · 4096 px**. **Maximum · 8192 px** uses a finer
raster and more server processing and storage. Analysis and Maximum preserve
native polar gate edges with 256 color steps; they do not smooth or generate
meteorological data.
The raster extent is the padded domain intersected with the station's full
coverage envelope. This removes empty canvas without changing the executed SPC
polygons. All products and frames retain one shared geographic raster extent.

To improve an existing loop, choose the desired quality under **Render
settings**, then use **Load [station] radar**. Saved loops keep their original
pixels and provenance; choosing a higher quality creates a new loop. The load
card identifies the saved and requested image sizes.

All qualities use the configured server frame limit (120 by default). Requests
above that limit are evenly sampled and marked as truncated, with available,
attempted, rendered and failed counts in Radar details. Older saved loops keep
their recorded limits. Radar loads share a renderer; queued requests say
**Queued** until capacity is available. Operations also reports their status.

The map displays saved 512px image tiles at the required zoom instead of decoding
whole 8K images. Only visible tiles and the next requested frame are held by the
map. A bounded worker creates each persistent display pyramid once from its
original PNG; changing products never invokes the meteorological renderer.
Playback waits for each loaded frame instead of advancing past slow images.
Exports package radar assets from disk rather than loading the complete image
history into server memory.

### Saved renders and reopening

Rendered loops persist in the data volume. Normal **Load** reuses a validated
completed render for the same executed domain, event window, station, tilt,
quality, processing version and frame coverage. A render containing all four
products can satisfy a request for fewer products. Identical in-progress
requests share the existing job rather than creating another one.

Leaving the map or app does not cancel that job. Returning to the same project
resumes monitoring without another render request. A newer saved-loop or station
choice wins over an older job result. Product, comparison and visibility choices
are personal and saved immediately; saved-loop reads do not wait for external
station-availability checks.
Unacknowledged radar choices are retained locally and retried on reopening, so
a quick reload cannot revive an older comparison mode or saved-loop selection.
If an interrupted save from the same tab causes a revision conflict, recovery
requires an exact match to that earlier write before retrying once. A different
change remains a conflict: reload restores the latest saved view and does not
replay the rejected radar choice over it.

**Rebuild from source** under Render settings explicitly bypasses completed-render
reuse for one authorized load. It still joins an identical running request.
Use it for deliberate reprocessing, not for changing products or reopening the
app. Existing source snapshots remain immutable.

Display tiles are derived caches stored beside their loop. They survive restarts
and are removed with that loop. A full-volume backup retains them; portable
project/radar exports omit mutable display-cache files and can rebuild those
tiles from the exported PNGs without downloading or rerendering radar data.
Tiles require additional disk space; monitor storage in Operations.

Output pixels are different from observation resolution. Consult the recorded
native gate and ray spacing, chosen elevation and sweep time in Radar details.
For low-level structure, choose a nearby radar; beam height and ray footprints
increase with distance from the station.
The [NWS radar product specification](https://www.weather.gov/media/roc/Documentation/2620003M.pdf)
describes super-resolution sampling; an enlarged display cannot recover detail
that the radar did not observe. Radar opacity and overlapping map layers also
affect color contrast; use full radar opacity and hide filled context layers
when inspecting its color scale.

## Historical SPC outlooks

Import the original archived SPC KMZ or shapefile ZIP through Domain Selection
and select the original hazard polygons you want to execute. A local rectangle
is a separate geographic selection, not an SPC outlook. Preserve the original
file and issuance/validity metadata when comparing older events.

The [March 14, 2025, 2000 UTC Day 1 outlook](https://www.spc.noaa.gov/products/outlook/archive/2025/day1otlk_20250314_2000.html)
uses the legacy significant-tornado layer (`sigtorn` / `SIGN`), alongside tornado
probability contours. Keep that layer's historical meaning; do not relabel it as
a modern Conditional Intensity Group. NOAA describes the later
[Conditional Intensity display change](https://www.weather.gov/news/262402-spc).
An evening event on March 14 in Central Daylight Time can require March 15 UTC
archive dates; radar and warning requests use the saved UTC event window.

## Time and imagery interpretation

A source radar volume has a start time, but the selected sweep can occur minutes
later. Each rendered field carries its actual sweep start/end when available.
The archive search window selects source volume start times; it is not an
assertion that every ray in that volume was acquired inside the same interval.
The comparison view shows both products' processing, elevation, legend and sweep
times. Older loops without these fields explicitly have unknown sweep timing;
the source volume timestamp alone does not establish their acquisition time.

Playback keeps the last loaded image and its timestamp while another frame loads
or a zoom finishes. Brief cached-frame loads do not flash a loading message;
sustained loading and failures appear without moving the playback controls.

Radar rasters use explicit gate edges before Web Mercator projection. Preview
and analysis quality change output pixels, not the native sampling of the
radar. Fixed physical color scales keep frames comparable; raw/dealiased fallback
metadata and missing-data masks remain part of the evidence.
Satellite basemap tiles provide orientation; their acquisition date remains
unspecified, regardless of the selected event window.

The project banner describes the saved backend domain. Manifest domain exports
read that saved selection again before generating a file, so a retained editor
cache cannot select an older area. A server read failure blocks export. When no
saved domain exists, recovered local file exports use a `browser_draft` filename
and an explicit draft notice; the editable cache remains available.

The warning menu is **whole-window context**, not an assertion that every
polygon was active at the displayed radar frame. Interval queries include both
warnings already active at the beginning and warnings starting during the
interval, plus available follow-up polygons. Polygon validity is filtered to
that window when metadata exists. The menu reports effective coverage, a clipped
long request and any polygons missing individual validity metadata. Invalid
windows and invalid upstream KML return an explicit error instead of a false
no-warning result. The underlying archive documents its
[time selection and follow-up options](https://mesonet.agron.iastate.edu/cgi-bin/request/gis/watchwarn.py?help=).

## Map state and collaboration

Normal product buttons show that product across the entire map and exit
comparison, including when the chosen product was already on the left. Active
comparison is labeled outside the collapsed Radar section and on the map; use
**Single product** to leave it. The dedicated left/right comparison selectors
keep comparison enabled.

**Annotations** is a separate section above Media Filters. Annotations,
Engagement Filters and My View can each be collapsed; the browser remembers
these choices per analyst. Collapsing a section keeps its values and drafts,
and the My View heading indicates unsaved changes while its controls are hidden.

**Save my view** stores the analyst's viewport, filters, visible annotation layers
and selected tweet/DAT/radar evidence. **Publish project default** is a separate
owner action with an editing lease and current revision. It does not replace
teammates' existing personal views.

Annotation tools edit only the chosen authorized working layer. Domain geometry,
NOAA observations and other analysts' layers remain protected. **Done** finishes
editing and flushes pending changes. A conflicting save retains a recoverable
draft; download it, save a personal copy or use **Saved versions** to restore a
retained revision. Copies remain visible after reload without revealing hidden
teammate layers.

If another client changes the executed domain or event window, the map asks for
an explicit context reload. New DAT syncs, radar renders and warning downloads
wait for that reload. Previously saved evidence stays readable, with its own
capture window and provenance. Selecting saved evidence is personal and does
not apply a new shared default.

After changing the domain, an older selected radar loop keeps its original
geographic extent. Use **Refresh saved loops** and the **Loop** selector to open
a newly rendered loop. A different saved extent is flagged explicitly; **Open
project default radar loop** opens the published loop without changing anyone
else's selection. A single NEXRAD station covers its own observation range,
even when the selected SPC outlook extends beyond it.

## Loading, errors and evidence consistency

| Area | Behavior |
| --- | --- |
| Map lifecycle | Pan/zoom, resize, route changes and delayed geolocation callbacks do not act on a removed map; standard pin icons and shadows load on nested project routes |
| Map controls | Sidebar resizing updates Leaflet dimensions; fullscreen includes evidence controls, legends and context alerts; locating overlapping observations selects the requested source record |
| Personal state | Reload restores the analyst's view; an old save acknowledgement cannot replace newer filters or field choices |
| Collection navigation | Selecting a saved collection and immediately leaving Tweet Controls still loads and remembers that selection; late responses from another collection cannot replace it |
| Collaboration | Other analysts' views/layers remain independent; owner publication is explicit; stale saves reject rather than overwrite |
| Deleted projects | Late personal-view and presence requests return a generic 404 and cannot recreate a deleted project directory |
| Annotation tools | Point, line, polygon, rectangle and text creation persist through reload; a new authorized text marker accepts typing immediately; vertex edits, drag and history restore affect the selected layer |
| Annotation recovery | A conflicting edit can be saved as a visible personal copy and survive reload without revealing previously hidden teammate layers; failed saves retain recoverable drafts |
| Shared context | A changed executed domain or event window requires an explicit context reload before a new DAT sync, radar render or warning download; frozen evidence remains readable; banner labels and Manifest domain exports then use the saved canonical selection |
| Source selection | Rapid A-to-B selections reject late A responses; a failed or pruned selection retains the last successful evidence |
| Radar loading | Images, loop identity, displayed frame, labels, processing and legends agree; a failed different-loop load cannot retain old pixels under new metadata |
| DAT review | Assignments do not discard unsaved notes or advance their note revision; stale notes retain drafts and return a conflict |
| Freshness | Out-of-domain/hole photos do not create permanent false alerts; an incomplete comparison is not represented as confirmed edits |
| Provider paging | Transfer-limited feature/photo queries are bounded and report incomplete/cancelled results honestly |
| Durability | Complete DAT/radar directories interrupted before index publication reappear in history; incomplete/corrupt staging is not advertised |
| Cancellation | A cancellation observed before final publication does not publish a new artifact; already-completed evidence remains readable |
| Exports | Personal DAT candidates can be bundled without publishing a shared default; immutable source properties/photos/provenance and review metadata remain distinct |
| Export fidelity | GeoJSON/JSON retain raw nested/media/Unicode data; KML/KMZ retain zero/false values and escaped text; DAT CSV/GeoPackage and radar PNG/provenance agree with the saved source |
| Retention | Read/view/export pins protect held evidence; pruning and pin admission have one consistent lock order |
| Warnings | Active-at-window-start events are included, repeated polygons are deduplicated, coverage limits are explicit and stale project/domain responses are ignored |

## Recovery and administration

When investigating a failed load, keep the saved evidence and local drafts.
Check the selected source, its captured window, the visible error and
**Operational Logs** before retrying. A successful health response confirms
application configuration; it does not establish external provider access or
GeoServer permissions.

Use the full-volume [backup/restore runbook](STORAGE_BACKUP.md) for recovery;
individual exports do not replace the control database. Keep the
[secrets/identity setup](SECRETS_MANAGER.md) and
[team operations](TEAM_OPERATIONS.md) with the deployment configuration.
