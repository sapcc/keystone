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

import os
from pathlib import Path
import pstats
import tempfile
import unittest
from unittest import mock

from werkzeug.test import Client
from werkzeug.wrappers import Response

from tools import profile_keystone


class ProfileKeystoneTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name) / 'profiles'

    def test_profiles_every_path_and_preserves_responses(self):
        def application(environ, start_response):
            status = (
                '400 Bad Request'
                if environ['PATH_INFO'] == '/error'
                else '200 OK'
            )
            start_response(status, [('X-Test', 'preserved')])
            yield environ['PATH_INFO'].encode()

        client = Client(
            profile_keystone.wrap_application(application, self.directory),
            Response,
        )
        for path, status in (
            ('/v3/role_assignments?effective&include_names=true', 200),
            ('/v3/auth/tokens', 200),
            ('/error', 400),
        ):
            response = client.get(path)
            self.assertEqual(status, response.status_code)
            self.assertEqual('preserved', response.headers['X-Test'])
            self.assertEqual(path.split('?')[0].encode(), response.data)

        profiles = list(self.directory.glob('*.prof'))
        self.assertEqual(3, len(profiles))
        for path in profiles:
            stats = pstats.Stats(str(path))
            self.assertTrue(
                any(key[2] == 'application' for key in stats.stats)
            )
            # Query strings, credentials, and headers are not filename inputs.
            self.assertNotIn('effective', path.name)
            self.assertNotIn('include_names', path.name)

    def test_repeated_requests_have_separate_profiles(self):
        def application(environ, start_response):
            start_response('200 OK', [])
            return [b'ok']

        client = Client(
            profile_keystone.wrap_application(application, self.directory),
            Response,
        )
        client.get('/v3/role_assignments')
        client.get('/v3/role_assignments')
        self.assertEqual(2, len(list(self.directory.glob('*.prof'))))

    def test_profiles_iteration_and_closes_response(self):
        closed = []

        def produce_body():
            try:
                yield b'first'
                yield b'second'
            finally:
                closed.append(True)

        def application(environ, start_response):
            start_response('200 OK', [])
            return produce_body()

        client = Client(
            profile_keystone.wrap_application(application, self.directory),
            Response,
        )
        self.assertEqual(b'firstsecond', client.get('/').data)
        self.assertEqual([True], closed)
        stats = pstats.Stats(str(next(self.directory.glob('*.prof'))))
        self.assertTrue(any(key[2] == 'produce_body' for key in stats.stats))

    def test_environment_overrides_output_directory(self):
        with mock.patch.dict(
            os.environ, {'KEYSTONE_PROFILE_DIR': str(self.directory)}
        ):
            middleware = profile_keystone.wrap_application(mock.Mock())
        self.assertTrue(self.directory.is_dir())
        self.assertEqual(
            str(self.directory.resolve()), middleware._profile_dir
        )
        self.assertIsNone(middleware._stream)

    def test_filename_is_safe_and_unique(self):
        environ = {
            'REQUEST_METHOD': 'GET/../',
            'PATH_INFO': '/../../some/path?unsafe=' + 'x' * 300,
            'werkzeug.profiler': {'elapsed': 12.5},
        }
        first = profile_keystone.profile_filename(environ)
        second = profile_keystone.profile_filename(environ)
        self.assertNotEqual(first, second)
        self.assertNotIn('/', first)
        self.assertNotIn('?', first)
        self.assertLess(len(first), 200)
        self.assertTrue(first.endswith('.prof'))


if __name__ == '__main__':
    unittest.main()
