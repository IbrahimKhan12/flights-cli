"""fast-flights with its page parser replaced in memory. Import fast_flights only through here.

The pinned release has four defects that break or skew fares, so its parser gets one itinerary at a time:
  1  it reads only payload[3] "Other flights", not payload[2] "Top flights"
  2  one itinerary that it cannot read, like "Price unavailable" (k[1] is None), fails the whole page
  3  an unserved route raises instead of returning [], and so does missing metadata in payload[7][1]
  4  a CAPTCHA page crashes with AttributeError; _parse raises BotChallenge
"""

import json

from fast_flights import FlightQuery, FlightsNotFound, Passengers, create_query, fetcher, get_flights, parser  # noqa: F401  re-exports


class BotChallenge(Exception):
    """Google served a CAPTCHA, a bot check or a rate limit instead of results."""


def _parse(html):
    """Google's raw list for each itinerary on the page."""
    if "captcha" in html[:4000].lower() or "solveSimpleChallenge" in html:
        raise BotChallenge("google served a bot-check page; back off and retry")
    script = parser.LexborHTMLParser(html).css_first(r"script.ds\:1")
    if script is None:
        raise BotChallenge("no ds:1 payload in response; likely a bot-check page")
    data = script.text().split("data:", 1)[1].rsplit(",", 1)[0]
    if data.endswith("errorHasStatus: true"):
        raise FlightsNotFound("no flights found; received error")
    payload = json.loads(data)
    if len(payload) < 4:  # a route without flights still has both result lists, as null
        raise BotChallenge("google sent an error in place of results; it limits this client")
    return [k for bucket in payload[2:4] if bucket is not None and bucket[0] for k in bucket[0]]


def itinerary(k):
    """fast-flights' reading of one raw itinerary, or None when it has no price."""
    try:
        k[1][0][1]
    except (TypeError, IndexError):
        return None
    page = [None, None, None, [[k]], None, None, None, [None, [[], []]]]
    return parser.parse_js(f"data:{json.dumps(page)},")[0]


fetcher.parse = _parse  # fetcher imported parse by name
