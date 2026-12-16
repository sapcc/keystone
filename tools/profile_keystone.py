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

"""Development-only WSGI launcher recording one cProfile file per request."""

import os
from pathlib import Path
import re
import uuid

from werkzeug.middleware.profiler import ProfilerMiddleware


DEFAULT_PROFILE_DIR = (
    Path(__file__).resolve().parent.parent
    / '.devenv'
    / 'state'
    / 'keystone'
    / 'profiles'
)


def profile_filename(environ):
    """Avoid collisions between requests/workers and unsafe request paths."""
    method = re.sub(
        r'[^A-Za-z0-9_-]', '_', environ.get('REQUEST_METHOD', 'UNKNOWN')
    )[:20]
    path = environ.get('PATH_INFO', '').strip('/').replace('/', '.')
    path = re.sub(r'[^A-Za-z0-9_.-]', '_', path).strip('.')[:100] or 'root'
    elapsed = environ['werkzeug.profiler']['elapsed']
    return (
        f'{method}.{path}.{elapsed:.0f}ms.'
        f'{os.getpid()}.{uuid.uuid4().hex}.prof'
    )


def wrap_application(application, profile_dir=None):
    """Profile every request, including response iteration, without a filter."""
    if profile_dir is None:
        profile_dir = os.environ.get(
            'KEYSTONE_PROFILE_DIR', DEFAULT_PROFILE_DIR
        )
    directory = Path(profile_dir).expanduser().resolve()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    return ProfilerMiddleware(
        application,
        profile_dir=str(directory),
        filename_format=profile_filename,
        stream=None,
    )


def initialize_public_application():
    """Wrap the fully initialized application, including Keystone middleware."""
    from keystone.server import wsgi

    application = wsgi.initialize_public_application()
    application.wsgi_app = wrap_application(application.wsgi_app)
    return application
