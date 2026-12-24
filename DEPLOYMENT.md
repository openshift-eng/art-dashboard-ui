# Layered RHCOS on OpenShift

The Makefile targets the `layered-rhcos` project on the current `oc` cluster.
Check `oc whoami --show-server` before publishing. The project must already
exist and the cluster must support Docker strategy builds, an integrated
image registry, Routes and service serving certificates.
The publishing machine needs `oc`, Make, tar and Python 3.

## Registry access

Use a dedicated pull-only Docker configuration with inline `auth` entries
covering both repositories for node and extensions images.

| OpenShift groups | Quay repository |
| --- | --- |
| 4.19–4.23 and 5.0 | `quay.io/openshift-release-dev/ocp-v4.0-art-dev` |
| 5.1 and 5.2 | `quay.io/redhat-user-workloads/ocp-art-tenant/art-images` |

Keep the configuration outside the source tree.
An administrator can provision this Secret directly, or use a file as follows.

```sh
oc -n layered-rhcos create secret generic layered-rhcos-pull \
    --type=kubernetes.io/dockerconfigjson \
    --from-file=.dockerconfigjson=/path/to/dedicated-pull-config.json
```

The dashboard mounts this Secret read-only at `/etc/quay/config.json` for
Registry V2 and `oc image`. Without it the dashboard and group list are
available, but registry lookups report a credential error. After provisioning
or rotating it, allow time for the projected file to update and select
**Refresh**. The cluster deployment uses `PUBLIC_BUILD_DATA=1` to read
public GitHub refs with Git and download each `group.yml` at its exact
commit. It needs outbound access to GitHub, raw.githubusercontent.com,
Quay and its layer storage endpoints.

## Shared Redis cache

The [Deployment](openshift/deployment.yaml) reads `REDIS_SERVER_PASSWORD` from
the optional `layered-rhcos-redis` Secret in this project. Provision it before
publishing from a shell with `REDIS_AUTH_TOKEN` set and shell tracing disabled.

```sh
test -n "$REDIS_AUTH_TOKEN" && printf '%s' "$REDIS_AUTH_TOKEN" |
  oc -n layered-rhcos create secret generic layered-rhcos-redis --from-file=password=/dev/stdin
```

The pod needs outbound TLS to the ART Redis endpoint, currently
`master.redis.gwprhd.use1.cache.amazonaws.com:6379`. The dashboard uses
`GET` and `SET` on JSON string keys under `appdata:layered-rhcos:v1:`.
Each write sets an independent 30-day expiry with `EX 2592000`.
See [the cache layout](README.md#shared-build-cache). After creating or
rotating the Secret for a running dashboard, restart the Deployment so
the pod receives the updated environment variable. If the Secret is absent,
the application uses the local cache and collects missing data with `oc`.

## Publish

```sh
make deploy
```

1. [Build resources](openshift/builds.yaml) create an ImageStream and two
   binary BuildConfigs. The [base image](docker/Dockerfile.base) contains
   Python 3.11, the locked dependencies, Git and an OpenShift 4.22 CLI pinned
   by digest. The [app image](docker/Dockerfile) adds the dashboard code.
   Make uploads only the necessary files from this working tree. Uncommitted
   changes are included. No source repository credentials are needed.
2. [Access resources](openshift/access.yaml) request the service certificate
   and redirect HTTP to HTTPS. The [public dashboard](https://layered-rhcos.apps.artc2023.pc3z.p1.openshiftapps.com/)
   serves build details, RPM inventories and refresh requests **without authentication**.
   The original doubled hostname redirects permanently to the public hostname.
   Legacy contents links open the current comparison for the same build.
   For another cluster, adjust the Route hostname and the Deployment's
   `PUBLIC_HOST` and `LEGACY_HOST` values together.
3. The [Deployment](openshift/deployment.yaml) follows the latest application
   image and terminates re-encrypted traffic in Gunicorn on port 8443. The
   pod has no mounted service account token. Keep one replica and one
   threaded worker while the application caches scans and jobs in memory.
   Redis retains the published build data across restarts. Extraction uses a 4 GiB temporary volume.
4. Make waits for the rollout and prints the short URL.

Use `make publish` for app changes, `make deploy` after base image or dependency
changes, and `make rollout` for manifest-only changes. The CLI image digest
in `docker/Dockerfile.base` should match the cluster architecture. Check the
cluster's CLI image with `oc -n openshift get istag cli:latest -o jsonpath='{.image.dockerImageReference}'`.

## Verify

```sh
oc -n layered-rhcos get builds,deployments,pods,services,routes
host=$(oc -n layered-rhcos get route rhcos -o jsonpath='{.spec.host}')
curl -sS -o /dev/null -w '%{http_code}\n' "http://$host/"
curl -sS -o /dev/null -w '%{http_code}\n' "https://$host/"
```

HTTP should redirect to HTTPS. HTTPS should return 200 or 202 directly.
If the rollout stalls, check `oc -n layered-rhcos logs bc/layered-rhcos-base`,
`oc -n layered-rhcos logs bc/layered-rhcos` and
`oc -n layered-rhcos logs deployment/layered-rhcos`.

## Evidence sources

The pod contacts the public x86_64 release-controller and CI artifact host,
and uses the internal HTTPS Brew hub for read-only RPM checks. To add the
corporate root for Brew alone, provision the public CA certificate.

```sh
oc -n layered-rhcos create configmap layered-rhcos-brew-ca --from-file=ca.crt=/path/to/root-ca.pem
```

Run `make sync-dtk` from a workstation with access to ART BigQuery to
refresh the optional Konflux data. The default uses the art-konflux-builds
query helper. Alternatively set `BQ_QUERY` to a command that reads SQL on
stdin and returns a JSON array of up to 5000 records. The query exports 180
days of successful driver-toolkit records, including only kernel development
RPMs and selected build metadata. Only compressed results enter the ConfigMap.
BigQuery credentials remain on the workstation. Repeat the command after
new DTK builds. The dashboard displays the export time. Allow for ConfigMap
propagation. A new lookup rechecks the latest available DTK snapshot.

## Build refresh every 30 minutes

The rollout applies [openshift/refresh.yaml](openshift/refresh.yaml).
The CronJob requires the Redis and Quay Secrets. It runs at minutes 00 and 30 of
each hour with overlapping runs disabled and a 55-minute deadline.
It uses the application image in a separate pod. To start an extra run:

```sh
oc -n layered-rhcos create job --from=cronjob/layered-rhcos-refresh "refresh-$(date +%s)"
```

## Optional scheduled DTK export

[openshift/dtk-refresh.yaml](openshift/dtk-refresh.yaml) runs the SQL export every six hours.
Apply it separately only if cluster access to BigQuery is authorized. It requires
the Secret `layered-rhcos-bigquery` with a `credentials.json` key for an identity
that can run queries in openshift-art and read events.builds, plus the existing
`layered-rhcos-redis` Secret with key `password`. Only the export job mounts
the BigQuery credentials. Empty exports fail before replacing the Redis snapshot.
The dashboard chooses the newer Redis or ConfigMap export and warns after
24 hours. An explicit `DTK_SNAPSHOT` path overrides both.

## Scan monitoring

Scrape `/metrics` for the process-local Prometheus counter `rhcos_scans_total`
by result (`complete`, `partial` or `failed`). Counters reset on restart.
The `/healthz` endpoint checks process availability independently of upstream services.
