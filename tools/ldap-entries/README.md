# LDAP role-assignment performance fixture

`tools/seed_ldap_role_assignments.py` generates LDIF and seeds an already-running
LDAP server and Keystone API. It reproduces the overlapping-group workload for
`GET /v3/role_assignments?effective`; it does not implement the performance fixes
or promise the same timing as qa-de-1.

## Run with devenv

With the LDAP-profile services and Keystone API already running, enter a second
shell using the same profile:

```sh
devenv --profile ldap shell
.tox/venv/bin/python tools/seed_ldap_role_assignments.py
```

The script uses python-ldap, keystoneauth1 and python-keystoneclient from the
existing tox environment. It does not require the optional `openstack` CLI.

**Use the prepared interpreter directly while the API is running, not
`keystone-python`.** The `start` wrapper temporarily adds `uwsgi` to tox's
`venv` dependencies; `debugger` adds `debugpy` too. `keystone-python` invokes
tox without those additions, which can recreate `.tox/venv` underneath the
running server. The direct interpreter does not install/remove dependencies
and inherits the shell's `OS_*` and LDAP environment variables. Prepare or
update the tox environment only while the API is stopped.

Defaults match `devenv.nix`:

| Setting | Default |
| --- | --- |
| LDAP URI | `ldap://127.0.0.1:3389` (`LDAPURI`) |
| LDAP bind DN | `cn=Directory Manager` (`LDAPBINDDN`) |
| LDAP bind password | `keystone` (`LDAP_PASSWORD` overrides it) |
| LDAP suffix | `dc=example,dc=com` (`LDAPBASE`) |
| User search base / ID / name | `ou=Users,<suffix>` / `uid` / `uid` |
| Group search base / ID / name / membership | `ou=Groups,<suffix>` / `cn` / `cn` / `member` |
| Keystone API | `http://localhost:8000/v3` (`OS_AUTH_URL`) |
| Keystone administrator | SQL `admin` / `s3cr3t`, project `admin`, domains `default` |
| LDAP identity domain | `LDAP` |

Authentication respects `OS_USERNAME`, `OS_PASSWORD`, `OS_USER_DOMAIN_ID` or
`OS_USER_DOMAIN_NAME`, `OS_PROJECT_ID` or `OS_PROJECT_NAME`, and
`OS_PROJECT_DOMAIN_ID` or `OS_PROJECT_DOMAIN_NAME`. `OS_SYSTEM_SCOPE` selects
system-scoped password authentication. `OS_TOKEN` can supply an existing token,
and `OS_CACERT` can specify an HTTPS CA certificate.

Use `--ldap-uri`, `--bind-dn` and `--base-dn` for command-line connection
overrides. No tox environment overrides are needed for the direct interpreter.

The directory suffix must exist. The script creates/reuses the `Users` and
`Groups` OUs and the Keystone domain, but the API must already be configured to
use LDAP for that domain. It does not reconfigure the backend. Missing account
lock attributes use the LDAP profile's `nsAccountLock=False` default, so fixture
users are enabled. New users have the publicly known password `ldap-repro`,
overridable through `LDAP_REPRO_USER_PASSWORD`.

## Fixture shape

The default prefix is `ldap-perf`. The script creates:

- **200 users**, `ldap-perf-user-0001` through `ldap-perf-user-0200`.
- **106 groups**, each containing a rotating selection of **168 users**.
  There are **17,808 memberships**, close to the observed 17,752 member lookups
  across 106 groups. The same user occurs in many groups.
- **One project** in the `LDAP` domain, `ldap-perf-project-0001`.
- Global roles **admin, member, reader**, reusing existing definitions.
- **318 direct group/project role grants**: each group gets all three roles on
  the project. This deliberately makes the same group appear in multiple grants.
- **53,424 member expansions before implied roles**. Bootstrap role implication
  rules can further increase the effective response. Counts are workload sizes,
  not predicted LDAP query counts; existing caches affect actual round-trips.

Use one role for a workload closer to the reported 106 group expansions:

```sh
.tox/venv/bin/python tools/seed_ldap_role_assignments.py \
  --prefix ldap-single --roles reader --measure
```

For a small fixture or a larger payload:

```sh
.tox/venv/bin/python tools/seed_ldap_role_assignments.py \
  --prefix ldap-smoke --users 5 --groups 3 --members-per-group 4 --measure

.tox/venv/bin/python tools/seed_ldap_role_assignments.py \
  --prefix ldap-large --projects 3 --measure
```

Use a clean development instance for isolated comparisons. Different prefixes
coexist and their grants all contribute to an unfiltered effective request.
Do not reuse a prefix with changed user/group membership sizes: conflicting
entries fail rather than being overwritten. Increasing roles/projects adds
grants; reducing them does **not** remove earlier grants.

## Generated LDAP files

Generate files without connecting to either service (only standard-library
Python is needed):

```sh
python3 tools/seed_ldap_role_assignments.py --generate-only
```

The files appear under `tools/ldap-entries/generated/ldap-perf/`:

- `ous.ldif`: organizational units, imported first.
- `users.ldif`: `inetOrgPerson` users, imported second.
- `groups.ldif`: `groupOfNames` groups with member DNs, imported last.
- `projects.json`: project IDs, written after successful live seeding only.

These files are intentionally gitignored. LDIF files include development user
passwords and are written with mode `0600`. The generated directory is derived
data and can be regenerated; `--output-dir` changes its parent directory.

The script imports those same LDIF files when seeding. On reruns, existing LDAP
entries must match the requested fixture, except that existing passwords are
left untouched (directory servers hash them). Other directory entries are never
deleted. Existing Keystone objects are reused; the script reads direct grants
once per project and skips those already present. Missing grant PUTs are
idempotent. Roles
are global definitions, but grants are project-scoped, not system-wide admin
grants. Use only disposable development services. Non-loopback URLs require
`--allow-remote`; use LDAPS or `--starttls` and HTTPS for remote connections.

## Measure and profile

```sh
.tox/venv/bin/python tools/seed_ldap_role_assignments.py --measure --timeout 600
```

`--measure` times one **unfiltered** `GET /v3/role_assignments?effective`, then
prints elapsed time, effective assignment count and response bytes. It does
not print the token or the full response. A timeout is not a rollback: seeding
may already have completed. Rerun with the same arguments to retry safely.

For server-side call counts, enable your profiler before this request. Compare
the same dataset with and without the LDAP query improvements. Warm and cold
cache results can differ; keep logging settings consistent between runs.

### Per-request Python profiles

Python's `cProfile` and Werkzeug's `ProfilerMiddleware` are already available;
no extra dependency or Python upgrade is required. The newer Python 3.15 name
`profiling.tracing` refers to the same profiler.

Stop the API (not the LDAP/database services), re-enter the LDAP-profile shell
to load the new launcher, and start it with:

```sh
devenv --profile ldap shell
profiler --http-timeout 600 --socket-timeout 600
```

This opt-in launcher wraps the fully initialized Keystone WSGI application.
**Every request is profiled**, including authentication and error responses;
there is no request filter. Normal `start` and `debugger` are unchanged.
Each completed request writes a separate `.prof` file under
`.devenv/state/keystone/profiles/`, without printing statistics to the console.
Filenames contain the method, sanitized path, duration, worker PID, and a unique
ID; query strings and authentication headers are not included. The output
directory is created with private permissions. Keep profile artifacts private
and only load profiles from trusted sources.

To separate before/after runs, override the output directory:

```sh
KEYSTONE_PROFILE_DIR="$PWD/.devenv/state/keystone/profiles/before" \
  profiler --http-timeout 600 --socket-timeout 600
```

While the server is running, use the prepared interpreter directly for Python
commands, not `keystone-python` or another tox invocation.

#### Open a profile in a browser

Re-enter the devenv shell after updating `devenv.nix`, then run:

```sh
profile-view ~/Downloads/GET.v3.role_assignments.127564ms.1773684714.prof
```

`profile-view FILE.prof` launches SnakeViz, opens the profile in your default
browser, and keeps a local viewer server running until you press Ctrl-C. The
server binds to `127.0.0.1` and uses port 8080 by default (or a nearby free port
if occupied). SnakeViz is supplied by Nix with Python 3.12 to match the API,
independently of its tox environment; viewing profiles does not recreate or
modify `.tox/venv`.

Additional SnakeViz options are passed through after the filename. For example,
use another port, or disable automatic browser opening and use the printed URL:

```sh
profile-view /path/to/request.prof --port 8081
profile-view /path/to/request.prof --server
```

The table's search box can find `_list_effective_role_assignments` or
`list_users_in_group`. Click a function row to make it the root of the graph,
hiding unrelated ancestors while retaining the functions it calls. This changes
the view only; it does not alter the recorded profile. Only open trusted profile
files and keep the viewer bound to localhost.

#### Hide unrelated functions when viewing a profile

The profiler records the full request. Werkzeug's `restrictions` option filters
only printed statistics, not the saved profile or collected calls. Preserve
the full profile so LDAP/database costs and caller relationships remain
available, and filter the view afterward with Python's built-in `pstats`:

```sh
.tox/venv/bin/python -m pstats /path/to/request.prof
```

At the interactive prompt, focus on assignment, identity, and API functions:

```text
sort cumulative
stats /keystone/(api|assignment|identity)/ 40
callers /keystone/identity/core.py.*list_users_in_group
callees /keystone/assignment/core.py.*_list_effective_role_assignments
```

This hides framework/server rows from the table, but cumulative time still
includes time spent in callees such as LDAP and SQL drivers. It does not prune
the stored call graph. Avoid a plain `/keystone/` filter for local profiles:
the checkout directory is also named `keystone`, so that expression can match
dependencies inside `.tox`. To show the entire package, use
`stats /keystone/keystone/ 40` for this checkout or
`stats /site-packages/keystone/ 40` for an installed-package profile.

Compare calls to `list_users_in_group` and LDAP member retrieval before/after
membership caching. Calls to `_expand_indirect_assignment` and the resulting
assignment count should remain comparable. Function calls are not necessarily
one-to-one with LDAP network operations. Use the same dataset, query flags, and
cache conditions. Also time requests without the profiler: tracing adds
overhead, and Werkzeug buffers response bodies, increasing memory usage and
changing streaming behavior. This launcher is for local development only.

### Recover from an interrupted seed

If tox prints `recreate env because requirements removed: uwsgi`, stop the API
with Ctrl-C in its terminal and restart it with `start` (or `debugger`, if that
was your original command) in the LDAP-profile shell. Leave the LDAP, MariaDB
and memcached services running: restarting the disposable LDAP container loses
its directory entries.

In another LDAP-profile shell, rerun the **same prefix and arguments** using
`.tox/venv/bin/python` as above. Existing LDAP entries, roles and projects are
reused, and existing grant PUTs are harmless. Do not delete the partial fixture
or change the prefix just to recover. The script reports grant progress; a
disconnected request might have committed its grant before the response was
lost. If disconnects recur with the direct interpreter, inspect the API terminal
for a traceback or uWSGI worker crash rather than assuming tox is the only cause.

Connection failures on missing grant PUTs get up to three retries, waiting
1, 2 and 4 seconds. Retry messages include the failed attempt's elapsed time.
Set `--grant-retries 0` to disable retries for diagnosis. Only grant PUTs are
retried: creating projects/roles and the timed effective GET are not retried,
and HTTP errors such as 429 or 500 fail immediately. This handles transient
disconnects but does not diagnose or fix their server-side cause.

The local uWSGI HTTP router has its own timeout, independent of `--timeout`.
For the slow effective request, start the API with sufficient timeouts:

```sh
start --http-timeout 600 --socket-timeout 600
```

Datadog `Error submitting packet: Connection refused` warnings mean no StatsD
listener accepted the metrics packet; they do not mean an HTTP request was rate
limited. `/health` returns 404 in this checkout and is not a valid Keystone
health endpoint.

To isolate response-validation overhead, this checkout already supports:

```ini
[api]
response_validation = ignore
```

For a devenv-managed API, set `api.response_validation = "ignore";` in
`keystoneSettings` in `devenv.nix`, regenerate the profile's configuration, and
restart the API. Do not edit the generated read-only INI files. The fixture
script deliberately leaves response validation, logging and server configuration
unchanged.

## Tests

```sh
.tox/venv/bin/python -m unittest discover -s tools -p 'test_seed_ldap_role_assignments.py'
.tox/venv/bin/python -m unittest discover -s tools -p 'test_profile_keystone.py'
```
