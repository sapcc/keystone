# Run Keystone On Your Local Machine

This document aims to be as detailed as possible to enable you to run your own
Keystone instance locally on your machine. This might be necessary if you need
to test Keystone extensions or if you want to run test in Keystone itself.

This guide assumes you have a macos system.

**clone keystone from git to a custom folder:**
```shell
git clone https://github.com/sapcc/keystone.git keystone-local-setup
```

**you might want to switch to a different branch:**
```
git switch <branch>
```

## Build a modified Keystone image

For testing code changes in Kubernetes, derive a test image from an existing
`loci-keystone` image instead of rebuilding its OS, dependencies and extensions.
Requires Python 3, Git, Docker with BuildKit and a running Docker daemon.
Log in to the registry using your normal credentials first:

```shell
docker login keppel.eu-de-1.cloud.sap
python3 tools/build_test_image.py \
  keppel.eu-de-1.cloud.sap/ccloud/loci-keystone:epoxy-20261118034445 \
  keppel.eu-de-1.cloud.sap/ccloud/loci-keystone:dev-my-change
```

The first argument is the upstream image (tag or digest); the second is the
destination, which must have an explicit, separate test tag. The script pulls
the upstream, pins its registry digest, reinstalls this checkout's Keystone
package in `/var/lib/openstack`, then builds and pushes the destination image.
Use a repository/tag you have permission to push. Existing destination tags
are overwritten; do not select a release or shared deployment alias.

The snapshot includes modified tracked files and non-ignored untracked files
under `keystone/`, plus packaging inputs and the SSO callback template. It
respects working-tree deletions and excludes Git metadata, ignored files,
local configuration and unrelated directories. Source symlinks are rejected.
There is no requirement to commit changes first.

The build preserves installed dependencies, custom extensions, configuration,
startup commands and the upstream container user. Package installation is
offline and uses the upstream Keystone version for PBR metadata; the image
labels record the checkout's Git revision and whether the tree was modified.
Use an upstream from the same Keystone release as your checkout. Dependency
changes in `requirements.txt` or `custom-requirements.txt` are **not installed**;
those changes require the regular Loci build. The upstream must already contain
pip and its packaging tools (including setuptools, wheel and PBR).

The default target is `linux/amd64`, including on Apple Silicon. Override with
`--platform linux/arm64` only if your upstream and target cluster support it.
To build/tag locally without pushing, add `--build-only`.

Deploy using the chart's `api.image` and `api.imageTag` settings (and the
appropriate registry setting if using another registry). Prefer a unique test
tag for every build to avoid `IfNotPresent` reusing a cached image. Deploy only
to a test environment; this script does not deploy, migrate or bootstrap it.

Run the script's tests without Docker or registry access:

```shell
python3 -m unittest tools.test_build_test_image
```

## devenv development shell

devenv provides Python 3.12, tox, Git, a C compiler, OpenLDAP, OpenSSL, SASL,
PostgreSQL client libraries and build tools, memcached, telnet and xmlsec1.
It also exports the test `OS_*` variables shown below and preserves the native
build environment for tox. `devenv.lock` pins the Nix tools and devenv modules.

With Nix and [devenv](https://devenv.sh/getting-started/) installed, enter the
development shell from the repository root:

```shell
devenv shell
```

Alternatively, if you use direnv, load the devenv
environment in your existing shell:

```shell
direnv allow
```

Entering the shell provides the prerequisites; it does not install project
Python dependencies or activate a virtualenv. Profile initialization runs tox
when needed. direnv loads these prerequisites without launching a nested shell.
After changes to `devenv.nix` or `devenv.yaml`, run `direnv reload` if you use direnv.

Run Keystone commands through the shell wrappers, which use the `venv` tox
environment and pass the generated configuration explicitly:

```shell
keystone-manage --help
keystone-status --help
```

The first setup requires network access, and subsequent runs
reuse the environment and update dependencies when needed.
To prepare it without running a command, use `tox -e venv --notest`.

uWSGI and the OpenStack CLI are optional local-running tools, not dependencies
of the existing `venv` environment. The examples below use tox 4's
`--override` option to add the required tool for that invocation without
editing `tox.ini`. The Nix shell supplies tox 4.

The `sql` and `ldap` profiles manage memcached automatically. If you are not
using either profile, start it in another development-shell terminal in the
foreground (stop it with Ctrl-C):

```shell
memcached -l 127.0.0.1 -p 11211 -U 0
```

Only the LDAP profile and the manual Docker example require the Docker CLI and
a running Docker daemon (for example, Docker Desktop on macOS).

### Generated Keystone configuration

Edit `keystoneSettings` in `devenv.nix` for the shared configuration, and the
`ldap` profile's `files.*.ini` definitions for LDAP-specific settings. Devenv
generates read-only INI files and links them under `.devenv/keystone/`:

- `sql/keystone.conf`: SQL identities, including the normal development shell.
- `ldap/keystone.conf`: SQL by default, with domain-specific identity drivers.
- `ldap/domains/keystone.LDAP.conf`: the LDAP identity driver for the `LDAP` domain.

`OS_KEYSTONE_CONFIG_FILES` selects the generated configuration in each shell.
The WSGI server reads this variable, and the `keystone-manage` and
`keystone-status` wrappers pass it as `--config-file`. `start` and `debugger`
therefore use the selected profile too. Direct invocations such as
`tox -e venv -- keystone-manage ...` still require an explicit
`--config-file "$OS_KEYSTONE_CONFIG_FILES"`.

Initialization creates Fernet and credential keys under `$DEVENV_STATE/keystone`
without sudo. Existing files under `/etc/keystone` are not modified or copied.
Each profile has its own keys: tokens issued with the old `/etc` keys will not
validate against the new keys. If preserving existing encrypted credentials or
tokens is necessary, migrate their matching keys before using the new setup.
The generated configuration contains development passwords in the Nix store;
do not put production secrets in these INI definitions.

### Manual initialization (only when needed)

`start` and `debugger` only launch the API. They do not initialize keys, migrate
the database, or bootstrap the administrator. The `sql` and `ldap` profiles
already perform these steps through `sql:initialize`; wait for that task to
finish before starting the API.

If initialization has not been performed, or you need to run an individual
maintenance step, use the following commands in the shell for the intended
profile. Run only the steps needed, with the API stopped and the database
available:

```shell
keystone-manage fernet_setup
keystone-manage credential_setup
keystone-manage db_sync
keystone-manage bootstrap \
  --bootstrap-username "$OS_USERNAME" \
  --bootstrap-password "$OS_PASSWORD" \
  --bootstrap-project-name "$OS_PROJECT_NAME" \
  --bootstrap-admin-url "$OS_AUTH_URL" \
  --bootstrap-public-url "$OS_AUTH_URL" \
  --bootstrap-internal-url "$OS_AUTH_URL"
```

### Optional SQL profile

Start MariaDB and initialize Keystone using the generated configuration:

```shell
devenv --profile sql up
```

The `sql` profile uses devenv's built-in `services.mysql` service, which runs
MariaDB natively without Docker. It creates the `keystone` database and the
`keystone` / `keystone` user for TCP connections from `127.0.0.1`. Once the
database is ready and permissions are configured, the `sql:initialize` task sets
up local keys, then runs `keystone-manage db_sync` and
`keystone-manage bootstrap` using the shell's
`OS_*` variables. The profile also enables devenv's built-in `services.memcached`
on `127.0.0.1:11211`, with UDP disabled. It does not start the Keystone API.
Plain `devenv shell` and `devenv up` do not start SQL services.
Start SQL before launching the API through tox, so initialization does not
compete with a running command in the same tox environment.

For background startup, use `devenv --profile sql up -d`. Stop the processes
with `devenv --profile sql down`. MariaDB data persists under `$DEVENV_STATE/mysql`
across restarts; `sql` and `ldap` have separate profile state directories.
The database listens on `127.0.0.1:3306`. `strict_ports: true` in `devenv.yaml`
prevents silently choosing another port if 3306 is occupied, keeping it aligned
with the generated configuration.

In another terminal, start the API with the same profile:

```shell
devenv --profile sql shell
start
```

### Optional LDAP profile

The `ldap` profile extends `sql`: it starts MariaDB and memcached as above
and also starts a [389 Directory Server](https://hub.docker.com/r/389ds/dirsrv)
container via the custom `services.dirsrv` module in `devenv/dirsrv.nix`, with a
readiness check:

```shell
devenv --profile ldap up
```

LDAP is available at `ldap://127.0.0.1:3389`, and LDAPS at
`ldaps://127.0.0.1:3636` with the image's self-signed certificate.
The development bind credentials are `cn=Directory Manager` / `keystone`.
The profile exports `LDAPURI`, `LDAPBINDDN`, and `LDAPBASE` so OpenLDAP clients
use these connection defaults. `LDAPBASE` is `dc=example,dc=com`.
In another terminal, enter the LDAP-profile shell and check the connection:

```shell
devenv --profile ldap shell
ldapwhoami -x -W
ldapsearch -x -LLL -W '(objectClass=inetOrgPerson)' uid cn
```

Enter `keystone` when prompted. Simple authentication (`-x`) and the password
prompt (`-W`) still need explicit flags.

The `ldap:initialize` task creates the suffix, `ou=Users` and `ou=Groups`, and
the Keystone domain named `LDAP`. The `Default` domain and bootstrap admin stay
in SQL; identities in the `LDAP` domain are read from 389ds. No sample LDAP
users are added. Create users with `ldapadd` as `inetOrgPerson` entries under
`ou=Users,dc=example,dc=com`, using `uid` as their LDAP ID and Keystone username.
Groups use `groupOfNames`, `cn`, and `member` under `ou=Groups,dc=example,dc=com`.

Keystone's LDAP driver is read-only: create/edit directory users in LDAP, not
through Keystone. To log in as an LDAP user, select the user domain `LDAP` and
unset the shell's inherited `OS_USER_DOMAIN_ID=default`; project roles must be
assigned separately. Keep the default shell credentials to log in as the SQL
admin. Use `start` or `debugger` inside `devenv --profile ldap shell` for the API.
For a root DSE query, override the default base with `-b '' -s base`.

Docker Hub currently provides only an amd64 image, so the profile explicitly
selects `linux/amd64` (requiring Docker's x86 emulation on Apple Silicon).

Use `devenv --profile ldap up -d` for background startup and
`devenv --profile ldap down` to stop MariaDB, memcached, and the LDAP container.
LDAP data remains disposable and is removed when its container stops; MariaDB
data is persistent. Stop a running `sql` profile before starting `ldap`, since
both use port 3306.

### Debugging the API

With the profile's services initialized, run `debugger` instead of `start` in
the matching development shell. Attach Zed to `127.0.0.1:5678`; the API waits
for the debugger before initializing and serves HTTP on `127.0.0.1:8000`.

Stop the server with Ctrl-C in its terminal, or send SIGTERM to the uWSGI
master. Both launchers use `--die-on-term` so uWSGI shuts down rather than
reloads on SIGTERM. The debug adapter runs inside the single worker, so its
listener closes when the worker exits instead of leaving a daemon holding
port 5678. Subprocess debugging remains disabled. Avoid killing only the
worker: the master will replace it. Disconnecting an attached editor does not
necessarily stop the server.

For interactive **unit-test** debugging (rather than the running API), use
Keystone's separate `debug` tox environment:

```shell
tox -e debug -- keystone.tests.unit.test_module.TestClass.test_case
```


## Homebrew setup

**install openldap and memcached:**
```shell
brew install openldap
brew install memcached
brew services start memcached
# brew services restart memcached
# brew services stop memcached
```

**check if memcached is running:**
```
telnet localhost 11211

Trying 127.0.0.1...
Connected to localhost.
Escape character is '^]'.
quit
Connection closed by foreign host.
```

this would be an error:
```
telnet localhost 11211

Trying 127.0.0.1...
telnet: connect to address 127.0.0.1: Connection refused
Trying ::1...
telnet: connect to address ::1: Connection refused
telnet: Unable to connect to remote host
```

**install dependencies:**
```shell
export \
  LDFLAGS="-L$(brew --prefix openssl)/lib \
           -L$(brew --prefix openldap)/lib" \
  CFLAGS="-I$(brew --prefix openssl)/include \
          -I$(brew --prefix openldap)/include" \
  CPPFLAGS="-I$(brew --prefix openssl)/include \
            -I$(brew --prefix openldap)/include"

uv pip install -r custom-requirements.txt -c https://releases.openstack.org/constraints/upper/master -e . uwsgi pymysql
```

## Configure and run Keystone

The manual `/etc/keystone` setup below is for non-devenv environments. Devenv
users can skip configuration/key setup and use the profile commands above.

The commands below use tox to run inside `.tox/venv` without activating it or
starting another shell. Python and tox must be available, along with the
native dependencies provided by the Nix shell or your non-Nix setup.

**run config generator or write minimal config:**
```shell
tox -e venv -- oslo-config-generator --config-file=config-generator/keystone.conf
```
you will find a sample config in `etc/etc/keystone.conf.sample`

**minimal config:**
```config
[DEFAULT]

[database]
connection = mysql+pymysql://keystone:keystone@127.0.0.1/keystone?charset=utf8

[token]
provider = fernet

[lifesaver]
enabled = true
memcached = 127.0.0.1:11211
# deprecated
domain_whitelist = tempest
domain_allowlist = tempest
# deprecated
user_whitelist = admin, keystone, nova, neutron, cinder, glance, designate, barbican, dashboard, manila, swift
initial_credit = 20
refill_seconds = 60
refill_amount = 5
status_cost = default:1,401:10,403:5,404:0
token_cost = default:1,401:10,403:5,404:10
```

if you want to use the sample config please change the same entries like in the minimal config.

save the config under `/etc/keystone/keystone.conf` and set permissions:

```shell
chmod 640 /etc/keystone/keystone.conf
```

**Initialize Fernet Keys:**
```shell
sudo mkdir -p /etc/keystone/fernet-keys/
sudo chown -R <user>:staff /etc/keystone/fernet-keys
```

Generate and initialize Fernet keys. Keystone comes with utilities to help you manage Fernet keys. Use the following command to create and distribute the keys:

```shell
tox -e venv -- keystone-manage fernet_setup
```

**Configure Permissions:**
Ensure that the directory and its contents are accessible by the user under which your uWSGI or Keystone process is running. Adjust permissions as necessary:

```shell
sudo chmod 0700 /etc/keystone/fernet-keys/
```



**Run MariaDB docker database:**
```shell
docker run \
  --rm \
  -p 3306:3306 \
  --hostname keystone-mariadb --name keystone-mariadb \
  --env MARIADB_USER=keystone --env MARIADB_PASSWORD=keystone --env MARIADB_DATABASE=keystone \
  --env MARIADB_ROOT_PASSWORD=insecure_slave \
  keppel.eu-de-1.cloud.sap/ccloud-dockerhub-mirror/library/mariadb:latest
```

**prepare database:**
```shell
tox -e venv -- keystone-manage db_sync
```


**add sample data:**
```shell
tox -e venv --override 'testenv.deps+=python-openstackclient' -- bash -c \
  'DISABLE_ENDPOINTS=true KEYSTONE_PORT=8000 ADMIN_PASSWORD=s3cr3t bash tools/sample_data.sh'
```

output will look like this:

```
tox -e venv --override 'testenv.deps+=python-openstackclient' -- bash -c 'DISABLE_ENDPOINTS=true KEYSTONE_PORT=8000 ADMIN_PASSWORD=s3cr3t bash tools/sample_data.sh'

2026-01-06 10:13:37.432 86703 INFO keystone.cmd.bootstrap [None req-0fa06c44-3bfc-486a-9db5-65cd62e2bd6e - - - - - -] Created domain default
2026-01-06 10:13:37.501 86703 INFO keystone.cmd.bootstrap [None req-0fa06c44-3bfc-486a-9db5-65cd62e2bd6e - - - - - -] Created project admin
2026-01-06 10:13:37.527 86703 WARNING keystone.common.password_hashing [None req-0fa06c44-3bfc-486a-9db5-65cd62e2bd6e - - - - - -] Truncating password to algorithm specific maximum length 72 characters.: keystone.exception.UserNotFound: Could not find user: admin.
2026-01-06 10:13:37.740 86703 INFO keystone.cmd.bootstrap [None req-0fa06c44-3bfc-486a-9db5-65cd62e2bd6e - - - - - -] Created user admin
...
```

**running the local keystone instance:**
```shell
tox -e venv --override 'testenv.deps+=uwsgi' -- uwsgi --http 127.0.0.1:8000 --eval "from keystone.server.wsgi import initialize_public_application; application = initialize_public_application()"
# Or use the WSGI script installed in the tox environment:
tox -e venv --override 'testenv.deps+=uwsgi' -- uwsgi --http 127.0.0.1:8000 --wsgi-file .tox/venv/bin/keystone-wsgi-public
```

**use these test environment vars:**
```shell
export \
OS_AUTH_URL=http://localhost:8000/v3 \
OS_IDENTITY_API_VERSION=3 \
OS_PASSWORD=s3cr3t \
OS_PROJECT_DOMAIN_ID=default \
OS_PROJECT_NAME=admin \
OS_USERNAME=admin \
OS_USER_DOMAIN_ID=default
```

**test keystone instance with this command:**
```shell
tox -e venv --override 'testenv.deps+=python-openstackclient' \
  --override 'testenv.passenv+=OS_*' -- openstack user list
```

the output should look similar to this:
```
+----------------------------------+-------+
| ID                               | Name  |
+----------------------------------+-------+
| 786c5d9c6dfe4dd2a08d8156ffaa68e7 | admin |
+----------------------------------+-------+
```
## Linting, formatting and tests

Run these commands from the repository root with the Nix environment loaded.
Tox creates separate environments under `.tox` and installs the dependencies
from `tox.ini`, including `test-requirements.txt` and the custom requirements.
You do not need to prepare the `venv` environment first for these checks: use
direnv, or run a command directly, for example
`devenv shell tox -e pep8`.
The first run requires network access; pre-commit also downloads its pinned
hooks. Pre-commit is installed by the `pep8` tox environment, not by Nix.

### Linting

Run the full lint suite configured in the `pep8` tox environment:

```shell
tox -e pep8
```

This runs all hooks in `.pre-commit-config.yaml` (including Ruff, formatting,
Hacking, Bandit and mypy), followed by Bashate on `devstack/plugin.sh`.
To run only the pre-commit hooks, prepare the `pep8` environment without running
its checks, then invoke its pre-commit executable directly. This setup still
installs the environment's test dependencies:

```shell
tox -e pep8 --notest
.tox/pep8/bin/pre-commit run --all-files --show-diff-on-failure
```

**These checks can modify files.** In particular, the Ruff lint hook enables
both `--fix` and `--unsafe-fixes`. Review the diff and rerun the checks after
fixes; pre-commit reports a failure when a hook changes files.

### Formatting

Use the repository's pinned Ruff formatter through pre-commit in the `pep8`
environment rather than a separately installed version:

```shell
tox -e pep8 --notest
.tox/pep8/bin/pre-commit run ruff-format --all-files
# Or format only specific files:
.tox/pep8/bin/pre-commit run ruff-format --files keystone/common/utils.py
```

### Unit tests

Run the unit suite with the shell's Python 3.12:

```shell
tox -e py312
```

Pass a test name or regular expression after `--` to run a subset:

```shell
tox -e py312 -- keystone.tests.unit.test_auth_plugin
# Limit workers if the full suite uses too much memory:
tox -e py312 -- --concurrency 2
```

The default test path is `keystone/tests/unit`, as configured in `.stestr.conf`.
These tests do not require the locally running Keystone instance described
below. Database migration tests use opportunistic MySQL/PostgreSQL fixtures
and may be skipped when suitable databases are unavailable.

For coverage or the protection suite:

```shell
tox -e cover
tox -e protection
```

Coverage reports are written to `cover/`. See
[`doc/source/contributor/testing-keystone.rst`](doc/source/contributor/testing-keystone.rst)
for additional testing options.
