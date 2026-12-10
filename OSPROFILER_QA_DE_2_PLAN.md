# Keystone OSProfiler game plan: qa-de-2

## Goal and scope

Trace a project-filtered effective role-assignment request in `qa-de-2`, without
`include_names`, and distinguish group/inheritance expansion from implied-role
processing. Use OSProfiler with a dedicated, ephemeral Redis collector. The
recommended project is `ccadmin/cloud_admin`, ID
`a933108bd1f2406e979489ce9a58b46b`; avoid the unfiltered effective listing.

This runbook describes future operator actions. No image has been built, no
credentials have been retrieved, and no cluster changes have been applied.
Local values now enable profiling and the Redis dependency init container.
The existing image can be used for request/SQL traces; no Redis image rebuild is
required. Optional assignment-phase spans still require an instrumented image.
The experiment is deployed from the local checkouts, not through CD.

Keep all temporary Helm value overrides in
`../secrets/qa-de-2/values/keystone.yaml`. Do not enable profiling in regional
OpenStack globals or change another region. Pause the applicable Keystone
`qa-de-2` CD job/pipeline before deploying local changes. Keep CD paused throughout
profiling. After finishing, or when rolling back, reactivate **and explicitly run
CD** to install the master chart and master values. No Git changes need to be
committed, pushed, published as a chart, or merged for the local deployment.
Only an optional image containing new trace spans needs to be built and pushed.

The script currently present next to the checkouts is `../deploy-helm` (rather
than a file named `deploy-helmchart`). It builds dependencies from the local
`helm-charts` checkout, shows a server-side diff with Secrets suppressed, asks
for confirmation, and upgrades using the local `secrets` checkout. It does not
pause/resume CD or wait for deployment readiness itself.

Do not invoke ad-hoc database migrations/bootstrap, change LDAP memberships or
role grants, flush shared caches, alter TLS state, or install packages into live
pods. The chart can run its normal bootstrap jobs during an upgrade; preserve
their existing inputs and inspect their diff rather than changing them for this
experiment.

| State | CD | Deployment source |
| --- | --- | --- |
| Normal operation | Active | Master chart and master values |
| Staging / profiling | Paused, with no in-flight deploy | Local chart and `qa-de-2` values via `../deploy-helm` |
| Rollback / experiment complete | Reactivated and explicitly triggered | Master chart and master values via CD |

## Findings and prepared changes

Inspection on 2026-12-01 found:

| Item | Finding |
| --- | --- |
| Kubernetes context / namespace / release | `qa-de-2` / `monsoon3` / `keystone` |
| API deployment | `keystone-api`, two replicas, eight single-threaded WSGI workers per pod |
| Inspected image | `keppel.eu-de-1.cloud.sap/ccloud/loci-keystone:epoxy-20261127101325` |
| Installed profiler | OSProfiler 4.4.0; Redis and OTLP Python dependencies absent in the image |
| Init installation prerequisites | Inspected API Python 3.12.3 and pip 26.3; PyPI metadata and wheel host reachable |
| Existing collector | No matching Jaeger collector; inspected OTel collectors have no traces pipeline |
| Request timeouts | Apache and ingress: 300 seconds |
| HMAC key | Existing Vault reference in `qa-de-2/values/openstack-globals.yaml` |

Recheck these facts before deployment: live image tags and master values can move.
The checked-out regional image tag already differs from the inspected deployment.

Prepared repository changes:

- Keystone chart version `0.16.3`: reject enabled profiling with no collector or
  with `jaeger://`, and require a configured HMAC key. The OSProfiler Jaeger
  driver in the inspected image explicitly raises an unsupported-driver error.
- Chart CI values exercise Redis profiling; `ci/test_osprofiler.py` covers
  rendering, staged/disabled modes, external OTLP, and invalid configurations.
- Regional Keystone values enable Redis-backed profiling and SQL tracing only
  for Keystone. The existing HMAC reference and `api.imageTag` are unchanged.
- `osprofiler-redis-dependency` installs the hash-pinned Redis 6.4.0 wheel into
  `/opt/osprofiler-deps` in an `emptyDir`. The API mounts it read-only, and
  mod_wsgi's daemon `python-path` includes it. System site-packages and the
  container image are not modified.

The init container uses the same image and Python environment as the API, with
pip writing only into the shared volume. It blocks API startup if download,
hash verification, or Redis import fails. Passing chart validation does **not**
prove the exact selected image or package network access will work at rollout.

## 1. Preflight and rollback baseline

- [ ] Agree on the test window, owner, CD operator, and rollback operator.
- [ ] Record the exact master chart/values revisions to use for rollback.
- [ ] Keep activation overrides local, optionally on an experiment branch; do not
      merge them into master. CD cannot undo profiling if master itself enables it.
- [ ] Pause the applicable Keystone `qa-de-2` CD job/pipeline and wait for any
      in-flight deployment to finish. Verify the paused state before invoking
      the local deployer. Do not pause unrelated regions/services unnecessarily.
- [ ] Confirm you can reactivate and manually trigger that CD job/pipeline, and
      that it will use master rather than an experiment branch/pinned test image.
- [ ] Check that the original API deployment is healthy and record its image
      digest, replicas, and current release revision.
- [ ] Record whether any `keystone-osprofiler-redis*` objects already exist.
      Never remove pre-existing objects during experiment cleanup.
- [ ] Confirm authorized access to the existing HMAC key, Redis credential
      Secret, pod inspection, and pod port-forwarding.

Create a private local evidence directory; these backups may contain sensitive
configuration. Do not commit them to any repository:

```bash
umask 077
RUN_DIR="/private/tmp/opencode/keystone-osprofiler-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$RUN_DIR"

kubectl --context qa-de-2 -n monsoon3 get deployment keystone-api -o json \
  > "$RUN_DIR/api-before.json"
kubectl --context qa-de-2 -n monsoon3 get pods -l name=keystone-api -o json \
  > "$RUN_DIR/pods-before.json"
helm --kube-context qa-de-2 -n monsoon3 history keystone -o json \
  > "$RUN_DIR/helm-history-before.json"
helm --kube-context qa-de-2 -n monsoon3 get values keystone -o yaml \
  > "$RUN_DIR/helm-values-before.yaml"
kubectl --context qa-de-2 -n monsoon3 get \
  deployment,service,secret,serviceaccount,role,rolebinding,pvc -o name \
  > "$RUN_DIR/resources-before.txt"
```

Also record Git revisions and image build provenance, without overwriting or
discarding unrelated working-tree changes.

## 2. Validate init installation; optionally add useful trace spans

- [ ] Verify the selected API image provides `/var/lib/openstack/bin/python` and
      pip. Redis 6.4.0 has no mandatory extra dependencies on the inspected
      Python 3.12.3. If changing to an older Python, recheck compatibility before
      using the init installer's `--no-deps` mode.
- [ ] Confirm API-pod network access to `pypi.org` and `files.pythonhosted.org`.
      A compatible internal index can be selected with
      `osprofiler.redis.dependency.index_url`; do not put index credentials into Git.
- [ ] Keep the package version and wheel SHA256 pinned together. Installation
      uses `--only-binary=:all:` and `--require-hashes`, followed by an import check.
- [ ] Keep dependency installation in the init container's `emptyDir`, not in
      the running API's system packages. The init container has a read-only root
      filesystem and its temporary directory is also inside the volume.

Each new API pod downloads/installs the package once before starting Apache.
An API-container restart in the same pod retains the volume; recreating the pod
runs the init installation again. A network/index failure can therefore block a
future rollout even if an earlier one succeeded. Inspect init logs and restore
master through CD rather than manually installing into a live API container.

For basic request/SQL tracing, no custom image build is needed. If assignment-phase
detail is needed, select a release-compatible upstream image and build a separate
instrumented tag; do not overwrite a production tag. `tools/build_test_image.py`
can reinstall the modified Keystone source while preserving dependencies; the
Redis client will still be supplied by the API pod's init container.

For actual phase-level diagnosis, add coarse OSProfiler spans to the test source:

1. The group/inheritance expansion loop in `_list_effective_role_assignments`.
2. `add_implied_roles`.
3. Optionally domain-role stripping and response formatting/validation.

Use static span names, for example `keystone.assignment.expand_indirect` and
`keystone.assignment.add_implied_roles`. For function decorators use
`hide_args=True, hide_result=True`; do not export assignment dictionaries,
member IDs, tokens, credentials, or entire responses. Keep instrumentation
inactive for requests without a valid OSProfiler context.

Do not emit one span per expanded assignment or per LDAP user lookup. Tens of
thousands of spans would add substantial collector traffic. Optional aggregate
counts can report the number of grants, membership lookups, and output refs.

OSProfiler alone does not automatically capture every Python function or identify
the expensive list-membership expression inside `add_implied_roles`. Keep
cProfile/sampling profiling as a separate deep-diagnosis option.

For a before/after cache comparison, build two images with identical tracing and
dependencies, differing only in the cache implementation. Do not accidentally
include other working-tree changes in the baseline image.

## 3. Validate the chart and local regional values

From the Keystone repository:

```bash
python3 ../helm-charts/openstack/keystone/ci/test_osprofiler.py
helm lint ../helm-charts/openstack/keystone \
  -f ../helm-charts/openstack/keystone/ci/test-values.yaml
```

The actual local deployer reads these files in order:

1. `../secrets/global/values/db-backup-v2.yaml`
2. `../secrets/global/values/keystone.yaml`
3. `../secrets/qa-de-2/values/globals.yaml`
4. `../secrets/qa-de-2/values/openstack-globals.yaml`
5. `../secrets/qa-de-2/values/keystone.yaml`

It uses `--reuse-values` for **both the diff and the upgrade**. Existing installed
release values are retained, and the local files above override them. This
preserves `keystoneBootstrap`, `ldapDefaults`, `ldapProfiles`, and regional LDAP
inputs that the deployer does not read separately from the domain-seed files.
There is no need to load the legacy regional `*vault(...)` expressions into Helm
for this experiment.

This deliberately makes the local deployment depend on the installed release's
values. Keep the preflight snapshot and review the server-side diff before
confirming. `--reuse-values` also means new chart defaults are not automatically
adopted; set any required new profiling values explicitly in the regional file.
The script suppresses Secret contents in its diff, so compare bootstrap/LDAP
configuration separately if a Secret changes unexpectedly. Treat rendered Secrets
as sensitive; do not paste full output into tickets or chat.

Prepared settings in `qa-de-2/values/keystone.yaml`:

```yaml
global:
  osprofiler:
    trace_sqlalchemy: true

osprofiler:
  enabled: true
  redis:
    enabled: true
    dependency:
      enabled: true
      version: "6.4.0"
      sha256: f0544fa9604264e9464cdf4814e7d4830f74b165d52f2a330a760a88dd248b7f
      index_url: https://pypi.org/simple
```

The dedicated subchart has persistence disabled by default. It creates the
Redis/Valkey service and deployment, exporter, monitoring rule, and credential
generation RBAC. Its init container creates
`keystone-osprofiler-redis-user-default` with a Deployment owner reference.

The API uses that Secret through `OSPROFILER_REDIS_PASSWORD` and
`OS_PROFILER__CONNECTION_STRING`. The environment override supplies Redis
authentication; the passwordless URL in `secrets.conf` is not the effective API
connection string. Do not manually edit that mounted configuration.

- [ ] Confirm the diff contains only intended profiling changes.
- [ ] Confirm reused bootstrap/LDAP inputs remain intact and inspect any
      unexpected bootstrap Secret change separately from the suppressed diff.
- [ ] Confirm the expected Secret name and authenticated environment override.
- [ ] Confirm the dependency init container uses the same image as the API,
      the shared volume is read-only in the API, and mod_wsgi has
      `python-path=/opt/osprofiler-deps`.
- [ ] Confirm no PVC, legacy Jaeger sidecar, TLS change, or migration is added.
- [ ] Confirm Redis memory limits are appropriate for the planned trace volume.

## 4. Deploy and verify from the local checkouts

Keep CD paused for all the steps in this section. Do not publish/merge the
experiment to make it deployable; the script uses the working-tree files directly.

1. Resolve the readiness gates in sections 2 and 3. Verify the current Kubernetes
   context is exactly `qa-de-2`, then invoke the local deployer with the prepared
   regional values. Review the target and diff before answering `y`. The Redis
   collector, dependency init installation, and profiling are enabled together.
   Review `api.imageTag`: do not accidentally change the baseline image. Change
   it only if intentionally deploying an instrumented image.
2. Wait for `keystone-osprofiler-redis` and the API deployment to become healthy.
   Record the Redis Deployment UID and generated Secret owner reference.
3. Confirm the `osprofiler-redis-dependency` init container succeeded in both API
   pods. Verify Redis import and the mod_wsgi Python path before running a trace.
4. Wait for both API replicas to be on the intended image and ready. Check
   profiler startup, Redis authentication/connectivity, and ordinary API health.

If a collector-only staging deployment is preferred, temporarily set
`osprofiler.enabled: false`, deploy, and then restore it to `true` and deploy
again. The init installation may remain enabled during staging. This is optional,
not a requirement to build another image.

```bash
# MUST print qa-de-2. --region selects values; it does NOT switch the cluster.
kubectl config current-context

# From the Keystone checkout; review the diff and explicitly confirm the upgrade.
../deploy-helm keystone --region qa-de-2 --namespace monsoon3
```

The script pins the current context for both diff and upgrade. Nevertheless,
`--region qa-de-2` alone does not protect against starting in the wrong context.
Do not pipe `yes` into the confirmation. A successful script exit does not imply
all pods are ready; explicitly verify the rollout after each invocation:

```bash
kubectl --context qa-de-2 -n monsoon3 rollout status \
  deployment/keystone-osprofiler-redis --timeout=5m
kubectl --context qa-de-2 -n monsoon3 rollout status \
  deployment/keystone-api --timeout=5m
kubectl --context qa-de-2 -n monsoon3 get pods -l name=keystone-api
kubectl --context qa-de-2 -n monsoon3 get deployment keystone-osprofiler-redis \
  -o jsonpath='{.metadata.uid}'
kubectl --context qa-de-2 -n monsoon3 get secret keystone-osprofiler-redis-user-default \
  -o jsonpath='{.metadata.ownerReferences}'
```

Use read-only pod inspection to confirm effective profiler configuration without
printing HMAC keys or Redis passwords. There are no native Kubernetes
NetworkPolicies in `monsoon3` at inspection time, but still verify API-to-Redis
connectivity on TCP 6379. Keep the collector internal; do not create an ingress.

For a Redis import smoke check, explicitly set the path in the exec process:

```bash
kubectl --context qa-de-2 -n monsoon3 exec deployment/keystone-api \
  -c keystone-api -- env PYTHONPATH=/opt/osprofiler-deps \
  /var/lib/openstack/bin/python -B -c \
  'import redis; print(redis.__version__)'
```

The actual API gets its path from `WSGIDaemonProcess`, not from the exec shell.
Check `/etc/apache2/conf-enabled/wsgi-keystone.conf` and the init-container logs
for each API pod. Do not assume a plain Python exec inherits mod_wsgi settings.

Abort and roll back if workers fail to initialize, health degrades, Redis
authentication fails, or the collector runs out of memory. Do not repeatedly
retry an expensive request against an unhealthy deployment.

## 5. Run and export the trace

### Verified request filter

Read-only OpenStack CLI queries through `scidive` on 2026-12-01 found:

| Project filter | Effective assignments | Distinct users | Distinct roles | End-to-end CLI time |
| --- | --- | --- | --- | --- |
| `ccadmin/cloud_admin` (`a933108bd1f2406e979489ce9a58b46b`) | 2,122 | 79 | 46 | 17.34 s |
| `monsoon3/cc-demo` (`1203ed96bbff4a9e8bf55b52843682d9`) | 2,277 | 74 | 39 | 27.15 s |

These are single, unprofiled CLI measurements, including authentication, resource
lookups and output formatting; they are not isolated server or CPU timings. Cache
state can change them. Neither benchmark used `--names`, a user filter, or a role
filter. The unfiltered effective request was not run.

Prefer `cloud_admin`: it retains 122 relevant grants (69 direct project grants
plus 53 domain-inherited grants), including 70 group grants across six groups.
This leaves 64 potential repeated membership lookups for the cache to eliminate
within that effective calculation; these are inferred opportunities, not measured
backend call counts. It also retains transitive role implications such as
`admin -> manager -> member -> reader`, verified against the inference rules and
roles present in the response.

Both projects are directly under their domains. This filter tests domain-to-project
inheritance, but does not test expansion over multiple projects or a deep project
subtree. That is a deliberate reduction in output size, not a bypass of group
membership or implied-role processing. Use a separate subtree test if that path
is specifically under investigation.

Do not substitute `--user`/`--auth-user`: the effective-assignment implementation
can avoid enumerating group members when a user is specified. A `--domain` filter
would exclude inherited project assignments and change the test substantially.

The user's `os` function in the Nix configuration runs
`scidive -- openstack "$@"`; use that wrapper for the profiling request as well.

### Execute and retrieve

- [ ] Use the intended cloud, authorization scope, and identical request filters.
      Prefer existing token authentication if isolating the role-assignment
      request; otherwise the CLI trace can include authentication and lookups.
- [ ] Retrieve the existing HMAC through the normal authorized Vault workflow.
      Do not change or rotate the shared key for this experiment.
- [ ] Avoid shell tracing, shared terminals, credential-bearing screenshots, and
      command logging. Profile only a small, agreed number of requests.
- [ ] Keep client timeouts above expected request duration. A client timeout does
      not override Apache/ingress's 300-second timeouts. Do not change shared
      timeout settings without separately recording their rollback.

```bash
# Retrieve OSPROFILER_HMAC_KEY from vault
set +x
export OSPROFILER_HMAC_KEY="$(
  kubectl --context qa-de-2 -n monsoon3 \
    exec deployment/keystone-api -c keystone-api -- \
    /var/lib/openstack/bin/python -B -c '
import configparser
c = configparser.RawConfigParser(strict=False)
c.read("/etc/keystone/keystone.conf.d/secrets.conf")
print(c.get("profiler", "hmac_keys").split(",")[0].strip())
'
)"
```

```bash
# Normal OpenStack authentication/cloud configuration must already be selected.
scidive -- openstack --os-profile "$OSPROFILER_HMAC_KEY" \
  role assignment list --effective \
  --project a933108bd1f2406e979489ce9a58b46b
```

Do not add `--names`. Record the trace ID, query parameters, image digest, response
count, request latency, and whether the computed-assignment/backend caches were
warm. Repeated requests may return cached results and skip expansion spans;
do not interpret that as a faster algorithm or flush shared caches to force a
measurement. Schedule a controlled cold-path test if necessary.

Port-forward in a separate terminal. The deployed Redis chart gives its server
and exporter pods the same `app` label. Forwarding the Service can select the
exporter and fail because it has no named `redis` port. Select the ready Redis
server pod by container name instead; a Deployment forward can have the same
ambiguous-selector problem.

```bash
REDIS_POD="$(
  kubectl --context qa-de-2 -n monsoon3 get pods \
    -l app=keystone-osprofiler-redis -o json |
  python3 -c '
import json, sys
pods = [p for p in json.load(sys.stdin)["items"]
        if not p["metadata"].get("deletionTimestamp")
        and any(c["name"] == "keystone-osprofiler-redis" and c.get("ready")
                for c in p.get("status", {}).get("containerStatuses", []))]
if len(pods) != 1:
    raise SystemExit("Expected one ready Redis server pod; inspect the pods first")
print(pods[0]["metadata"]["name"])
'
)"
kubectl --context qa-de-2 -n monsoon3 port-forward \
  "pod/$REDIS_POD" 16379:6379
```

Retrieve the Redis password from `keystone-osprofiler-redis-user-default` through
your authorized workflow. Construct `LOCAL_REDIS_CONNECTION_STRING` with the
password URL-encoded and host `127.0.0.1:16379`.

```bash
set +x
export LOCAL_REDIS_CONNECTION_STRING="$(
  kubectl --context qa-de-2 -n monsoon3 \
    get secret keystone-osprofiler-redis-user-default \
    -o jsonpath='{.data.password}' |
  python3 -c '
import base64, sys
from urllib.parse import quote
password = base64.b64decode(sys.stdin.read()).decode()
if not password:
    raise SystemExit("Redis password missing")
print("redis://:" + quote(password, safe="") + "@127.0.0.1:16379/0")
'
)"
```

Use the already-installed `uv` to run OSProfiler 4.4.0 with Redis 6.4.0 in an
isolated, cached tool environment. A global `osprofiler` executable, pip install,
or virtualenv activation is not required. The first invocation downloads the
packages; subsequent invocations reuse the cached environment.

```bash
uv tool run --python python3 --from osprofiler==4.4.0 --with redis==6.4.0 \
  osprofiler trace show "$TRACE_ID" \
  --connection-string "$LOCAL_REDIS_CONNECTION_STRING" \
  --html --out "$RUN_DIR/keystone-trace.html"
uv tool run --python python3 --from osprofiler==4.4.0 --with redis==6.4.0 \
  osprofiler trace show "$TRACE_ID" \
  --connection-string "$LOCAL_REDIS_CONNECTION_STRING" \
  --json --out "$RUN_DIR/keystone-trace.json"
```

Check that the requested phase spans appear, SQL timings are plausible, and the
trace is complete. SQL spans contain statements/parameters: exported reports
remain sensitive even when assignment arguments/results are hidden.

## 6. Rollback / finish: reactivate and run CD

1. Stop initiating profiled requests. If safe, export desired reports before
   removing Redis. For an urgent incident, prioritize restoring API health over
   retaining diagnostic data.
2. Stop local deployment activity. Verify the CD target is the approved **master
   chart plus complete master values**, with both `osprofiler.enabled` and
   `osprofiler.redis.enabled` disabled and the intended stable image selected.
3. Reactivate the paused Keystone `qa-de-2` CD job/pipeline and **explicitly trigger
   its deployment job**. Unpausing alone is not proof that a new deployment will
   run. Wait for that build to succeed; investigate and retry the normal CD
   deployment if it fails. CD is the normal rollback mechanism for the local
   Helm/image/value changes; do not reinstall the local experimental checkouts.
4. Wait for both API replicas to be healthy on the rollback image. Verify
   profiler configuration/Redis environment variables are absent or disabled,
   ordinary authentication works, and the unprofiled target request succeeds.
5. Check that Helm removed the collector Deployment/Service, exporter,
   ServiceAccount/Role/RoleBinding, and monitoring rule.

The API image/configuration, temporary values, and chart-managed Redis resources
are CD-reversible. Ephemeral Redis data disappears when its pod/volume is removed;
export before rollback if retaining it is necessary.

The init container, API dependency mount, and mod_wsgi Python-path setting are
also CD-reversible. Replacing the experimental API pods removes their `emptyDir`
dependency files. No system packages were changed, so there is no manual pip
uninstall or image repair to perform.

You do not have to discard or reset local working-tree changes to restore the
cluster: CD consumes its master sources, independently of these local checkouts.
Keep the local experiment for analysis if useful, but do not run `../deploy-helm`
with those overrides again after CD has resumed. Verify CD remains active after
the successful restoration build.

If CD is unavailable, use the agreed deployment recovery procedure with a reviewed
known-good Helm revision/values snapshot. Do not improvise in-pod pip installs or
patch live credentials. A manual Helm rollback can be overwritten by CD: reconcile
the desired master state as soon as CD is available again.

## 7. Rollback: residual state and actions outside CD

| Item | What CD does not guarantee | Required cleanup |
| --- | --- | --- |
| Generated Redis password Secret | It is not a Helm-rendered Secret. Normally Kubernetes garbage-collects it via the Redis Deployment owner reference. | Verify deletion; remove only an experiment-owned orphan after checking recorded ownership. |
| Registry test/base tags | Rolling back the deployment does not remove pushed images. | Delete only experiment-specific tags through the registry's approved workflow; allow normal registry GC to handle unreferenced blobs. |
| Local reports, backups, credentials and port-forward | CD cannot clean up the operator's machine. | Stop the foreground port-forward, unset credentials, and retain/delete protected files under the agreed retention policy. |
| Helm release history and application/audit logs | Earlier manifests and logged requests can remain after rollback. | Apply normal retention/access controls. Do not purge release Secrets or audit logs wholesale. Escalate accidental credential exposure. |
| Local working-tree changes / experiment branch | Running master CD neither resets the local checkouts nor prevents another local deployment or a later activation merge. | Keep/archive the experiment if needed, do not redeploy it after CD resumes, and keep activation overrides off master. Never reset unrelated work. |
| Optional manual resources | Ad-hoc collectors, PVCs, timeout patches or new Vault keys are not covered by the master release. | None are needed by this plan. If introduced, record exact names/ownership and an approved inverse operation before proceeding. |

Generated Secret cleanup is a **conditional fallback**, not a routine deletion:

```bash
# First confirm the experiment's Redis Deployment is gone.
kubectl --context qa-de-2 -n monsoon3 get deployment keystone-osprofiler-redis \
  --ignore-not-found
kubectl --context qa-de-2 -n monsoon3 get secret keystone-osprofiler-redis-user-default \
  --ignore-not-found -o jsonpath='{.metadata.ownerReferences}'

# ONLY if absent before the experiment and owned by the recorded Redis UID:
kubectl --context qa-de-2 -n monsoon3 delete secret \
  keystone-osprofiler-redis-user-default --ignore-not-found
```

Never delete the Secret while any API pod still uses its Redis connection, or
delete a pre-existing/reused Secret on name alone. Wait for normal garbage
collection before treating it as orphaned. No PVC is expected; investigate an
unexpected PVC rather than deleting it blindly.

Local credential cleanup after stopping the port-forward with Ctrl-C:

```bash
unset OSPROFILER_HMAC_KEY REDIS_PASSWORD LOCAL_REDIS_CONNECTION_STRING TRACE_ID
```

Do not delete/rotate the pre-existing Vault HMAC key, Fernet keys, credential keys,
MariaDB resources, or shared memcached. If a shared HMAC is exposed, coordinate
key rotation across its consumers as a separate security incident; master CD
alone cannot undo that exposure.

## Completion criteria

- [ ] At least one complete trace identifies expansion and implied-role phases,
      or a documented coverage limitation explains why not.
- [ ] Reports record image/configuration provenance and are stored securely.
- [ ] CD was reactivated and explicitly triggered; its master deployment succeeded
      and both API replicas are healthy.
- [ ] No experiment collector, orphan credential, unexpected PVC, or manual
      timeout/ingress change remains.
- [ ] Experiment image tags and local artifacts are cleaned up or explicitly
      assigned a retention owner/date.
- [ ] No temporary activation override is left on the master CD path.
