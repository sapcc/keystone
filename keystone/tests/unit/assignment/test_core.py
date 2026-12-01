# Copyright 2012 OpenStack Foundation
#
# Licensed under the Apache License, Version 2.0 (the "License"); you may
# not use this file except in compliance with the License. You may obtain
# a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
# License for the specific language governing permissions and limitations
# under the License.

import copy
from unittest import mock
import uuid

from keystone.assignment import core as assignment
from keystone.common import provider_api
from keystone.common.resource_options import options as ro_opt
from keystone import exception
from keystone.tests import unit
from keystone.tests.unit import default_fixtures

PROVIDERS = provider_api.ProviderAPIs


class GroupMembershipCacheTests(unit.BaseTestCase):
    def setUp(self):
        super().setUp()
        provider_patch = mock.patch.object(assignment, 'PROVIDERS')
        self.providers = provider_patch.start()
        self.addCleanup(provider_patch.stop)
        self.providers.identity_api.list_users_in_group.return_value = [
            {'id': 'alice'},
            {'id': 'bob'},
        ]
        self.providers.role_api.list_implied_roles.return_value = []
        # Exercise the manager logic without loading SQL or LDAP backends.
        self.manager = assignment.Manager.__new__(assignment.Manager)
        self.manager.driver = mock.Mock()

    def list_effective(self, grants, **kwargs):
        def list_assignments(**filters):
            return [
                grant
                for grant in grants
                if bool(grant.get('inherited_to_projects'))
                == filters['inherited_to_projects']
            ]

        self.manager.driver.list_role_assignments.side_effect = (
            list_assignments
        )
        params = {
            'role_id': None,
            'user_id': None,
            'group_id': None,
            'domain_id': None,
            'project_id': None,
            'subtree_ids': None,
            'inherited': None,
            'source_from_group_ids': None,
            'strip_domain_roles': False,
        }
        params.update(kwargs)
        return self.manager._list_effective_role_assignments(**params)

    def test_reuses_members_across_roles_and_scopes(self):
        grants = [
            {'group_id': 'group', 'role_id': 'reader', 'project_id': 'p1'},
            {'group_id': 'group', 'role_id': 'member', 'project_id': 'p1'},
            {'group_id': 'group', 'role_id': 'reader', 'project_id': 'p2'},
            {'group_id': 'group', 'role_id': 'member', 'domain_id': 'domain'},
        ]
        original_grants = copy.deepcopy(grants)
        results = self.list_effective(grants)
        expected = []
        for grant in grants:
            for user_id in ('alice', 'bob'):
                ref = copy.deepcopy(grant)
                ref.pop('group_id')
                ref['user_id'] = user_id
                ref['indirect'] = {'group_id': 'group'}
                expected.append(ref)
        self.assertEqual(expected, results)
        self.assertEqual(original_grants, grants)
        self.providers.identity_api.list_users_in_group.assert_called_once_with(
            'group'
        )

    def test_caches_each_group_separately(self):
        grants = [
            {'group_id': group_id, 'role_id': role_id, 'project_id': 'project'}
            for group_id in ('group1', 'group2')
            for role_id in ('reader', 'member')
        ]
        lookup = self.providers.identity_api.list_users_in_group
        lookup.side_effect = [[{'id': 'alice'}], [{'id': 'bob'}]]
        results = self.list_effective(grants)
        self.assertEqual(
            ['alice', 'alice', 'bob', 'bob'],
            [ref['user_id'] for ref in results],
        )
        self.assertEqual(
            [mock.call('group1'), mock.call('group2')], lookup.call_args_list
        )

    def test_caches_empty_memberships(self):
        grants = [
            {'group_id': 'group', 'role_id': role_id, 'project_id': 'project'}
            for role_id in ('reader', 'member')
        ]
        self.providers.identity_api.list_users_in_group.return_value = []
        self.assertEqual([], self.list_effective(grants))
        self.providers.identity_api.list_users_in_group.assert_called_once_with(
            'group'
        )

    def test_caches_missing_groups_as_empty(self):
        grants = [
            {'group_id': 'group', 'role_id': role_id, 'project_id': 'project'}
            for role_id in ('reader', 'member')
        ]
        lookup = self.providers.identity_api.list_users_in_group
        lookup.side_effect = exception.GroupNotFound(group_id='group')
        self.assertEqual([], self.list_effective(grants))
        lookup.assert_called_once_with('group')

    def test_does_not_cache_other_errors(self):
        cache = {}
        ref = {
            'group_id': 'group',
            'role_id': 'reader',
            'project_id': 'project',
        }
        self.providers.identity_api.list_users_in_group.side_effect = (
            RuntimeError('backend unavailable')
        )
        self.assertRaises(
            RuntimeError,
            self.manager._expand_indirect_assignment,
            ref,
            group_membership_cache=cache,
        )
        self.assertEqual({}, cache)

    def test_memberships_are_fresh_for_each_calculation(self):
        grants = [
            {'group_id': 'group', 'role_id': role_id, 'project_id': 'project'}
            for role_id in ('reader', 'member')
        ]
        lookup = self.providers.identity_api.list_users_in_group
        lookup.side_effect = [[{'id': 'alice'}], [{'id': 'bob'}]]
        first = self.list_effective(grants)
        second = self.list_effective(grants)
        self.assertEqual(['alice', 'alice'], [ref['user_id'] for ref in first])
        self.assertEqual(['bob', 'bob'], [ref['user_id'] for ref in second])
        self.assertEqual(2, lookup.call_count)

    def test_helper_default_does_not_share_cache(self):
        ref = {
            'group_id': 'group',
            'role_id': 'reader',
            'project_id': 'project',
        }
        lookup = self.providers.identity_api.list_users_in_group
        lookup.side_effect = [[{'id': 'alice'}], [{'id': 'bob'}]]
        first = self.manager._expand_indirect_assignment(ref)
        second = self.manager._expand_indirect_assignment(ref)
        self.assertEqual('alice', first[0]['user_id'])
        self.assertEqual('bob', second[0]['user_id'])
        self.assertEqual(2, lookup.call_count)

    def test_cache_stores_ids_and_results_are_independent(self):
        cache = {}
        ref = {'group_id': 'group', 'role_id': 'reader', 'project_id': 'p1'}
        first = self.manager._expand_indirect_assignment(
            ref, group_membership_cache=cache
        )
        first[0]['role_id'] = 'changed'
        first[0]['indirect']['group_id'] = 'changed'
        second = self.manager._expand_indirect_assignment(
            {'group_id': 'group', 'role_id': 'member', 'project_id': 'p2'},
            group_membership_cache=cache,
        )
        self.assertEqual({'group': ('alice', 'bob')}, cache)
        self.assertEqual('group', first[1]['indirect']['group_id'])
        for result in second:
            self.assertEqual('member', result['role_id'])
            self.assertEqual('p2', result['project_id'])
            self.assertEqual({'group_id': 'group'}, result['indirect'])
        self.providers.identity_api.list_users_in_group.assert_called_once_with(
            'group'
        )

    def test_project_inheritance_reuses_members_but_expands_each_grant(self):
        grants = [
            {'group_id': 'group', 'role_id': 'reader', 'project_id': 'parent'},
            {
                'group_id': 'group',
                'role_id': 'member',
                'project_id': 'parent',
                'inherited_to_projects': 'projects',
            },
        ]
        self.providers.resource_api.list_projects_in_subtree.return_value = [
            {'id': 'child1'},
            {'id': 'child2'},
        ]
        results = self.list_effective(grants)
        self.assertEqual(6, len(results))
        for ref in results[:2]:
            self.assertEqual('reader', ref['role_id'])
            self.assertEqual('parent', ref['project_id'])
            self.assertEqual({'group_id': 'group'}, ref['indirect'])
        for ref, project_id in zip(
            results[2:], ('child1', 'child2', 'child1', 'child2')
        ):
            self.assertEqual('member', ref['role_id'])
            self.assertEqual(project_id, ref['project_id'])
            self.assertEqual(
                {'group_id': 'group', 'project_id': 'parent'}, ref['indirect']
            )
            self.assertNotIn('inherited_to_projects', ref)
        self.providers.identity_api.list_users_in_group.assert_called_once_with(
            'group'
        )

    def test_domain_inheritance_reuses_members_across_roles(self):
        grants = [
            {
                'group_id': 'group',
                'role_id': role_id,
                'domain_id': 'domain',
                'inherited_to_projects': 'projects',
            }
            for role_id in ('reader', 'member')
        ]
        self.providers.resource_api.list_projects_in_domain.return_value = [
            {'id': 'p1'},
            {'id': 'p2'},
        ]
        results = self.list_effective(grants)
        self.assertEqual(8, len(results))
        self.assertEqual(
            ['reader'] * 4 + ['member'] * 4,
            [ref['role_id'] for ref in results],
        )
        for ref in results:
            self.assertEqual(
                {'group_id': 'group', 'domain_id': 'domain'}, ref['indirect']
            )
            self.assertNotIn('domain_id', ref)
            self.assertNotIn('inherited_to_projects', ref)
        self.providers.identity_api.list_users_in_group.assert_called_once_with(
            'group'
        )

    def test_user_filter_does_not_fetch_members(self):
        cache = {}
        ref = {
            'group_id': 'group',
            'role_id': 'reader',
            'project_id': 'parent',
            'inherited_to_projects': 'projects',
        }
        results = self.manager._expand_indirect_assignment(
            ref,
            user_id='alice',
            project_id='child',
            group_membership_cache=cache,
        )
        self.assertEqual(
            [
                {
                    'user_id': 'alice',
                    'role_id': 'reader',
                    'project_id': 'child',
                    'indirect': {'group_id': 'group', 'project_id': 'parent'},
                }
            ],
            results,
        )
        self.assertEqual({}, cache)
        self.providers.identity_api.list_users_in_group.assert_not_called()

    def test_source_group_filter_does_not_expand_members(self):
        grants = [
            {
                'group_id': 'group',
                'role_id': 'reader',
                'domain_id': 'domain',
                'inherited_to_projects': 'projects',
            }
        ]
        self.providers.resource_api.list_projects_in_domain.return_value = [
            {'id': 'project'}
        ]
        results = self.list_effective(grants, source_from_group_ids=['group'])
        self.assertEqual(
            [
                {
                    'group_id': 'group',
                    'role_id': 'reader',
                    'project_id': 'project',
                    'indirect': {'domain_id': 'domain'},
                }
            ],
            results,
        )
        self.providers.identity_api.list_users_in_group.assert_not_called()


class RoleTests:
    def test_get_role_returns_not_found(self):
        self.assertRaises(
            exception.RoleNotFound,
            PROVIDERS.role_api.get_role,
            uuid.uuid4().hex,
        )

    def test_get_unique_role_by_name_returns_not_found(self):
        self.assertRaises(
            exception.RoleNotFound,
            PROVIDERS.role_api.get_unique_role_by_name,
            uuid.uuid4().hex,
        )

    def test_create_duplicate_role_name_fails(self):
        role_id = uuid.uuid4().hex
        role = unit.new_role_ref(id=role_id, name='fake1name')
        PROVIDERS.role_api.create_role(role_id, role)
        new_role_id = uuid.uuid4().hex
        role['id'] = new_role_id
        self.assertRaises(
            exception.Conflict,
            PROVIDERS.role_api.create_role,
            new_role_id,
            role,
        )

    def test_rename_duplicate_role_name_fails(self):
        role_id1 = uuid.uuid4().hex
        role_id2 = uuid.uuid4().hex
        role1 = unit.new_role_ref(id=role_id1, name='fake1name')
        role2 = unit.new_role_ref(id=role_id2, name='fake2name')
        PROVIDERS.role_api.create_role(role_id1, role1)
        PROVIDERS.role_api.create_role(role_id2, role2)
        role1['name'] = 'fake2name'
        self.assertRaises(
            exception.Conflict, PROVIDERS.role_api.update_role, role_id1, role1
        )

    def test_role_crud(self):
        role = unit.new_role_ref()
        role_name = role['name']
        PROVIDERS.role_api.create_role(role['id'], role)
        role_ref = PROVIDERS.role_api.get_role(role['id'])
        role_ref_dict = {x: role_ref[x] for x in role_ref}
        self.assertDictEqual(role, role_ref_dict)

        role_ref = PROVIDERS.role_api.get_unique_role_by_name(role_name)
        self.assertEqual(role['id'], role_ref['id'])

        role['name'] = uuid.uuid4().hex
        updated_role_ref = PROVIDERS.role_api.update_role(role['id'], role)
        role_ref = PROVIDERS.role_api.get_role(role['id'])
        role_ref_dict = {x: role_ref[x] for x in role_ref}
        self.assertDictEqual(role, role_ref_dict)
        self.assertDictEqual(role_ref_dict, updated_role_ref)

        PROVIDERS.role_api.delete_role(role['id'])
        self.assertRaises(
            exception.RoleNotFound, PROVIDERS.role_api.get_role, role['id']
        )

    def test_role_crud_without_description(self):
        role = {
            'id': uuid.uuid4().hex,
            'name': uuid.uuid4().hex,
            'domain_id': None,
            'options': {},
        }
        self.role_api.create_role(role['id'], role)
        role_ref = self.role_api.get_role(role['id'])
        role_ref_dict = {x: role_ref[x] for x in role_ref}
        self.assertIsNone(role_ref_dict['description'])
        role_ref_dict.pop('description')
        self.assertDictEqual(role, role_ref_dict)

        role['name'] = uuid.uuid4().hex
        updated_role_ref = self.role_api.update_role(role['id'], role)
        role_ref = self.role_api.get_role(role['id'])
        role_ref_dict = {x: role_ref[x] for x in role_ref}
        self.assertIsNone(updated_role_ref['description'])
        self.assertDictEqual(role_ref_dict, updated_role_ref)

        self.role_api.delete_role(role['id'])
        self.assertRaises(
            exception.RoleNotFound, self.role_api.get_role, role['id']
        )

    def test_update_role_returns_not_found(self):
        role = unit.new_role_ref()
        self.assertRaises(
            exception.RoleNotFound,
            PROVIDERS.role_api.update_role,
            role['id'],
            role,
        )

    def test_list_roles(self):
        roles = PROVIDERS.role_api.list_roles()
        self.assertEqual(len(default_fixtures.ROLES), len(roles))
        role_ids = {role['id'] for role in roles}
        expected_role_ids = {role['id'] for role in default_fixtures.ROLES}
        self.assertEqual(expected_role_ids, role_ids)

    @unit.skip_if_cache_disabled('role')
    def test_cache_layer_role_crud(self):
        role = unit.new_role_ref()
        role_id = role['id']
        # Create role
        PROVIDERS.role_api.create_role(role_id, role)
        role_ref = PROVIDERS.role_api.get_role(role_id)
        updated_role_ref = copy.deepcopy(role_ref)
        updated_role_ref['name'] = uuid.uuid4().hex
        # Update role, bypassing the role api manager
        PROVIDERS.role_api.driver.update_role(role_id, updated_role_ref)
        # Verify get_role still returns old ref
        self.assertDictEqual(role_ref, PROVIDERS.role_api.get_role(role_id))
        # Invalidate Cache
        PROVIDERS.role_api.get_role.invalidate(PROVIDERS.role_api, role_id)
        # Verify get_role returns the new role_ref
        self.assertDictEqual(
            updated_role_ref, PROVIDERS.role_api.get_role(role_id)
        )
        # Update role back to original via the assignment api manager
        PROVIDERS.role_api.update_role(role_id, role_ref)
        # Verify get_role returns the original role ref
        self.assertDictEqual(role_ref, PROVIDERS.role_api.get_role(role_id))
        # Delete role bypassing the role api manager
        PROVIDERS.role_api.driver.delete_role(role_id)
        # Verify get_role still returns the role_ref
        self.assertDictEqual(role_ref, PROVIDERS.role_api.get_role(role_id))
        # Invalidate cache
        PROVIDERS.role_api.get_role.invalidate(PROVIDERS.role_api, role_id)
        # Verify RoleNotFound is now raised
        self.assertRaises(
            exception.RoleNotFound, PROVIDERS.role_api.get_role, role_id
        )
        # recreate role
        PROVIDERS.role_api.create_role(role_id, role)
        PROVIDERS.role_api.get_role(role_id)
        # delete role via the assignment api manager
        PROVIDERS.role_api.delete_role(role_id)
        # verity RoleNotFound is now raised
        self.assertRaises(
            exception.RoleNotFound, PROVIDERS.role_api.get_role, role_id
        )

    def test_create_role_immutable(self):
        role = unit.new_role_ref()
        role_id = role['id']
        role['options'][ro_opt.IMMUTABLE_OPT.option_name] = True
        role_created = PROVIDERS.role_api.create_role(role_id, role)
        role_via_manager = PROVIDERS.role_api.get_role(role_id)
        self.assertTrue('options' in role_created)
        self.assertTrue('options' in role_via_manager)
        self.assertTrue(
            role_via_manager['options'][ro_opt.IMMUTABLE_OPT.option_name]
        )
        self.assertTrue(
            role_created['options'][ro_opt.IMMUTABLE_OPT.option_name]
        )

    def test_cannot_update_immutable_role(self):
        role = unit.new_role_ref()
        role_id = role['id']
        role['options'][ro_opt.IMMUTABLE_OPT.option_name] = True
        PROVIDERS.role_api.create_role(role_id, role)
        update_role = {'name': uuid.uuid4().hex}
        self.assertRaises(
            exception.ResourceUpdateForbidden,
            PROVIDERS.role_api.update_role,
            role_id,
            update_role,
        )

    def test_cannot_update_immutable_role_while_unsetting_immutable(self):
        role = unit.new_role_ref()
        role_id = role['id']
        role['options'][ro_opt.IMMUTABLE_OPT.option_name] = True
        PROVIDERS.role_api.create_role(role_id, role)
        update_role = {
            'name': uuid.uuid4().hex,
            'options': {ro_opt.IMMUTABLE_OPT.option_name: True},
        }
        self.assertRaises(
            exception.ResourceUpdateForbidden,
            PROVIDERS.role_api.update_role,
            role_id,
            update_role,
        )

    def test_cannot_delete_immutable_role(self):
        role = unit.new_role_ref()
        role_id = role['id']
        role['options'][ro_opt.IMMUTABLE_OPT.option_name] = True
        PROVIDERS.role_api.create_role(role_id, role)
        self.assertRaises(
            exception.ResourceDeleteForbidden,
            PROVIDERS.role_api.delete_role,
            role_id,
        )

    def test_update_role_set_immutable(self):
        role = unit.new_role_ref()
        role_id = role['id']
        PROVIDERS.role_api.create_role(role_id, role)
        update_role = {'options': {ro_opt.IMMUTABLE_OPT.option_name: True}}
        role_via_manager = PROVIDERS.role_api.get_role(role_id)
        self.assertTrue('options' in role_via_manager)
        self.assertFalse(
            ro_opt.IMMUTABLE_OPT.option_name in role_via_manager['options']
        )
        role_update = PROVIDERS.role_api.update_role(role_id, update_role)
        role_via_manager = PROVIDERS.role_api.get_role(role_id)
        self.assertTrue(
            ro_opt.IMMUTABLE_OPT.option_name in role_update['options']
        )
        self.assertTrue(
            role_update['options'][ro_opt.IMMUTABLE_OPT.option_name]
        )
        self.assertTrue(
            ro_opt.IMMUTABLE_OPT.option_name in role_via_manager['options']
        )
        self.assertTrue(
            role_via_manager['options'][ro_opt.IMMUTABLE_OPT.option_name]
        )

    def test_update_role_set_immutable_with_additional_updates(self):
        role = unit.new_role_ref()
        role_id = role['id']
        PROVIDERS.role_api.create_role(role_id, role)
        update_role = {
            'name': uuid.uuid4().hex,
            'options': {ro_opt.IMMUTABLE_OPT.option_name: True},
        }
        role_via_manager = PROVIDERS.role_api.get_role(role_id)
        self.assertTrue('options' in role_via_manager)
        self.assertFalse(
            ro_opt.IMMUTABLE_OPT.option_name in role_via_manager['options']
        )
        role_update = PROVIDERS.role_api.update_role(role_id, update_role)
        role_via_manager = PROVIDERS.role_api.get_role(role_id)
        self.assertEqual(role_update['name'], update_role['name'])
        self.assertEqual(role_via_manager['name'], update_role['name'])
        self.assertTrue(
            ro_opt.IMMUTABLE_OPT.option_name in role_update['options']
        )
        self.assertTrue(
            role_update['options'][ro_opt.IMMUTABLE_OPT.option_name]
        )
        self.assertTrue(
            ro_opt.IMMUTABLE_OPT.option_name in role_via_manager['options']
        )
        self.assertTrue(
            role_via_manager['options'][ro_opt.IMMUTABLE_OPT.option_name]
        )

    def test_update_role_unset_immutable(self):
        role = unit.new_role_ref()
        role_id = role['id']
        role['options'][ro_opt.IMMUTABLE_OPT.option_name] = True
        PROVIDERS.role_api.create_role(role_id, role)
        role_via_manager = PROVIDERS.role_api.get_role(role_id)
        self.assertTrue('options' in role_via_manager)
        self.assertTrue(
            role_via_manager['options'][ro_opt.IMMUTABLE_OPT.option_name]
        )
        update_role = {'options': {ro_opt.IMMUTABLE_OPT.option_name: False}}
        PROVIDERS.role_api.update_role(role_id, update_role)
        role_via_manager = PROVIDERS.role_api.get_role(role_id)
        self.assertTrue('options' in role_via_manager)
        self.assertTrue(
            ro_opt.IMMUTABLE_OPT.option_name in role_via_manager['options']
        )
        self.assertFalse(
            role_via_manager['options'][ro_opt.IMMUTABLE_OPT.option_name]
        )
        update_role = {'options': {ro_opt.IMMUTABLE_OPT.option_name: None}}
        role_updated = PROVIDERS.role_api.update_role(role_id, update_role)
        role_via_manager = PROVIDERS.role_api.get_role(role_id)
        self.assertTrue('options' in role_updated)
        self.assertTrue('options' in role_via_manager)
        self.assertFalse(
            ro_opt.IMMUTABLE_OPT.option_name in role_updated['options']
        )
        self.assertFalse(
            ro_opt.IMMUTABLE_OPT.option_name in role_via_manager['options']
        )
