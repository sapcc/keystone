#!/usr/bin/env python3
# Licensed under the Apache License, Version 2.0 (the "License"); you may
# not use this file except in compliance with the License. You may obtain
# a copy of the License at
#
# http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
# License for the specific language governing permissions and limitations
# under the License.

"""Seed LDAP groups and Keystone grants for effective-list profiling.

Run inside the LDAP-profile shell with:
    .tox/venv/bin/python tools/seed_ldap_role_assignments.py --measure

Use the prepared interpreter directly: another tox invocation can recreate
the virtualenv underneath a running Keystone API.

See tools/ldap-entries/README.md for fixture sizes and safety constraints.
"""

import argparse
import base64
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.parse import urlparse


DESCRIPTION = 'Keystone LDAP role-assignment performance fixture'
OUTPUT_DIR = Path(__file__).resolve().parent / 'ldap-entries' / 'generated'


def positive_int(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError('must be a positive integer')
    return number


def nonnegative_int(value):
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError('must be a nonnegative integer')
    return number


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--users', type=positive_int, default=200)
    parser.add_argument('--groups', type=positive_int, default=106)
    parser.add_argument('--members-per-group', type=positive_int)
    parser.add_argument('--projects', type=positive_int, default=1)
    parser.add_argument('--roles', default='admin,member,reader')
    parser.add_argument('--prefix', default='ldap-perf')
    parser.add_argument('--domain', default='LDAP')
    parser.add_argument(
        '--ldap-uri',
        default=os.environ.get('LDAPURI', 'ldap://127.0.0.1:3389'),
    )
    parser.add_argument(
        '--bind-dn',
        default=os.environ.get('LDAPBINDDN', 'cn=Directory Manager'),
    )
    parser.add_argument(
        '--base-dn', default=os.environ.get('LDAPBASE', 'dc=example,dc=com')
    )
    parser.add_argument(
        '--auth-url',
        default=os.environ.get('OS_AUTH_URL', 'http://localhost:8000/v3'),
    )
    parser.add_argument('--output-dir', type=Path, default=OUTPUT_DIR)
    parser.add_argument('--generate-only', action='store_true')
    parser.add_argument('--measure', action='store_true')
    parser.add_argument('--timeout', type=positive_int, default=600)
    parser.add_argument(
        '--grant-retries',
        type=nonnegative_int,
        default=3,
        help='retry connection failures on idempotent grant PUTs only',
    )
    parser.add_argument('--starttls', action='store_true')
    parser.add_argument(
        '--allow-remote',
        action='store_true',
        help='explicitly allow seeding non-loopback development servers',
    )
    args = parser.parse_args(argv)
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,39}', args.prefix):
        parser.error(
            '--prefix must be 1-40 letters, digits, underscores or hyphens'
        )
    args.roles = list(
        dict.fromkeys(r.strip() for r in args.roles.split(',') if r.strip())
    )
    if not args.roles:
        parser.error('--roles must contain at least one role name')
    if args.members_per_group is None:
        args.members_per_group = min(168, args.users)
    if args.members_per_group > args.users:
        parser.error('--members-per-group cannot exceed --users')
    if not args.base_dn or any(c in args.base_dn for c in '\r\n\x00'):
        parser.error('--base-dn must be nonempty, without line breaks or NULs')
    if args.generate_only and args.measure:
        parser.error('--generate-only cannot be combined with --measure')
    for url, schemes in (
        (args.ldap_uri, ('ldap', 'ldaps')),
        (args.auth_url, ('http', 'https')),
    ):
        parsed = urlparse(url)
        if parsed.scheme not in schemes or not parsed.hostname:
            parser.error(f'invalid server URL: {url}')
        if (
            parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            parser.error(
                'server URLs cannot contain credentials, queries or fragments'
            )
        if (
            not args.generate_only
            and not args.allow_remote
            and parsed.hostname not in ('localhost', '127.0.0.1', '::1')
        ):
            parser.error('non-loopback servers require --allow-remote')
    if urlparse(args.auth_url).path.rstrip('/') != '/v3':
        parser.error('--auth-url must end in /v3')
    return args


def user_name(args, index):
    return f'{args.prefix}-user-{index + 1:04d}'


def group_name(args, index):
    return f'{args.prefix}-group-{index + 1:04d}'


def ldif_entry(dn, attributes):
    """Encode and fold LDIF values using only the standard library."""
    lines = []
    for name, values in [('dn', [dn]), *attributes.items()]:
        for value in values:
            raw = value.encode('utf-8')
            unsafe = (
                raw[:1] in (b' ', b':', b'<')
                or raw.endswith(b' ')
                or any(byte in (0, 10, 13) or byte > 127 for byte in raw)
            )
            if unsafe:
                line = f'{name}:: {base64.b64encode(raw).decode("ascii")}'
            else:
                line = f'{name}: {value}'
            lines.append(line[:76])
            line = line[76:]
            while line:
                lines.append(' ' + line[:75])
                line = line[75:]
    return '\n'.join(lines) + '\n\n'


def write_private(path, contents):
    # Generated LDIF contains publicly known development user passwords.
    with path.open('w', encoding='utf-8') as output:
        os.chmod(path, 0o600)
        output.write(contents)


def generate_ldif(args):
    directory = args.output_dir / args.prefix
    directory.mkdir(parents=True, exist_ok=True)
    description = f'{DESCRIPTION}: {args.prefix}'
    ous = []
    for name in ('Users', 'Groups'):
        ous.append(
            ldif_entry(
                f'ou={name},{args.base_dn}',
                {'objectClass': ['top', 'organizationalUnit'], 'ou': [name]},
            )
        )
    users = []
    for index in range(args.users):
        uid = user_name(args, index)
        users.append(
            ldif_entry(
                f'uid={uid},ou=Users,{args.base_dn}',
                {
                    'objectClass': [
                        'top',
                        'person',
                        'organizationalPerson',
                        'inetOrgPerson',
                    ],
                    'uid': [uid],
                    'cn': [uid],
                    'sn': [f'User {index + 1:04d}'],
                    'mail': [f'{uid}@example.invalid'],
                    'description': [description],
                    'userPassword': [
                        os.environ.get(
                            'LDAP_REPRO_USER_PASSWORD', 'ldap-repro'
                        )
                    ],
                },
            )
        )
    groups = []
    for index in range(args.groups):
        cn = group_name(args, index)
        # Rotate overlapping windows so the same users recur across groups.
        members = [
            f'uid={user_name(args, (index * 37 + member) % args.users)},'
            f'ou=Users,{args.base_dn}'
            for member in range(args.members_per_group)
        ]
        groups.append(
            ldif_entry(
                f'cn={cn},ou=Groups,{args.base_dn}',
                {
                    'objectClass': ['top', 'groupOfNames'],
                    'cn': [cn],
                    'description': [description],
                    'member': members,
                },
            )
        )
    paths = []
    for name, entries in (('ous', ous), ('users', users), ('groups', groups)):
        path = directory / f'{name}.ldif'
        write_private(path, ''.join(entries))
        paths.append(path)
    print(f'LDIF files: {directory}')
    return paths


def verify_existing_entry(connection, ldap, dn, attributes):
    """Reuse identical entries without overwriting conflicting data."""
    # Directory servers hash passwords; do not compare or reset existing ones.
    expected = {
        key: values
        for key, values in attributes.items()
        if key != 'userPassword'
    }
    result = connection.search_s(
        dn, ldap.SCOPE_BASE, '(objectClass=*)', list(expected)
    )
    actual = {key.lower(): values for key, values in result[0][1].items()}
    for key, values in expected.items():
        found = actual.get(key.lower(), [])
        if key.lower() == 'objectclass':
            matches = {v.lower() for v in values} <= {v.lower() for v in found}
        else:
            matches = set(values) == set(found)
        if not matches:
            raise RuntimeError(
                f'Existing LDAP entry {dn} has different {key}; '
                'use a different --prefix rather than overwriting it.'
            )


def seed_ldap(args, paths):
    import ldap
    import ldif

    connection = ldap.initialize(args.ldap_uri)
    connection.set_option(ldap.OPT_NETWORK_TIMEOUT, args.timeout)
    connection.set_option(ldap.OPT_TIMEOUT, args.timeout)
    created = 0
    reused = 0
    try:
        if args.starttls:
            connection.start_tls_s()
        connection.simple_bind_s(
            args.bind_dn, os.environ.get('LDAP_PASSWORD', 'keystone')
        )
        try:
            connection.search_s(
                args.base_dn, ldap.SCOPE_BASE, '(objectClass=*)', ['dn']
            )
        except ldap.NO_SUCH_OBJECT as error:
            raise RuntimeError(
                'LDAP suffix is missing; '
                'run the devenv ldap:initialize task first.'
            ) from error
        for path in paths:
            with path.open('rb') as source:
                entries = ldif.LDIFRecordList(source)
                entries.parse()
            for dn, attributes in entries.all_records:
                try:
                    connection.add_s(dn, list(attributes.items()))
                    created += 1
                except ldap.ALREADY_EXISTS:
                    verify_existing_entry(connection, ldap, dn, attributes)
                    reused += 1
    finally:
        connection.unbind_s()
    print(f'LDAP entries: {created} created, {reused} reused')


def get_keystone_client(args):
    from keystoneauth1 import session
    from keystoneauth1 import token_endpoint
    from keystoneauth1.identity import v3
    from keystoneclient.v3 import client

    if os.environ.get('OS_TOKEN'):
        # Use the supplied scoped token as-is, without exchanging it for an
        # unscoped token or requiring a service catalog.
        auth = token_endpoint.Token(
            endpoint=args.auth_url, token=os.environ['OS_TOKEN']
        )
    else:
        options = {
            'auth_url': args.auth_url,
            'username': os.environ.get('OS_USERNAME', 'admin'),
            'password': os.environ.get('OS_PASSWORD', 's3cr3t'),
        }
        for kind in ('user', 'project'):
            domain_id = os.environ.get(f'OS_{kind.upper()}_DOMAIN_ID')
            domain_name = os.environ.get(f'OS_{kind.upper()}_DOMAIN_NAME')
            if domain_id or not domain_name:
                options[f'{kind}_domain_id'] = domain_id or 'default'
            else:
                options[f'{kind}_domain_name'] = domain_name
        if os.environ.get('OS_SYSTEM_SCOPE'):
            options.pop('project_domain_id', None)
            options.pop('project_domain_name', None)
            options['system_scope'] = os.environ['OS_SYSTEM_SCOPE']
        elif os.environ.get('OS_PROJECT_ID'):
            options['project_id'] = os.environ['OS_PROJECT_ID']
        else:
            options['project_name'] = os.environ.get(
                'OS_PROJECT_NAME', 'admin'
            )
        auth = v3.Password(**options)
    ks_session = session.Session(
        auth=auth,
        verify=os.environ.get('OS_CACERT') or True,
        timeout=args.timeout,
    )
    return client.Client(session=ks_session, endpoint_override=args.auth_url)


def ensure_resource(manager, name, **filters):
    found = manager.list(name=name, **filters)
    if len(found) > 1:
        raise RuntimeError(f'Multiple Keystone resources named {name!r}')
    if found:
        if not getattr(found[0], 'enabled', True):
            raise RuntimeError(f'Keystone resource {name!r} is disabled')
        return found[0]
    return manager.create(name=name, description=DESCRIPTION, **filters)


def resolve_groups(keystone, args, domain):
    groups = {
        group.name: group for group in keystone.groups.list(domain=domain.id)
    }
    names = [group_name(args, index) for index in range(args.groups)]
    missing = [name for name in names if name not in groups]
    if missing:
        raise RuntimeError(
            f'{len(missing)} fixture groups are not visible in Keystone '
            f'domain {args.domain!r} (first: {missing[0]}). Run Keystone '
            'with the LDAP profile and check its search bases, filters '
            'and attribute mappings.'
        )
    return [groups[name] for name in names]


def existing_project_grants(keystone, project):
    """Read direct group grants once per project, without expansion."""
    grants = set()
    for assignment in keystone.role_assignments.list(project=project.id):
        ref = assignment.to_dict()
        scope = ref.get('scope', {})
        group = ref.get('group')
        if (
            group
            and scope.get('project', {}).get('id') == project.id
            and not scope.get('OS-INHERIT:inherited_to')
        ):
            grants.add((group['id'], ref['role']['id']))
    return grants


def grant_with_retry(keystone, args, project, group, role):
    from keystoneauth1 import exceptions

    for attempt in range(args.grant_retries + 1):
        start = time.perf_counter()
        try:
            keystone.roles.grant(role.id, group=group.id, project=project.id)
            return
        except exceptions.ConnectFailure:
            if attempt == args.grant_retries:
                raise
            delay = min(2**attempt, 30)
            elapsed = time.perf_counter() - start
            print(
                f'Grant connection failed after {elapsed:.3f}s; '
                f'retry {attempt + 1}/{args.grant_retries} in {delay}s '
                f'(project={project.id}, group={group.id}, role={role.id}). '
                'The PUT is idempotent even if its response was lost.',
                file=sys.stderr,
                flush=True,
            )
            time.sleep(delay)


def seed_keystone(keystone, args, domain, groups):
    roles = []
    for name in args.roles:
        # Domain-specific roles are stripped from tokens; use global roles.
        found = [
            role
            for role in keystone.roles.list(name=name)
            if not role.domain_id
        ]
        if len(found) > 1:
            raise RuntimeError(f'Multiple global roles named {name!r}')
        roles.append(found[0] if found else keystone.roles.create(name=name))
    projects = [
        ensure_resource(
            keystone.projects,
            f'{args.prefix}-project-{index + 1:04d}',
            domain=domain.id,
        )
        for index in range(args.projects)
    ]
    grants = 0
    writes = 0
    reused = 0
    total = len(projects) * len(groups) * len(roles)
    print(f'Ensuring {total} group/project role grants...', flush=True)
    for project in projects:
        existing = existing_project_grants(keystone, project)
        for group in groups:
            for role in roles:
                if (group.id, role.id) in existing:
                    reused += 1
                else:
                    try:
                        grant_with_retry(keystone, args, project, group, role)
                    except Exception as error:
                        raise RuntimeError(
                            f'Grant failed with {grants}/{total} ensured '
                            f'({writes} successful PUTs, {reused} already '
                            f'present; project={project.id}, '
                            f'group={group.id}, role={role.id}). The failed '
                            'PUT may also have committed. Check the API '
                            'server log and restart it if needed, then '
                            'rerun the same arguments using '
                            '.tox/venv/bin/python, not keystone-python. '
                            f'Existing data is preserved. Original error: '
                            f'{error}'
                        ) from error
                    writes += 1
                    existing.add((group.id, role.id))
                grants += 1
                if grants % 50 == 0:
                    print(f'Grants ensured: {grants}/{total}', flush=True)
    print(
        f'Keystone: {len(projects)} projects, {len(roles)} roles, '
        f'{grants} group grants ensured '
        f'({writes} successful PUTs, {reused} already present)'
    )
    return projects


def measure(keystone, args):
    path = '/role_assignments?effective'
    print(f'Measuring GET {args.auth_url.rstrip("/")}{path}', flush=True)
    start = time.perf_counter()
    response = keystone.session.get(
        path,
        endpoint_override=args.auth_url,
        timeout=args.timeout,
        allow_redirects=False,
    )
    elapsed = time.perf_counter() - start
    assignments = response.json()['role_assignments']
    print(
        f'HTTP {response.status_code}: {elapsed:.3f}s, '
        f'{len(assignments):,} effective assignments, '
        f'{len(response.content):,} response bytes'
    )


def print_workload(args):
    grants = args.groups * args.projects * len(args.roles)
    members = args.groups * args.members_per_group
    print(
        f'Workload: {args.users} users, {args.groups} overlapping groups, '
        f'{args.members_per_group} members/group ({members:,} memberships)'
    )
    print(
        f'{grants} direct group grants; {grants * args.members_per_group:,} '
        'member expansions before implied roles. These are workload counts, '
        'not measured LDAP round-trips.'
    )


def main(argv=None):
    args = parse_args(argv)
    print_workload(args)
    if args.generate_only:
        generate_ldif(args)
        return 0
    try:
        # Authenticate before touching LDAP, so bad API credentials fail early.
        keystone = get_keystone_client(args)
        domain = ensure_resource(keystone.domains, args.domain)
        paths = generate_ldif(args)
        seed_ldap(args, paths)
        groups = resolve_groups(keystone, args, domain)
        projects = seed_keystone(keystone, args, domain, groups)
        write_private(
            paths[0].parent / 'projects.json',
            json.dumps(
                [{'id': p.id, 'name': p.name} for p in projects], indent=2
            )
            + '\n',
        )
        if args.measure:
            measure(keystone, args)
        else:
            print(
                'Seed complete. Add --measure to time '
                'GET /v3/role_assignments?effective.'
            )
    except Exception as error:
        print(
            f'Seeding failed ({type(error).__name__}): {error}',
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
