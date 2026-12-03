"""
Some projects such as Tito, Packit, Fedora Review Service, etc operate over
currently active Fedora releases. They either need to manualy define them in
a list or implement a code similar to this.
"""

import itertools
import operator
from typing import Optional

import requests
from munch import Munch
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from fedora_distro_aliases.cache import Cache, SaveLoad

# Bodhi occasionally fails transiently (e.g. with a 502 Bad Gateway) or the
# network connection breaks.  Retry such failures with exponential backoff
# instead of failing right away.
RETRY_ATTEMPTS = 5
RETRY_BACKOFF = 4  # seconds, gives delays 0, 8, 16, 32
RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}
REQUEST_TIMEOUT = 30  # seconds


def _create_session():
    """
    Create a requests session retrying transient Bodhi failures with backoff.
    """
    # Keep the Retry arguments compatible with urllib3 1.x, which is what
    # RHEL/EPEL 8 (1.24) and 9/10 (1.26) provide.  In particular, do not use
    # ``allowed_methods`` or ``backoff_max``; they are only available in
    # newer urllib3 versions.  This library only issues GET requests and GET
    # is retryable by default in all supported urllib3 versions.
    retries = Retry(
        total=RETRY_ATTEMPTS - 1,
        connect=RETRY_ATTEMPTS - 1,
        read=RETRY_ATTEMPTS - 1,
        status=RETRY_ATTEMPTS - 1,
        backoff_factor=RETRY_BACKOFF,
        status_forcelist=RETRYABLE_STATUS_CODES,
        respect_retry_after_header=True,
        # Return the last response so we can raise the usual requests error
        # with the response body and status code after all retries are spent.
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retries)
    session = requests.Session()
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


_SESSION = _create_session()


def _bodhi_get(url, params):
    """
    Perform a Bodhi API request through the retrying session.
    """
    response = _SESSION.get(url, params=params, timeout=REQUEST_TIMEOUT)
    response.raise_for_status()
    return response


def bodhi_active_releases():
    """
    Return all active releases from Bodhi
    https://bodhi.fedoraproject.org
    """
    bodhi_url = "https://bodhi.fedoraproject.org/releases/"
    releases = []
    states = ["current", "pending", "frozen"]

    # Bodhi's API returns results in pages of 20, so we must check if there are
    # additional pages to make sure we don't miss any releases.
    page = 1
    while True:
        response = _bodhi_get(
            bodhi_url,
            params={"state": states, "page": page}
        )
        response_json = response.json()
        releases.extend(response_json["releases"])
        if page == response_json["pages"]:
            break
        page += 1
    return releases


def get_distro_aliases(cache: Optional[SaveLoad] = None):
    """
    Define distribution aliases like `fedora-stable`, `fedora-branched`,
    `epel-all`, and more.
    """
    if cache is True:
        cache = Cache()
    try:
        releases = bodhi_active_releases()
        if cache:
            cache.save(releases)
    except requests.exceptions.RequestException as ex:
        if not cache:
            raise ex
        releases = cache.load()

    distros = [
        Distro.from_bodhi_release(x)
        for x in releases
        if x["name"] != "ELN" and x["state"] != "archived"
    ]
    distros.sort(key=lambda x: float(x.version_number))

    epel = [x for x in distros if x.product == "epel"]
    fedora = [x for x in distros if x.product == "fedora"]

    if fedora:
        # The Fedora with the highest version is "rawhide", but
        # Bodhi always uses release names, and has no concept of "rawhide".
        fedora[-1].update({
            "name": "Rawhide",
            "long_name": "Fedora Rawhide",
            "version": "rawhide",
            "branch": "rawhide",
        })

    if len(fedora) > 1:
        # During the window from branching to the final release, things can get
        # weird. Bodhi can be lying to us. For example, F40 was branched yesterday,
        # therefore Rawhide is F41 now. However bodhi says that Fedora 40 branch is
        # `rawhide` and F41 branch is `f41`.
        if fedora[-2].branch == "rawhide":
            fedora[-2].branch = "f{0}".format(fedora[-2].version)

    fedora_stable = [x for x in fedora if x.state == "current"]
    fedora_devel = [x for x in fedora if x.state in ("pending", "frozen")]

    aliases = {
        "fedora-all": fedora,
        "fedora-stable": fedora_stable,
        "fedora-development": fedora_devel,
        "fedora-latest": fedora_devel[-2:-1] or fedora_stable[-1:],
        "fedora-latest-stable": fedora_stable[-1:],
        "fedora-branched": fedora_stable + fedora_devel[:-1],
        "epel-all": epel,
    }

    # Generate aliases for minor versions of EPEL
    epel_branching = [x for x in epel if x.major_version >= 10]
    key = operator.attrgetter("major_version")
    for majorver, group in itertools.groupby(sorted(epel_branching, key=key), key=key):
        aliases[f"epel-{majorver}-all"] = minors = list(group)
        aliases[f"epel-{majorver}-branched"] = [x for x in minors if "." in x.branch]
        aliases[f"epel-{majorver}"] = [x for x in minors if "." not in x.branch]

    return aliases


class Distro(Munch):
    """
    Represent a single distribution
    """

    @classmethod
    def from_bodhi_release(cls, release):
        """
        Create a `Distro` object from Bodhi `release`
        """
        keys = ["name", "long_name", "version", "state", "branch", "id_prefix"]
        distro = cls({k: release.get(k) for k in keys})
        distro.version_number = release["version"]
        return distro

    @property
    def product(self):
        """
        It is cumbersome to work with `id_prefix` from the outside
        """
        if self.id_prefix == "FEDORA":
            return "fedora"
        if self.id_prefix == "FEDORA-EPEL":
            return "epel"
        return None

    @property
    def namever(self):
        """
        Name and version of this distro, e.g. fedora-rawhide or epel-9
        """
        if self.id_prefix == "FEDORA-EPEL":
            return self.name.lower()
        return self.long_name.lower().replace(" ", "-")

    @property
    def major_version(self):
        """
        Major version number of this distro, e.g. 42 or 10
        """
        return int(self.version_number.split(".")[0])


def filter_distro(aliases, name=None, branch=None, namever=None):
    """
    Filter out a `Distro` from aliases based on its `branch` or `namever` name.
    """
    if not bool(name) ^ bool(branch) ^ bool(namever):
        raise AttributeError(
            "Not possible to filter by multiple values at once"
        )
    for distros in aliases.values():
        for distro in distros:
            if name and distro.name == name:
                return distro
            if branch and distro.branch == branch:
                return distro
            if namever and distro.namever == namever:
                return distro
    return None
