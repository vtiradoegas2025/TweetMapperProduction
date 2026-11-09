# TweetMapper Frontend

React + TypeScript frontend for TweetMapper.

## Development

Use Node 24 LTS, matching the Docker builder and CI.

```bash
npm ci --legacy-peer-deps
npm start
```

Runs at `http://localhost:3000` and expects backend API at `http://localhost:5000/api`.

This starts only the frontend. A separate native backend must run on port 5000
with `CORS_ORIGINS=http://localhost:3000`, its Flask secret, and the provider key
set in its process environment. Native Python startup does not automatically
load the repository `.env`. For the complete app, run `python3 setup.py` from the
repository root and choose local Docker. See [Setup](../../docs/SETUP.md) for the
requirements; the Docker app uses port 9000.

## Path-Based Production Deployments

For deployments under a URL subpath (for example `/geoserver/TweetMapper`), build with:

- `REACT_APP_BASE_PATH`
- `PUBLIC_URL`
- `REACT_APP_API_URL`

These are build-time settings wired in the repository Docker files and Compose
configurations. Changing the subpath requires rebuilding the static frontend.

## Production Build

```bash
npm run build
```

## Test

```bash
CI=true npm test -- --watchAll=false --runInBand
npx tsc --noEmit
```

## Key Areas

- Domain configuration and execution.
- Tweet collection controls (realtime/archive).
- Deployment map rendering and media popups.
- Project/export management.

For full platform run instructions, see [the project README](../../README.md).
From the repository root, `make verify` also runs backend and safe operations
regressions after development dependencies are installed.

## Team workspace

Use **Team** to choose your local analyst name or inspect the identity provided
by the existing organizational gateway. Projects belong to their creator.
The owner uses **Edit shared settings** to acquire a renewable editing session
before changing a domain, configuration, metadata or project default. Browsing
collections and saved weather evidence stays personal.

On the map, **Save my view** remembers your viewport, filters and selected
collection, DAT snapshot and radar loop. **Publish project default** is a separate
owner action; it does not move other analysts off their existing personal views.

The **Annotations** panel selects an editable personal layer and controls which
team layers are visible. **Annotate** edits only that working layer; **Done** waits
for versioned saving. Failed saves retain a browser draft. A conflicting draft
can be downloaded or saved as a personal copy; **Saved versions** restores a prior
revision as a new save. Other analysts' original layers and NOAA observations
remain protected.

A collection can run while analysts inspect different saved evidence. Live
previews require an explicit **Follow** action and continue onto the map. Closing
a viewer disconnects its preview and does not stop the shared collector; its
creator or a maintainer uses **Stop** and waits for finalization.

**Operations** shows work ownership, queue state, storage and provider/account
budgets. **Autopilot** creates disabled tornado-only policies. Upload an area of
interest, choose qualifying tornado activity sources and finite limits, save a
disabled draft and preview the signals. New policies use a one-hour quiet period
and a twelve-hour hard runtime cap, editable in minutes or hours. Fresh qualifying
activity can extend the quiet deadline but cannot move the hard cap or budgets.
Day 1 / Day 2 outlooks are optional additional triggers with independent
thresholds. Existing policies retain outlook timing until their owner chooses
activity timing. Only the owner can explicitly confirm and enable collection.
Preview does not collect tweets. A restored deployment can hold dispatch pending
maintainer review.

See [Team operation](../../docs/TEAM_OPERATIONS.md) and
[Autopilot operation](../../docs/AUTOPILOT.md) for deployment and recovery details.
