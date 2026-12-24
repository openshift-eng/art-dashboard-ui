# Layered RHCOS dashboard

The [Layered RHCOS dashboard](https://layered-rhcos.apps.artc2023.pc3z.p1.openshiftapps.com/) discovers OpenShift streams from
[ocp-build-data](https://github.com/openshift-eng/ocp-build-data). It shows
the newest build for each configured RHEL version by default. **Load more** appends three at a time and
keeps expanded rows open. Expand a build ID to see the observed tags and
copy each architecture's immutable node and extensions pullspecs. The two
images load independently and missing platforms are marked explicitly.

Use **Search by build ID** from any page to open a build directly. Both
the ART ID `4.22.9.8.202611200836-0` and the dashboard ID
`4.22-9.8-202611200836` select the same build. The dashboard searches
the discovery scan for the stream in the ID, opens the matching row and loads
its node and extensions details. Share the resulting `?build=...` URL or
select **View all builds** to return to the stream.

**Refresh** rechecks the selected group's configuration and scans its registry
tags in the background. A refresh preserves a build search. In history it returns to the newest build for each configured RHEL version.
If the scan fails, the current rows stay visible. Concurrent refreshes of the
same group share one scan, with at least five seconds between starts.

The **Build source** badge beside **Build history** shows the group's current
`rhcos.from_art` flag, which may have changed since an older build.
**Kernel** groups architectures with matching node kernel versions and
labels them when versions differ. Expand a build to see the full list
of kernel RPMs under each node and extensions pullspec.

## Share a build

- [Build details](https://layered-rhcos.apps.artc2023.pc3z.p1.openshiftapps.com/?build=4.22.9.8.202611200836-0) opens the matching history row.
- [Kernel checks](https://layered-rhcos.apps.artc2023.pc3z.p1.openshiftapps.com/builds/4.22-9.8-202611200836#split) jumps to the split verdict. This example shows an aarch64 64k kernel at `687.69.1` and a base kernel at `687.68.1`.
- [RPM changes](https://layered-rhcos.apps.artc2023.pc3z.p1.openshiftapps.com/builds/4.22-9.8-202611200836?compare=4.22-9.8-202611131014) opens a specific comparison. Select **Show RPM changes** and copy the address to share your own diff.

Direct browser visits to `/builds/<id>` render the styled page immediately.
The browser requests the cached verdict, image metadata and comparison
baselines in parallel. Each inventory and its Brew links appear as they arrive.
Link preview clients can still receive a cached verdict in the title, Open Graph
metadata and a non-JavaScript summary. Pinned scans skip cached previews.

## Compare a build

Open **Compare RPMs** in an expanded row or use the stable URL
`/builds/4.22-9.8-202611200836` to see both node and extensions RPMs. Links use
the latest scan by default. Existing links with an explicit `observed` parameter
work while that scan remains available on the server.

The collapsible **Build identity** table links to the `openshift/os` commit from the
`io.openshift.build.commit.id` image label. When commits differ, the page
lists each revision with its image roles and architectures. The node labels
also supply the base OS build and the configuration repository's reported
`vcs-ref`. This revision may be unavailable in the public repository.
For ART-managed images, the component, version and release identify the NVR
linked to ART Build History alongside both multi-arch manifests in the table.

The page shows both timestamped manifests and a collapsible section per
architecture. Each digest has an independent RPM request. Node packages come
from `/usr/share/openshift/base/meta.json` and extensions from
`/usr/share/rpm-ostree/extensions.json`. The page-wide filter searches both images across architectures.
Each table also has its own search field that narrows those results as you type.
If the extensions manifest is `{}`, the collector reads the repository's
primary RPM index under `/usr/share/rpm-ostree/extensions/repodata/` from the
same layer. The collector streams the layer once from Quay and verifies both
the manifest and layer digests. It retains only the JSON and primary index,
without unpacking RPM files. A missing or invalid
index in this case makes the inventory unavailable and the split check partial.
**Show RPM changes** compares against the previous build of the same RHEL
version by default when available. Otherwise the newest other build is selected. You can select any other build in that
OpenShift stream. Differences include additions, removals and EVR changes,
grouped by image, platform, package name and RPM architecture. Missing
inventories are skipped and listed. **Stream timeline** lists the entire
discovered history without triggering extractions for every row.

### Interpreting the checks

- The dashboard compares kernel, core and module EVRs across platforms,
  compares base with 64k on aarch64 and RT with base, and checks shared
  kernel RPMs between node and extensions. It flags different source commits,
  inconsistent tag labels and image creation times at least 30 minutes apart.
  A positive gap means extensions were built later.
- The build page warns when DTK and RHCOS kernels differ. Build-sync may
  replace the DTK with a matching build. The JSON API retains the kernel-only
  payload estimate for integrations.
- Assembly matches use platform digests in the group's revision of
  `releases.yml`. Nightly links use the latest 30 public x86_64 release-controller
  tags at most. The roles shown match the digests in the nightly's
  `release.txt`. **Basis** identifies the reference nightly named by an
  assembly, including its phase when still listed. Older manifests and phases
  can disappear. Nightly acceptance applies to that payload.
- DTK checks follow the group's `rhcos.require_consistency` settings and compare
  required development RPMs with a Konflux snapshot. A DTK can be pinned by
  assembly NVR or identified from a matching nightly. With no pin, the latest
  successful stream DTK completed by assembly basis time or RHCOS build time
  is labeled a candidate. A candidate mismatch alone cannot predict rejection.
  Follow the DTK NVR to its exact ART Build History record.
  Konflux reports the build-wide RPM set. With `oc` pointed at artc, run
  `make local-dtk` to copy the deployed ConfigMap snapshot locally, then
  restart `make run`. Repeat to refresh the copy. The newer of this copy and
  Redis is used. To override both, set
  `DTK_SNAPSHOT` to a gzipped JSON export of [scripts/dtk.sql](scripts/dtk.sql).
- Each kernel links to the exact RPM in Brew when available. **Not found**
  requires an explicit negative response to the NVRA lookup. An outage is
  **unknown**. A Brew record alone cannot verify repository publication.
  Some linked systems require corporate access.

## JSON API

For doozer, chai and other automation, use the JSON endpoints below.
The dashboard and API are accessible over HTTPS without signing in. When
discovery or inspection is pending, retry the same URL after the
`Retry-After` interval on HTTP 202 or 429. A partial response lists unavailable
checks separately. The following paths are relative to the dashboard root.

| GET path | Result |
| --- | --- |
| `/api/streams` | Layered groups and configuration failures |
| `/api/streams/4.22/builds` | Newest-first timeline and scan completeness |
| `/api/builds/4.22.9.8.202611200836-0` | Both images, kernels, checks and release evidence |
| `/api/builds/4.22-9.8-202611200836/summary` | Cached split preview only, or `{}` when unavailable |
| `/api/builds/4.22-9.8-202611200836?view=images` | Image metadata without RPM extraction |
| `/api/builds/4.22-9.8-202611200836?view=dtk` | Stream DTK candidate compared with node kernels only |
| `/api/builds/4.22-9.8-202611200836?view=splits` | Local kernel checks without external evidence |
| `/api/builds/4.22-9.8-202611200836?view=evidence` | DTK, Brew and release evidence without repeating split analysis |
| `/api/builds/4.22-9.8-202611200836?packages=1` | Report with full inventories |
| `/api/builds/4.22-9.8-202611200836?compare=4.22-9.8-202611131014` | RPM changes from the comparison build |

The full report includes `nightly_coverage.checked`, `total` and
`unavailable`. Each unavailable entry names the nightly, manifest URL and
failure reason. Transient network and selected HTTP failures get up to two
retries. A missing `release.txt` (HTTP 404) is skipped until the next lookup
after cache expiry.

To refresh discovery, POST to `/api/streams/4.22/refresh` once, then poll
the same path with GET while pending. An expired observation returns HTTP
409. Drop `observed` to request the latest scan.

## Run locally

Install uv, Make, the GitHub CLI (`gh`) with access to the repository, and
`oc` for node RPM extraction and image inspection. The registry pull configuration defaults to
`~/.docker/config.json`. Run from the project root.

```sh
make run
```

For public GitHub access with Git and no GitHub CLI, use `make run PUBLIC_BUILD_DATA=1`.
See [registry access](DEPLOYMENT.md#registry-access) for required Quay repositories.

Open [http://127.0.0.1:8000](http://127.0.0.1:8000). Press Ctrl+C to stop.
For local Git access instead of GitHub, set `BUILD_DATA` to a checkout
with `origin/openshift-*` remote-tracking refs. This mode requires Git
and reads the checkout without fetching or switching branches.

```sh
make run PORT=8080 BUILD_DATA=/path/to/ocp-build-data REGISTRY_CONFIG=/path/to/config.json
```

The dashboard checks numeric `openshift-<major>.<minor>` branches in parallel
and includes groups where `rhcos.layered_rhcos` is the YAML boolean `true`.
It refreshes the branch list every 15 minutes on demand and caches parsed
groups by commit. When a group uses another stream's floating tags, the page
links to that stream and keeps the two build histories separate.

Opening a stream checks its configured floating tags in Quay in parallel.
When a manifest digest matches a previously verified digest, its timestamped
label can be reused. Changed images require a fresh label lookup. If the
history already includes every resolved tag, the dashboard skips tag listing.
Otherwise it lists updates per affected RHEL version with a three-build
overlap, including intermediate publications and late image partners.
An absent index, inconsistent labels, or an incomplete incremental lookup
triggers full discovery. Manual Refresh and the scheduled job always scan the
full history to reconcile older changes. Polls and API calls can reuse the local
scan for five minutes. To start a fresh API lookup, send `fresh=1` on the
first request and omit it when polling. Pagination uses the same observation.
The [CronJob](openshift/refresh.yaml) queries Quay every 30 minutes and warms
the latest builds for each configured RHEL version in a separate pod.
Each repository uses sequential registry cursors. Visible rows render cached node
kernels and split verdicts immediately. Collapsed rows compare node kernels with the stream DTK candidate without downloading extensions.
Expanding a build starts the split check and caches its completed verdict
independently of DTK and Brew lookups. The dashboard runs up to
eight RPM extractions and four manifest lookups concurrently per process.
The bounded RPM queue accommodates all 24 inventories for three four-architecture
builds. The process caches 128 successful inventories by immutable pullspec.

Set `RHCOS_RPM_WORKERS` and `RHCOS_MANIFEST_WORKERS` before startup to tune
each pool independently (1–32). For example, on a bandwidth-limited machine run
`RHCOS_RPM_WORKERS=4 RHCOS_MANIFEST_WORKERS=2 make run`.

### Shared build cache

Set `REDIS_AUTH_TOKEN` or the ART helper's `REDIS_SERVER_PASSWORD` in the
environment before `make run` to enable the shared cache. The server password
takes precedence. The application uses the Redis host and port in
`artcommonlib.constants` and the TLS URL helper from `artcommonlib.redis`.
Leave both variables unset to work without Redis.

Redis browsers group the keys under `appdata:layered-rhcos:`, following
the same convention as `appdata:art-build-history:`. Each entry is an
independently readable JSON object stored as a Redis string with a 30-day
TTL (2,592,000 seconds) starting when it is written. Reads do not extend
its lifetime. After expiry the next cache miss collects the data again.

| Key suffix | Stored data |
| --- | --- |
| `v1:manifest:v2:<repository>:<timestamped-tag>` | Manifest list, platform digests and image metadata |
| `v1:inventory:<role>:<architecture>:<digest-pullspec>` | RPM rows with the original epoch and RPM architecture |
| `v1:brew:<NVRA>` | Confirmed Brew record for one kernel RPM, including its architecture |
| `v1:nightly:<tag>` | Published nightly image pins, excluding release phase |
| `v1:assemblies:<build>:<commit>:<digest-set-hash>` | Assembly matches for that build-data revision |
| `v1:dtk:<digest-pullspec>` | Driver Toolkit NVR |
| `v1:tags:<stream>` | Tag history grouped by repository |
| `v1:floating:<repository>:<tag>` | Last verified manifest digest and timestamped label |
| `v1:summary:v2:<dashboard-build-id>` | Split verdict and kernel description for link previews |

The first successful lookup populates the corresponding key. New processes
and users can reuse it without executing the matching `oc` command. Legacy empty
inventories are rechecked. Only a verified empty repository is cached as empty. Failed extractions are never written.
Corrupt entries are replaced after successful collection. If Redis becomes
unavailable, the worker falls back to the existing collector and bypasses
Redis for 30 seconds.

Each inventory can request kernel links with `brew=1` on its kernel or packages
endpoint. The history and comparison pages display links as individual inventories
finish. Only missing NVRAs are queried in Brew. Draft, missing and unknown
results are excluded from Redis.

The build page reuses each architecture's inventory across the RPM tables,
kernel checks and build comparisons. The dashboard selects the DTK again from
the latest available snapshot on each new lookup. DTK mismatches are excluded
from Redis summaries. Concurrent polls share the same in-flight lookup.

**Refresh** still discovers new tags. Live floating tag checks, release
phases and the payload prediction stay outside this shared cache. Published
timestamped tags are assumed immutable. A registry retag would require
invalidating the affected manifest and summary keys and refreshing the stream.

### Development and testing

`make venv` syncs the locked dependencies with Python 3.11 in `.venv-rhcos`
so other branches can keep their own `.venv`. The run, test and lint rules
do this automatically.

```sh
make test
make lint
```

## Deploy to OpenShift

The [deployment guide](DEPLOYMENT.md) covers registry access, the two
binary builds, public HTTPS and DTK refresh. With `oc` pointed at
the target cluster and the `layered-rhcos` project prepared, run `make deploy`.
Use `make publish` for code-only changes and `make rollout` for manifest changes.
Run `make sync-dtk` to refresh the optional Konflux snapshot from a workstation
with ART BigQuery access.

## Read-only probes

Activate the environment with `source .venv-rhcos/bin/activate` for these
examples. Image inspection also requires an `oc` client with `image info`
and `image extract`.

The loader reads `group.yml` at the exact commit of the requested branch.
The CLI uses GitHub by default. Set `BUILD_DATA` or pass `--build-data PATH`
before the subcommand to use a local checkout.

```sh
python -m rhcos_dashboard --stream 5.1 config
python -m rhcos_dashboard --stream 5.0 inspect --rhel 9.8 \
    --registry-config "$HOME/.docker/config.json" \
    --publication 5.0-9.8-202612161011
python -m rhcos_dashboard --stream 4.19 inspect --rhel 9.6 \
    --arch aarch64 --registry-config "$HOME/.docker/config.json"
```

Inspection requires a readable registry pull configuration. Omitting
`--publication` resolves the two floating tags independently. The JSON result
contains platform labels, immutable references, per-image timings, selected
architecture inventories and exact kernel NEVRAs. It reports source agreement
independently from publication agreement and leaves integration evidence unknown.
Partial and failed inspections exit nonzero. An empty extensions manifest triggers
the repository fallback. Missing or invalid fallback metadata yields no count.

## Discover historical publications

Discovery uses the [Registry V2 tag API](https://github.com/opencontainers/distribution-spec/blob/main/spec.md#listing-tags)
and defaults to `~/.docker/config.json`. Use `--registry-config PATH` to
select a different pull secret. The collector reads Docker `auths` entries
with an inline `auth` field. A configuration using only a credential helper
requires an exported pull secret. The most specific matching repository,
namespace or host entry supplies credentials for a pull-only Quay token.
No Quay management API token is needed.

```sh
python -m rhcos_dashboard --stream 5.0 discover
python -m rhcos_dashboard --stream 5.1 discover --registry-config "$HOME/.docker/config.json" --pages 2
```

Each scan starts at the stream prefix and requests up to 100 tags at a time.
Quay can sort legacy tags such as `419.96...` between layered `4.19-9.6-...`
tags. The collector ignores punctuation when checking the end of the stream
range and uses the exact timestamped tag grammar to select publications.
It keeps incomplete pairs and groups within a repository. Digest resolution
happens during inspection.

The per-repository limit is 100 pages or 240 seconds. When `next_cursor` is
present, pass its value to `--after` for the same stream to continue.
Only an uninterrupted scan through the full stream range is marked complete.
Separate CLI runs do not merge results. A partner can appear in a later window.

## Collection checks on 2026-12-23

Live Registry V2 discovery succeeded with the same pull configuration used
for image inspection. Both 5.0.7 publications were present. Pair counts
describe tag presence alone.

| Stream | Pages | Publications | Both tags present | Seconds |
| --- | ---: | ---: | ---: | ---: |
| 4.19 | 48 | 2,214 | 2,179 | 8.85 |
| 5.0 | 12 | 545 | 545 | 2.59 |
| 5.1 | 5 | 202 | 197 | 1.40 |

The following x86_64 samples used the registry pull configuration. Values in
each pair are node / extensions. Inspection time includes resolving the tag
and verifying the selected platform against the list digest. Layer sizes
come from the final layer descriptor. They do not measure network traffic.

| Observed publication | Inspection seconds | Final layer bytes | Extraction seconds | RPMs |
| --- | --- | --- | --- | --- |
| 4.19-9.6-202612230154 | 9.75 / 8.81 | 6671 / 1829 | 2.18 / 2.01 | 563 / 163 |
| 5.0-9.8-202612161011 | 9.23 / 8.27 | 6898 / 1704 | 1.41 / 1.47 | 591 / 148 |
| 5.0-10.2-202612141623 | 8.64 / 9.48 | 5932 / 2469 | 1.44 / 1.99 | 517 / 209 |
| 5.1-9.8-202612222223 | 9.97 / 8.98 | 9317 / 825812622 | 2.04 / 83.99 | 591 / 0 |

The 5.1 ART-managed extensions image yielded a valid empty object even though
its last layer was about 826 MB. Keep extraction off the HTTP request path.
Node extraction attempts time out after 120, 240 and 360 seconds respectively.
For extensions those limits apply to stalled reads, with a 12-minute total
deadline across all attempts. Each attempt uses a fresh directory.
The browser polls for up to 15 minutes to accommodate these attempts. Use a bounded
`TMPDIR` for live probes. The collector removes each temporary directory and
limits metadata reads to 16 MiB. It does not enforce a filesystem quota.

The locked ART image-info wrapper makes up to three attempts with ten seconds
between attempts. Each lookup gets a 60-second deadline including retries.
The collector runs at most two simultaneous operations on a single flavor
with a five-minute deadline. The offline tests use a sleeping substitute for
`oc` to verify cancellation through both ART wrapper paths. The moving-tag
test changes the command result within one Python process.

[Group fixtures](tests/fixtures/groups.json) retain only the relevant
configuration fields and source revisions. The [5.0.7 fixture](tests/fixtures/5.0.7.json)
pairs the assembly pins with selected fields from live image info for both
timestamped publications. All 16 platform digests matched. The x86_64 pins
use `ocp-v5.0-art-dev` while the observed tags use `ocp-v4.0-art-dev`. Keep
repository provenance when comparing digests. The #1049-style regression
changes a commit in memory to simulate a mismatched pair.
