"""Outbound JSON from public feeds and user-configured blockchain nodes."""
import json
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def urlopen(request, timeout):
    target = request.full_url if isinstance(request, Request) else request
    parts = urlsplit(target)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("Ange en HTTP- eller HTTPS-adress.")
    return build_opener(NoRedirect()).open(request, timeout=timeout)


def read_json(response, *, limit=4_000_000, **options):
    try:
        data = response.read(limit + 1)
        if len(data) > limit:
            raise ValueError("För stort svar.")
        return json.loads(data, **options)
    except RecursionError:
        raise ValueError("Ogiltigt svar.") from None
