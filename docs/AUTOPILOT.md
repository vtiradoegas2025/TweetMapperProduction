# Tornado Autopilot

Autopilot polls official weather products and starts bounded TweetMapper
collection when an enabled tornado signal intersects a configured area of
interest. New policies are saved **disabled**. Preview never collects tweets.
Existing policies retain their original outlook-and-duration behavior until
an owner explicitly changes, previews, and enables their settings.

## Event-based collection

New policies default to **Follow tornado activity**, a **one-hour quiet period**,
and a **12-hour hard maximum**. Both durations are editable in minutes or hours;
the hard maximum can be raised to 24 hours. This avoids choosing a fixed time
of day for storms that may occur overnight or at different times on different
days.

Each enabled source can qualify independently. A tornado watch or report does
not need to meet the outlook probability threshold first.

| Source | Qualifying evidence |
| --- | --- |
| Tornado watches | NOAA's current watch layer, with tornado phenomenon `TO`, watch significance `A`, a tornado-watch product type, valid times and polygon geometry |
| Tornado warnings | NOAA's current warning layer, with `TO`, warning significance `W`, a tornado-warning product type, valid times and polygon geometry |
| Tornado-watch mesoscale discussions | An SPC `SWOMCD` product issued by `KWNS` whose **Concerning** heading explicitly names a Tornado Watch; current UTC validity and the product's LAT/LON polygon are required |
| Preliminary tornado reports | NWS Local Storm Reports explicitly typed `Tornado`, with valid report times and coordinates inside the area of interest |

Generic severe-weather discussions, severe thunderstorm watches, hail, wind,
funnel-cloud reports and winter-weather products cannot trigger these sources.
A tornado mentioned somewhere in mixed-hazard discussion prose is insufficient.
Tornado reports are preliminary reports, not a finalized damage survey.

The watch/warning feed is the official
[NOAA watch/warning service](https://mapservices.weather.noaa.gov/eventdriven/rest/services/WWA/watch_warn_adv/FeatureServer).
Its published update interval is five minutes. Discussions are read from the
[NWS SPC discussion-product API](https://api.weather.gov/products/types/SWO/locations/MCD).
The official [NWS Local Storm Reports service](https://mapservices.weather.noaa.gov/vector/rest/services/obs/nws_local_storm_reports/MapServer)
updates every 30 minutes. Polling does not remove upstream publication delays.

Enabled activity policies are checked about every two minutes. Shared caches,
single-flight fetches, response-size limits and short failure backoff keep ten
analysts from duplicating feed downloads. Feed failures are shown in Preview
and Operations. Only verified signals participate; an unavailable source never
supplies invented activity or extends an existing quiet deadline.

For reports, configure the maximum report age, minimum number of distinct
reports, and radius around each report. Defaults are one report no older than
one hour and a 25 km radius, clipped to the area of interest. A report point
must actually lie inside that area, including its polygon holes. Repeated
polling of the same report does not make it newer.

## When a run stops

Active, still-valid watches, warnings and qualifying discussions keep moving
the **quiet deadline** forward when verified again. A report uses its actual
event time. After the last qualifying activity, collection continues only for
the configured quiet period.

The **hard deadline never moves later**. It is anchored when the incident becomes
eligible, or at a future outlook's valid start; queue delays cannot extend it.
The earlier of the quiet deadline and hard deadline wins. Record limits, daily
request/run limits, Pause, shutdown or an uncertain provider outcome may stop
collection sooner. Raising the runtime alone does not raise those budgets.
The run history reports its actual stop reason.

The execution area is frozen from qualifying polygons intersected with the
configured area of interest. Activity outside that frozen area cannot extend
that run or silently broaden its domain. Still-fresh activity can qualify a
subsequent incident when the previous one ends and limits permit. A genuinely
new product can therefore start a new bounded incident later in the same SPC
convective day. The same cached product cannot restart a completed or cancelled
incident. New activity never silently replays uncertain paid work.

Each incident gets a dedicated project owned by the policy creator. Manual
projects, annotation layers, private views and other analysts' selections are
not replaced. The search and post-ingestion relevance filter remain tornado-only.
`automation_origin.json` preserves the policy revision, verified signals and
geometry; project bundles include it as `automation/origin.json`.

## Optional outlook triggers and legacy policies

Enable **Include outlook trigger** to also accept a qualifying Day 1 or Day 2
SPC tornado probability outlook. Each day has an independent enabled toggle and
minimum probability: 2, 5, 10, 15, 30, 45 or 60 percent. Future Day 2 areas wait
for their valid period; at rollover, the current Day 1 tornado feed confirms the
period using its original Day 2 threshold.

Only the typed tornado layers, Day 1 layer 3 and Day 2 layer 11 in the
[SPC outlook service](https://mapservices.weather.noaa.gov/vector/rest/services/outlooks/SPC_wx_outlks/FeatureServer),
are used. Wind, hail, categorical, CIG and combined Day 3 products cannot trigger
collection. Missing, expired, mixed or incomplete metadata fails closed for that
day. An empty probability layer lacks current issuance metadata and is shown as
unavailable, rather than assumed to be a verified all-clear forecast.

**Fixed duration / outlook mode** retains the older behavior: an outlook starts
a run and its duration is capped by the outlook expiry. Set the duration in
minutes or hours. That mode records one execution
per area/convective expiry to prevent duplicate billing. A never-dispatched intent
skipped after a downgrade may qualify again after an upgrade.

## Budgets, ownership and recovery

All requests share `TWITTER_ACCOUNT_MAX_REQUESTS_PER_DAY` (default 2000).
`TWITTER_MANUAL_REQUEST_RESERVE` (default 100) keeps headroom from unattended work.
Each policy also has finite daily request/run limits and a per-run record cap.
These are request/record limits, **not a guaranteed dollar amount**. Pagination,
retries and returned duplicate rows can increase provider usage. The ledger
covers this deployment; reconcile earlier or other-application usage in the
provider account and use its spending controls.

A reservation is persisted before each provider attempt. Uncertain transport or
accounting outcomes stop automatic work without replaying the paid request.
Unknown outcomes require reconciliation. Known failed, still-valid runs permit
an explicit owner retry; budgets still apply.
Pending recovery of this deployment's streaming rules also blocks new paid
requests, including REST polling. Automatic intents wait in the queue without
spending a dispatch. Cleanup requests remain available so recovery can finish.

Manual work has priority. At most one unattended collector is admitted at a
time. The shared queue holds at most 128 pending jobs, with eight active jobs
and two active jobs per analyst by default. Radar rendering has a one-job cap.
Continuous manual activity may delay an unattended incident until it expires.

**Pause** disables the policy, cancels pending intents, and requests stop for its
collector. Already-sent HTTP requests may finish; no new paid attempt may be
reserved after Pause or shutdown. An owner must pause the policy and wait for
work to finish before manually taking over an automatically managed domain.

`AUTOMATION_SCHEDULER_ENABLED=false` stops the scheduler, and
`QUEUE_DISPATCH_ENABLED=false` holds background dispatch. Restoring storage also
sets a persistent execution hold. Follow [storage recovery](STORAGE_BACKUP.md)
to reconcile restored queue entries, provider requests and owned streaming rules
before explicitly resuming. Restoring an old ledger does not undo provider usage.

Team metadata, policies, incident history, signal deduplication, request accounting
and owned stream-rule recovery live in `/data/projects/.control.sqlite3` and its
WAL files. Use the supplied quiesced full-volume backup helper. Individual project
JSON exports are not a complete deployment backup.
