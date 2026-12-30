"""Read-only parcel transport. No login material leaves Chrome: a closed session is reopened by the owner's own login app, asked for once.

A parcel asked by number and the administrative lists come from the national geodata platform (ucbp.tucbs.gov.tr) first: the same TKGM record
under the same numbers. TKGM is asked only for what the platform cannot give (the owner, 30 Dec 2026): a point (the road check), or a record the
platform itself does not hold in full. A platform that is silent or closed for the moment is waited for, never replaced by TKGM."""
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


LOGIN_WAIT = 350         # the login app ends by itself within 330 s
LOGIN_WORDS = {'mac_locked': 'Mac kilitli olduğu için otomatik giriş yapılamadı', 'daily_limit': 'günlük giriş hakkı dolmuştu',
               'too_soon': 'az önce başka bir giriş denenmişti', 'APP_BUSY': 'giriş uygulaması o sırada başka bir siteyi açıyordu'}


def open_site(site, *, cli=None):
    """Ask the owner's own login app to open a site ('tkgm', 'platform', 'says') with the owner's e-Devlet account. Its limits (3 logins a day for
    all sites, never on a locked Mac) decide. -> its one-word status; 'READY' when the site is open."""
    app = Path(cli or bridge_path()).parent / 'tkgm-ac'
    if not app.is_file():
        return 'NO_LOGIN_APP'
    try:
        done = subprocess.run([str(app), *([] if site == 'tkgm' else [site])], capture_output=True, text=True, timeout=LOGIN_WAIT)
    except (OSError, subprocess.TimeoutExpired):
        return 'APP_ERROR'
    said = (done.stderr.strip().splitlines() or ['NO_RESULT'])[-1]
    return said if done.returncode or said == 'READY' else 'NO_RESULT'


def login_words(status):
    """The login app's status in the owner's words."""
    return LOGIN_WORDS.get(status, f"otomatik giriş olmadı ({status or 'denenmedi'})")


def title(kind):
    """The platform writes the parcel's kind in capitals, TKGM's own service as "185 Ağaçlı Zeytinlik"; the readers know the second."""
    lower = str(kind or '').replace('İ', 'i').replace('I', 'ı').lower()
    return re.sub(r'(^|\s)([^\w\s]*)(\w)', lambda m: m[1] + m[2] + ('İ' if m[3] == 'i' else m[3].upper()), lower) or None


class RegionFetcher:
    PLATFORM_REST = 600      # seconds the platform is left alone after it gave no answer
    PLATFORM_GAP = 30        # seconds between two questions: at 10 s it fell silent after 3 answers, at 20 s after 6, at 30 s never in 20 (31 Dec 2026)
    PAUSES = (60, 120, 300)  # the round's waits before the same question is asked again when the platform was silent all the same
    platform_asked = None    # when this process last asked it, whichever fetcher did
    RECORD_GAPS = ('UCBP_MISMATCH', 'UCBP_NO_BOUNDARY', 'UCBP_NOT_LISTED')       # these speak about one record, not the source: only TKGM can have it
    TKGM_SESSION = 1800      # a TKGM session that closes again within this time is not reopened: something else is wrong

    def __init__(self, tkgm=True, login=False, sleep=time.sleep):
        self.sleep = sleep
        self.pauses = self.PAUSES if login else ()     # only the nightly round has the time
        self.login = login                 # may the owner's login app be asked to open a closed session?
        self.login_status = None           # what it said about the platform (asked at most once)
        self.tkgm_login, self.tkgm_opened = None, 0.0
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
        """Ask the owner's login app once. -> is the platform open now?"""
        if not self.login or self.login_status or not (self.cli.parent / 'tkgm-ac').is_file():
            return False
        self.login_status = open_site('platform', cli=self.cli)
        return self.login_status == 'READY'

    def ask_tkgm(self, *args):
        """A question to TKGM through the extension. A closed session is reopened by the login app when that is allowed: a TKGM session lasts about
        an hour, so a long run meets this more than once; a refusal, or a session that closes again at once, ends it."""
        try:
            return self.command(*args)
        except ResourceBlocked as closed:
            if str(closed) != 'tkgm_login_required' or not self.login or self.tkgm_login not in (None, 'READY') \
                    or self.tkgm_opened and time.monotonic() - self.tkgm_opened < self.TKGM_SESSION:
                raise
        self.tkgm_login = open_site('tkgm', cli=self.cli)
        if self.tkgm_login != 'READY':
            raise ResourceBlocked('tkgm_login_required')
        self.tkgm_opened = time.monotonic()
        return self.command(*args)

    def ask_platform(self, *args):
        """One question to the platform, at its pace. -> (answer, None) or (None, reason)"""
        if RegionFetcher.platform_asked is not None:
            wait = RegionFetcher.platform_asked + self.PLATFORM_GAP - time.monotonic()
            if wait > 0:
                self.sleep(wait)
        RegionFetcher.platform_asked = time.monotonic()
        try:
            result = subprocess.run([str(self.cli), *args], capture_output=True, text=True, timeout=120)
            if result.returncode:
                return None, (result.stderr.strip().splitlines() or ['NO_REASON'])[-1]
            return json.loads(result.stdout), None
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return None, 'UCBP_BRIDGE'

    def platform(self, path):
        """The platform's answer in TKGM's shape, or None when it has none. Silence is waited out; a refusal (403, 429) is not asked again."""
        if time.monotonic() < self.rest_until or not self.cli.is_file():
            return None
        numbers = re.fullmatch(r'parsel/(\d+)/(\d+)/(\d+)', path)
        question = ('query-ucbp', *numbers.groups()) if numbers else ('list', path)
        data, reason = self.ask_platform(*question)
        for pause in self.pauses:
            if reason != 'UCBP_OFFLINE':
                break
            self.sleep(pause)
            data, reason = self.ask_platform(*question)
        if reason == 'PARCEL_NOT_FOUND':
            self.asked['ucbp'] += 1
            raise urllib.error.HTTPError(BASE + '/' + path, 404, 'Not Found', None, None)
        if reason == 'UCBP_LOGIN' and self.open_platform():
            return self.platform(path)
        if reason:
            self.platform_down = reason
            if reason not in self.RECORD_GAPS:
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
        # A numbered question stays with the platform (the owner, 30 Dec 2026): what it did not answer now is asked there in the next round. On
        # 29 Dec 2026 such a question went to TKGM instead, met TKGM's stop and closed the road check with it. Points are TKGM's alone and go on.
        waits = '.' not in path and self.cli.is_file() and self.platform_down not in self.RECORD_GAPS
        if not self.tkgm or waits:
            why = 'ucbp_unavailable:' + str(self.platform_down)
            raise TransientToolError(why, self.PAUSES[0]) if self.tkgm else ResourceBlocked(why)       # a single lookup is asked again by the queue
        self.asked['tkgm'] += 1
        if not self.checked:
            if self.cli.is_file():
                self.ask_tkgm('status')
            else:
                self.browser = BrowserTkgmFetcher()
            self.checked = True
        if not self.browser:
            raw = self.ask_tkgm('lookup', path)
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
