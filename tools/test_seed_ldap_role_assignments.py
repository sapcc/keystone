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

import contextlib
import io
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

import ldap
import ldif

from tools import seed_ldap_role_assignments as seed


class FakeLDAP:
    def __init__(self, base_dn):
        self.base_dn = base_dn
        self.entries = {}
        self.unbound = False
        self.started_tls = False

    def set_option(self, *args):
        pass

    def simple_bind_s(self, *args):
        pass

    def start_tls_s(self):
        self.started_tls = True

    def unbind_s(self):
        self.unbound = True

    def add_s(self, dn, attributes):
        if dn in self.entries:
            raise ldap.ALREADY_EXISTS()
        entry = dict(attributes)
        if 'userPassword' in entry:
            entry['userPassword'] = [b'{SSHA}server-hashed-password']
        self.entries[dn] = entry

    def search_s(self, dn, scope, query, attributes):
        if dn == self.base_dn:
            return [(dn, {})]
        if dn not in self.entries:
            raise ldap.NO_SUCH_OBJECT()
        # Exercise case-insensitive attribute names and extra object classes.
        result = {
            name.lower(): values for name, values in self.entries[dn].items()
        }
        return [(dn, result)]


def read_ldif(path):
    with path.open('rb') as source:
        records = ldif.LDIFRecordList(source)
        records.parse()
    return records.all_records


class FixtureTests(unittest.TestCase):
    def setUp(self):
        self.environment = mock.patch.dict(os.environ, {}, clear=True)
        self.environment.start()
        self.addCleanup(self.environment.stop)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.output = io.StringIO()
        stdout = contextlib.redirect_stdout(self.output)
        stdout.__enter__()
        self.addCleanup(stdout.__exit__, None, None, None)

    def args(self, *extra):
        return seed.parse_args(['--output-dir', str(self.directory), *extra])

    def small_args(self, *extra):
        return self.args(
            '--users', '5', '--groups', '3', '--members-per-group', '4', *extra
        )

    def test_default_workload(self):
        args = self.args()
        self.assertEqual(200, args.users)
        self.assertEqual(106, args.groups)
        self.assertEqual(168, args.members_per_group)
        self.assertEqual(['admin', 'member', 'reader'], args.roles)
        paths = seed.generate_ldif(args)
        users = read_ldif(paths[1])
        groups = read_ldif(paths[2])
        self.assertEqual(200, len(users))
        self.assertEqual(106, len(groups))
        dns = {dn for dn, entry in users}
        all_members = set()
        for dn, group in groups:
            members = {member.decode() for member in group['member']}
            self.assertEqual(168, len(members))
            self.assertTrue(members <= dns)
            all_members.update(members)
        self.assertEqual(dns, all_members)
        self.assertEqual(
            17808, sum(len(group['member']) for dn, group in groups)
        )
        self.assertNotEqual(groups[0][1]['member'], groups[1][1]['member'])
        self.assertTrue(
            set(groups[0][1]['member']) & set(groups[1][1]['member'])
        )

    def test_ldif_order_permissions_and_custom_base(self):
        args = self.small_args('--base-dn', 'dc=local,dc=test')
        paths = seed.generate_ldif(args)
        self.assertEqual(
            ['ous.ldif', 'users.ldif', 'groups.ldif'], [p.name for p in paths]
        )
        self.assertEqual(2, len(read_ldif(paths[0])))
        self.assertTrue(
            read_ldif(paths[1])[0][0].endswith('ou=Users,dc=local,dc=test')
        )
        for path in paths:
            self.assertEqual(0o600, path.stat().st_mode & 0o777)
            self.assertTrue(
                all(len(line) <= 76 for line in path.read_text().splitlines())
            )

    def test_ldif_encodes_unsafe_values_and_folds_lines(self):
        text = seed.ldif_entry(
            'uid=test,dc=example',
            {
                'cn': [' Ålice '],
                'description': ['x' * 200],
                'userPassword': ['secret\nwith newline'],
            },
        )
        parser = ldif.LDIFRecordList(io.BytesIO(text.encode()))
        parser.parse()
        entry = parser.all_records[0][1]
        self.assertEqual(' Ålice '.encode(), entry['cn'][0])
        self.assertEqual(b'x' * 200, entry['description'][0])
        self.assertEqual(b'secret\nwith newline', entry['userPassword'][0])
        self.assertTrue(all(len(line) <= 76 for line in text.splitlines()))

    def test_generate_only_does_not_connect(self):
        with mock.patch.object(seed, 'get_keystone_client') as client:
            with mock.patch.object(seed, 'seed_ldap') as directory:
                result = seed.main(
                    [
                        '--generate-only',
                        '--users',
                        '2',
                        '--groups',
                        '1',
                        '--output-dir',
                        str(self.directory),
                    ]
                )
        self.assertEqual(0, result)
        client.assert_not_called()
        directory.assert_not_called()

    def test_invalid_arguments(self):
        for extra in (
            ['--users', '0'],
            ['--members-per-group', '201'],
            ['--prefix', '../unsafe'],
            ['--roles', ','],
            ['--ldap-uri', 'ldap://production.example'],
            ['--auth-url', 'http://production.example/v3'],
            ['--auth-url', 'http://localhost:8000/v2.0'],
            ['--base-dn', 'dc=example\nuid=bad'],
            ['--generate-only', '--measure'],
        ):
            with self.subTest(extra=extra), contextlib.redirect_stderr(
                io.StringIO()
            ):
                with self.assertRaises(SystemExit):
                    self.args(*extra)

    def test_remote_requires_explicit_opt_in(self):
        args = self.args('--ldap-uri', 'ldaps://dev.example', '--allow-remote')
        self.assertTrue(args.allow_remote)

    def test_roles_deduplicated_and_small_default_membership(self):
        args = self.args('--users', '3', '--roles', ' reader,reader, member ')
        self.assertEqual(3, args.members_per_group)
        self.assertEqual(['reader', 'member'], args.roles)

    def test_existing_token_is_used_without_rescoping(self):
        # Dummy token used only with mocked clients.
        os.environ['OS_TOKEN'] = 'existing-scoped-token'  # nosec B105
        with mock.patch('keystoneclient.v3.client.Client'):
            with mock.patch('keystoneauth1.session.Session') as session:
                seed.get_keystone_client(self.args())
        auth = session.call_args.kwargs['auth']
        self.assertEqual('existing-scoped-token', auth.get_token(None))

    def test_named_user_domain_and_system_scope_authentication(self):
        os.environ.update(
            {'OS_USER_DOMAIN_NAME': 'Default', 'OS_SYSTEM_SCOPE': 'all'}
        )
        with mock.patch('keystoneclient.v3.client.Client'):
            with mock.patch('keystoneauth1.identity.v3.Password') as password:
                seed.get_keystone_client(self.args())
        # Check the publicly known devenv password, not a real credential.
        password.assert_called_once_with(  # nosec B106
            auth_url='http://localhost:8000/v3',
            username='admin',
            password='s3cr3t',
            user_domain_name='Default',
            system_scope='all',
        )

    def test_ldap_rerun_is_idempotent_and_preserves_passwords(self):
        args = self.small_args('--starttls')
        paths = seed.generate_ldif(args)
        connection = FakeLDAP(args.base_dn)
        with mock.patch.object(ldap, 'initialize', return_value=connection):
            seed.seed_ldap(args, paths)
            seed.seed_ldap(args, paths)
        self.assertEqual(10, len(connection.entries))
        self.assertTrue(connection.unbound)
        self.assertTrue(connection.started_tls)
        password = connection.entries[read_ldif(paths[1])[0][0]][
            'userPassword'
        ]
        self.assertEqual([b'{SSHA}server-hashed-password'], password)
        self.assertIn('0 created, 10 reused', self.output.getvalue())

    def test_conflicting_membership_fails_without_overwriting(self):
        args = self.small_args()
        paths = seed.generate_ldif(args)
        connection = FakeLDAP(args.base_dn)
        with mock.patch.object(ldap, 'initialize', return_value=connection):
            seed.seed_ldap(args, paths)
            dn = read_ldif(paths[2])[0][0]
            connection.entries[dn]['member'] = [b'uid=someone-else,dc=example']
            with self.assertRaisesRegex(RuntimeError, 'different member'):
                seed.seed_ldap(args, paths)
        self.assertEqual(
            [b'uid=someone-else,dc=example'], connection.entries[dn]['member']
        )
        self.assertTrue(connection.unbound)

    def test_keystone_grants_use_public_group_ids_and_reuse_roles(self):
        args = self.small_args('--projects', '2')
        keystone = mock.Mock()
        keystone.role_assignments.list.return_value = []
        domain = SimpleNamespace(id='domain-id')
        groups = [
            SimpleNamespace(id=f'public-{i}', name=seed.group_name(args, i))
            for i in range(3)
        ]
        keystone.groups.list.return_value = list(reversed(groups))
        resolved = seed.resolve_groups(keystone, args, domain)
        self.assertEqual(groups, resolved)
        keystone.groups.list.assert_called_once_with(domain='domain-id')
        keystone.roles.list.side_effect = lambda name: [
            SimpleNamespace(id=f'role-{name}', name=name, domain_id=None)
        ]
        keystone.projects.list.return_value = []
        keystone.projects.create.side_effect = lambda **values: (
            SimpleNamespace(id=values['name'], **values)
        )
        projects = seed.seed_keystone(keystone, args, domain, resolved)
        self.assertEqual(2, len(projects))
        self.assertEqual(18, keystone.roles.grant.call_count)
        keystone.roles.create.assert_not_called()
        for call in keystone.roles.grant.call_args_list:
            self.assertTrue(call.kwargs['group'].startswith('public-'))
            self.assertIn(call.kwargs['project'], {p.id for p in projects})
            self.assertNotIn('system', call.kwargs)

    def test_domain_specific_role_does_not_hide_missing_global_role(self):
        args = self.small_args('--roles', 'custom')
        keystone = mock.Mock()
        keystone.role_assignments.list.return_value = []
        keystone.roles.list.return_value = [
            SimpleNamespace(id='scoped', domain_id='domain-id')
        ]
        keystone.roles.create.return_value = SimpleNamespace(id='global')
        keystone.projects.list.return_value = [
            SimpleNamespace(id='project-id', enabled=True)
        ]
        seed.seed_keystone(
            keystone,
            args,
            SimpleNamespace(id='domain-id'),
            [SimpleNamespace(id='group-id')],
        )
        keystone.roles.create.assert_called_once_with(name='custom')
        keystone.roles.grant.assert_called_once_with(
            'global', group='group-id', project='project-id'
        )

    def test_missing_groups_fail_before_creating_grants(self):
        args = self.small_args()
        keystone = mock.Mock()
        keystone.groups.list.return_value = []
        with self.assertRaisesRegex(RuntimeError, 'not visible'):
            seed.resolve_groups(
                keystone, args, SimpleNamespace(id='domain-id')
            )
        keystone.roles.grant.assert_not_called()

    def test_failed_grant_reports_partial_progress_without_cleanup(self):
        args = self.small_args('--roles', 'reader')
        keystone = mock.Mock()
        keystone.role_assignments.list.return_value = []
        keystone.roles.list.return_value = [
            SimpleNamespace(id='role-id', domain_id=None)
        ]
        keystone.projects.list.return_value = [
            SimpleNamespace(id='project-id', enabled=True)
        ]
        keystone.roles.grant.side_effect = [None, RuntimeError('disconnected')]
        with self.assertRaisesRegex(RuntimeError, '1/3 ensured') as ctx:
            seed.seed_keystone(
                keystone,
                args,
                SimpleNamespace(id='domain-id'),
                [SimpleNamespace(id=f'group-{i}') for i in range(3)],
            )
        self.assertIn('group=group-1', str(ctx.exception))
        self.assertIn('may also have committed', str(ctx.exception))
        self.assertIn('disconnected', str(ctx.exception))
        self.assertIn('.tox/venv/bin/python', str(ctx.exception))
        self.assertEqual(2, keystone.roles.grant.call_count)
        keystone.roles.revoke.assert_not_called()
        keystone.projects.delete.assert_not_called()

    def test_existing_grants_are_skipped_without_effective_expansion(self):
        args = self.small_args('--roles', 'reader')
        keystone = mock.Mock()
        keystone.roles.list.return_value = [
            SimpleNamespace(id='role-id', domain_id=None)
        ]
        keystone.projects.list.return_value = [
            SimpleNamespace(id='project-id', enabled=True)
        ]
        refs = [
            {
                'group': {'id': 'group-0'},
                'role': {'id': 'role-id'},
                'scope': {'project': {'id': 'project-id'}},
            },
            {
                'group': {'id': 'group-1'},
                'role': {'id': 'role-id'},
                'scope': {
                    'project': {'id': 'project-id'},
                    'OS-INHERIT:inherited_to': 'projects',
                },
            },
            {
                'group': {'id': 'group-2'},
                'role': {'id': 'role-id'},
                'scope': {'project': {'id': 'other-project'}},
            },
            {
                'user': {'id': 'group-2'},
                'role': {'id': 'role-id'},
                'scope': {'project': {'id': 'project-id'}},
            },
        ]
        keystone.role_assignments.list.return_value = [
            mock.Mock(to_dict=mock.Mock(return_value=ref)) for ref in refs
        ]
        seed.seed_keystone(
            keystone,
            args,
            SimpleNamespace(id='domain-id'),
            [SimpleNamespace(id=f'group-{i}') for i in range(3)],
        )
        keystone.role_assignments.list.assert_called_once_with(
            project='project-id'
        )
        self.assertEqual(2, keystone.roles.grant.call_count)
        self.assertEqual(
            {'group-1', 'group-2'},
            {
                call.kwargs['group']
                for call in keystone.roles.grant.call_args_list
            },
        )
        self.assertIn(
            '2 successful PUTs, 1 already present', self.output.getvalue()
        )

    def test_connection_failure_retries_only_the_same_grant(self):
        from keystoneauth1 import exceptions

        args = self.args()
        keystone = mock.Mock()
        keystone.roles.grant.side_effect = [
            exceptions.ConnectFailure('connection dropped'),
            exceptions.ConnectFailure('connection dropped'),
            None,
        ]
        with mock.patch.object(seed.time, 'sleep') as sleep:
            with contextlib.redirect_stderr(io.StringIO()):
                seed.grant_with_retry(
                    keystone,
                    args,
                    SimpleNamespace(id='project-id'),
                    SimpleNamespace(id='group-id'),
                    SimpleNamespace(id='role-id'),
                )
        self.assertEqual([mock.call(1), mock.call(2)], sleep.call_args_list)
        self.assertEqual(3, keystone.roles.grant.call_count)
        self.assertEqual(
            [mock.call('role-id', group='group-id', project='project-id')] * 3,
            keystone.roles.grant.call_args_list,
        )

    def test_connection_retry_is_bounded_and_can_be_disabled(self):
        from keystoneauth1 import exceptions

        for retries in (0, 3):
            with self.subTest(retries=retries):
                args = self.args('--grant-retries', str(retries))
                keystone = mock.Mock()
                keystone.roles.grant.side_effect = exceptions.ConnectFailure(
                    'down'
                )
                with mock.patch.object(seed.time, 'sleep') as sleep:
                    with contextlib.redirect_stderr(io.StringIO()):
                        with self.assertRaises(exceptions.ConnectFailure):
                            seed.grant_with_retry(
                                keystone,
                                args,
                                SimpleNamespace(id='project-id'),
                                SimpleNamespace(id='group-id'),
                                SimpleNamespace(id='role-id'),
                            )
                self.assertEqual(retries + 1, keystone.roles.grant.call_count)
                self.assertEqual(retries, sleep.call_count)

    def test_http_errors_are_not_retried(self):
        from keystoneauth1 import exceptions

        for status in (429, 500):
            with self.subTest(status=status):
                args = self.args()
                keystone = mock.Mock()
                keystone.roles.grant.side_effect = exceptions.HttpError(
                    http_status=status
                )
                with mock.patch.object(seed.time, 'sleep') as sleep:
                    with self.assertRaises(exceptions.HttpError):
                        seed.grant_with_retry(
                            keystone,
                            args,
                            SimpleNamespace(id='project-id'),
                            SimpleNamespace(id='group-id'),
                            SimpleNamespace(id='role-id'),
                        )
                keystone.roles.grant.assert_called_once()
                sleep.assert_not_called()

    def test_existing_disabled_domain_is_not_enabled(self):
        manager = mock.Mock()
        manager.list.return_value = [SimpleNamespace(enabled=False)]
        with self.assertRaisesRegex(RuntimeError, 'disabled'):
            seed.ensure_resource(manager, 'LDAP')
        manager.create.assert_not_called()

    def test_failed_authentication_does_not_touch_ldap(self):
        with mock.patch.object(
            seed,
            'get_keystone_client',
            side_effect=RuntimeError('bad credentials'),
        ):
            with mock.patch.object(seed, 'seed_ldap') as directory:
                with contextlib.redirect_stderr(io.StringIO()):
                    result = seed.main(['--output-dir', str(self.directory)])
        self.assertEqual(1, result)
        directory.assert_not_called()

    def test_measure_is_unfiltered_and_does_not_dump_response(self):
        args = self.args()
        keystone = mock.Mock()
        response = keystone.session.get.return_value
        response.json.return_value = {
            'role_assignments': [{'private': 'payload'}]
        }
        response.status_code = 200
        response.content = b'response'
        with mock.patch.object(
            seed.time, 'perf_counter', side_effect=[10, 12]
        ):
            seed.measure(keystone, args)
        keystone.session.get.assert_called_once_with(
            '/role_assignments?effective',
            endpoint_override=args.auth_url,
            timeout=600,
            allow_redirects=False,
        )
        self.assertIn('2.000s', self.output.getvalue())
        self.assertNotIn('private', self.output.getvalue())


if __name__ == '__main__':
    unittest.main()
