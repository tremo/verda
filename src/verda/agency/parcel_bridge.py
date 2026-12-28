"""Read-only parcel transport. No login material leaves Chrome: a closed session is reopened by the owner's own login app, asked for once.

A parcel asked by number and the administrative lists come from the national geodata platform (ucbp.tucbs.gov.tr) first: the same TKGM record
under the same numbers. TKGM's own service is asked only when the platform gives no answer. A point (the road check) exists only at TKGM."""
import json
import os
from pathlib import Path
import re
import subprocess
import time
import urllib.error

from verda.agency.registry import ResourceBlocked, TransientToolError
from verda.agency.tkgm import BASE, BrowserTkgmFetcher


def bridge_path():
    return Path(os.environ.get('VERDA_PARCEL_CLI') or Path(__file__).resolve().parents[4] / 'tkgm-giris/verda-parsel')


def title(kind):
    """The platform writes the parcel's kind in capitals, TKGM's own service as "185 Ağaçlı Zeytinlik"; the readers know the second."""
    lower = str(kind or '').replace('İ', 'i').replace('I', 'ı').lower()
    return re.sub(r'(^|\s)([^\w\s]*)(\w)', lambda m: m[1] + m[2] + ('İ' if m[3] == 'i' else m[3].upper()), lower) or None


class RegionFetcher:
    PLATFORM_REST = 600      # seconds the platform is left alone after it gave no answer
    LOGIN_WAIT = 350         # the login app ends by itself within 330 s

    def __init__(self, tkgm=True, login=False):
        self.login = login                 # may the owner's login app be asked to open the platform (at most once)?
        self.login_status = None
        self.tkgm = tkgm                   # False: TKGM is stopped, so only the platform may be asked
        self.asked = {'ucbp': 0, 'tkgm': 0}
        self.platform_down, self.rest_until = None, 0.0
        self.cli = bridge_path()
        self.browser = None
        self.checked = False

    def command(self, *args):
        try:
            result = subprocess.run([str(self.cli), *args], capture_output=True, text=True, timeout=40)
        except (OSError, subprocess.TimeoutExpired):
            raise TransientToolError('parcel_bridge_unavailable') from None
        if result.returncode:
            reason = result.stderr.strip()
            if reason in ('AUTH_REQUIRED', 'HTTP_401'):
                raise ResourceBlocked('tkgm_login_required')
            if reason == 'TKGM_BLOCKED' or re.fullmatch(r'HTTP_(403|429)(_(QUOTA|RATE_LIMIT|EXPIRED))?', reason):
                raise ResourceBlocked('tkgm_extension_blocked_' + reason)
            if reason == 'HTTP_404':
                raise urllib.error.HTTPError(BASE + '/' + args[-1], 404, 'Not Found', None, None)
            if reason == 'INVALID_REQUEST' and args[0] == 'lookup':
                return None  # 1.5.1 only implements session checks and navigation
            if re.fullmatch(r'HTTP_[0-9]{3}|REQUEST_FAILED|EXTENSION_OFFLINE|BRIDGE_ERROR|INVALID_RESPONSE', reason):
                raise TransientToolError('parcel_bridge_' + reason)
            raise TransientToolError('parcel_bridge_request_failed')
        return result.stdout

    def open_platform(self):
        """Ask the owner's login app once; its own limits (3 a day, never on a locked Mac) decide. -> is the platform open now?"""
        app = self.cli.parent / 'tkgm-ac'
        if not self.login or self.login_status or not app.is_file():
            return False
        try:
            done = subprocess.run([str(app), 'platform'], capture_output=True, text=True, timeout=self.LOGIN_WAIT)
            self.login_status = (done.stderr.strip().splitlines() or ['NO_RESULT'])[-1]
            return done.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            self.login_status = 'APP_ERROR'
            return False

    def platform(self, path):
        """The platform's answer in TKGM's shape, or None when it has none."""
        if time.monotonic() < self.rest_until or not self.cli.is_file():
            return None
        numbers = re.fullmatch(r'parsel/(\d+)/(\d+)/(\d+)', path)
        try:
            result = subprocess.run([str(self.cli), *(('query-ucbp', *numbers.groups()) if numbers else ('list', path))],
                                    capture_output=True, text=True, timeout=120)
            reason = (result.stderr.strip().splitlines() or ['NO_REASON'])[-1] if result.returncode else None
            data = None if reason else json.loads(result.stdout)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            reason, data = 'UCBP_BRIDGE', None
        if reason == 'PARCEL_NOT_FOUND':
            self.asked['ucbp'] += 1
            raise urllib.error.HTTPError(BASE + '/' + path, 404, 'Not Found', None, None)
        if reason == 'UCBP_LOGIN' and self.open_platform():
            return self.platform(path)
        if reason:
            self.platform_down = reason
            if reason not in ('UCBP_MISMATCH', 'UCBP_NO_BOUNDARY', 'UCBP_NOT_LISTED'):      # those speak about one record, not the source
                self.rest_until = time.monotonic() + self.PLATFORM_REST
            return None
        self.asked['ucbp'] += 1
        if not numbers:
            return data
        return {'type': 'Feature', 'geometry': data.get('geometry'),
                'properties': {'mahalleId': data.get('neighborhoodId'), 'adaNo': data.get('ada'), 'parselNo': data.get('parcel'),
                               'alan': data.get('area'), 'nitelik': title(data.get('propertyType')), 'source': 'ucbp'}}

    def __call__(self, url):
        if not url.startswith(BASE + '/'):
            raise ValueError('unexpected TKGM origin')
        path = url[len(BASE)+1:].lower().rstrip('/')
        if not re.fullmatch(r'parsel/(?:\d{1,10}/\d{1,10}/\d{1,10}|\d{2}\.\d{7}/\d{2}\.\d{7})|idariyapi/(?:illiste|(?:ilceliste|mahalleliste)/\d{1,10})', path):
            raise ValueError('unexpected TKGM path')
        if '.' not in path:
            found = self.platform(path)
            if found is not None:
                return found
        if not self.tkgm:
            raise ResourceBlocked('ucbp_unavailable:' + str(self.platform_down))
        self.asked['tkgm'] += 1
        if not self.checked:
            if self.cli.is_file():
                self.command('status')
            else:
                self.browser = BrowserTkgmFetcher()
            self.checked = True
        if not self.browser:
            raw = self.command('lookup', path)
            if raw is not None:
                try:
                    data = json.loads(raw)
                except ValueError:
                    raise TransientToolError('invalid_extension_payload') from None
                if path.startswith('parsel/') and (not isinstance(data, dict) or data.get('type') != 'Feature' or not data.get('properties')):
                    raise TransientToolError('invalid_parcel_payload')
                return data
            self.browser = BrowserTkgmFetcher()
        return self.browser(url)

    def close(self):
        if self.browser:
            self.browser.close()
