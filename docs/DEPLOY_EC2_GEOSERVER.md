# Deploy TweetMapper behind an existing Traefik gateway

For guided local or AWS setup, use [the setup assistant](SETUP.md).
This reference describes the existing GeoServer-domain routing configuration;
a new private EC2 deployment does not need a GeoServer or Traefik installation.

Target URL:

- `https://geoserver.disasterimaging.com/geoserver/TweetMapper`

This repository includes a standalone `docker/docker-compose.ec2.yml`, which connects TweetMapper to the existing Traefik network at that path.

## Prepare environment file

```bash
cp .env.example .env
```

Then set the required values in `.env`. This document concerns hosting the
TweetMapper app under the existing domain. Optional GeoServer publishing is a
separate connection; sharing a host does not
configure that connection.

## Required values to fill

Fill `FLASK_SECRET_KEY` with a generated secret and `TWITTERAPIIO_KEY` with the
real provider key. Keep GeoServer settings blank until optional publishing is
configured:

```env
# TweetMapper (.env)
FLASK_SECRET_KEY=YOUR_GENERATED_SECRET
TWITTERAPIIO_KEY=YOUR_PROVIDER_KEY
GEOSERVER_URL=
GEOSERVER_USER=
GEOSERVER_PASSWORD=
```

The existing database, WordPress, and GeoServer server-admin settings belong to
their own stack. TweetMapper's Compose file does not manage those services.
For production, use the external mode-600 env file described in
[DEPLOYMENT.md](DEPLOYMENT.md), rather than committing credentials.
For a metadata-only EC2 file backed by the instance role, use
[SECRETS_MANAGER.md](SECRETS_MANAGER.md) and
`deploy/aws/runtime.env.example`. Local environment secrets remain supported;
strict gateway identity is optional and requires the trusted-header setup.

## What to run

Keep the existing Traefik/GeoServer stack running separately. From this repository
root, run TweetMapper's standalone configuration. Set `TRAEFIK_NETWORK` in `.env`
to the existing external Traefik network's name (default `traefik`).

```bash
docker compose --env-file .env -f docker/docker-compose.ec2.yml config --quiet
docker compose --env-file .env -f docker/docker-compose.ec2.yml up -d --build --wait
```

For the production env file outside the checkout, use:

```bash
ENV_FILE=/etc/tweetmapper/.env docker compose --env-file /etc/tweetmapper/.env -f docker/docker-compose.ec2.yml up -d --build --wait
```

All relative build/env paths resolve from this repository's `docker/`
directory. See [DEPLOYMENT.md](DEPLOYMENT.md) for tagged-image CD and rollback.

## Required change in existing GeoServer router

In your current `geoserver` service labels, merge these path/priority routing
fields so TweetMapper can own `/geoserver/TweetMapper`. Preserve the existing
middleware and other stack labels:

```yaml
labels:
  - "traefik.enable=true"
  - "traefik.http.routers.geoserver.rule=Host(`geoserver.disasterimaging.com`) && PathPrefix(`/geoserver`)"
  - "traefik.http.routers.geoserver.entrypoints=websecure"
  - "traefik.http.routers.geoserver.tls.certresolver=myresolver"
  - "traefik.http.routers.geoserver.priority=100"
  - "traefik.http.services.geoserver.loadbalancer.server.port=8080"
```

TweetMapper routers in `docker/docker-compose.ec2.yml` use priorities `300` (API) and `200` (UI), so they win for `/geoserver/TweetMapper/*`.

The existing internal-domain authentication remains part of the surrounding
deployment. Authentication configured on the Traefik entrypoint or globally
continues to apply. If it is attached to individual routers, also include the
existing authentication middleware on **both** TweetMapper routers: middleware
on the lower-priority GeoServer router is not inherited by these routes.

For the manual Compose profile, set the complete middleware chains in the
deployment environment file. Replace `existing-auth@file` with the gateway's
actual middleware name or chain, retaining each router's strip middleware:

```env
TWEETMAPPER_API_MIDDLEWARES=existing-auth@file,tweetmapper-api-strip
TWEETMAPPER_UI_MIDDLEWARES=existing-auth@file,tweetmapper-ui-strip
```

Middleware order is preserved. The defaults contain only the strip middleware,
so installations with entrypoint/global authentication need no override. This
passes through the existing gateway configuration; it does not create a login
service. Guided setup uses its separate `gateway_middlewares` setting.

Before applying the Compose profile, inspect the resolved labels with the
selected environment file and confirm both chains retain the gateway's existing
authentication. Verify an unauthenticated request through the gateway follows
its normal denial or login behavior for both the UI and `/api/team/me`.

## Sanity checks after deploy

```bash
curl -I https://geoserver.disasterimaging.com/geoserver/TweetMapper
curl -fsS https://geoserver.disasterimaging.com/geoserver/TweetMapper/health
curl -I https://geoserver.disasterimaging.com/geoserver
```

Expected:

- TweetMapper UI responds on `/geoserver/TweetMapper`
- TweetMapper backend health responds on `/geoserver/TweetMapper/health`
- GeoServer remains available on `/geoserver`

Inspect health JSON as well as the HTTP response. `twitter_api_configured` is a
configuration check, and does not make a paid upstream request. Live GeoServer
publishing requires its own URL, credentials and workspace permission checks.
