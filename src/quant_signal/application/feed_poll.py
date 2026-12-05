"""One guarded feed request, shared by the media feeds and the regulator feeds.

The caller charges the request against its budget first (``news_feeds.charge_attempt``) and
records the outcome afterwards (``news_feeds.after_attempt``); this is the part in between:
a conditional request whose failure is classified instead of raised. A refusal or bot-check
page (``blocked``) backs the feed off for hours; any other failure (``error``) for one poll
interval; neither is ever retried in a loop.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from quant_signal.application.news_feeds import FeedSpec
from quant_signal.domain.media import FeedState
from quant_signal.infrastructure.providers.news import FeedBlocked, FeedPoll

logger = logging.getLogger(__name__)


@dataclass
class PollResult:
    status: str = "ok"
    http: int | None = None
    items: list[Any] = field(default_factory=list)
    etag: str | None = None
    last_modified: str | None = None


async def guarded_poll(
    fetch: Callable[[str | None, str | None], Awaitable[FeedPoll]],
    spec: FeedSpec,
    state: FeedState,
    backoff: timedelta,
    *,
    log: logging.Logger = logger,
    label: str = "news feed",
) -> PollResult:
    """Run ``fetch(etag, last_modified)`` with the validators ``state`` holds.

    ``status`` is ``ok``, ``not_modified``, ``blocked`` or ``error``. Validators of a
    successful answer are the new ones (a server that stopped sending them must not be asked
    with the old ones); after a failure the old ones are kept.
    """
    result = PollResult(etag=state.etag, last_modified=state.last_modified)
    try:
        poll = await fetch(state.etag, state.last_modified)
    except FeedBlocked as error:
        result.status, result.http = "blocked", error.http
        log.warning(
            "%s %s refused us (%s): leaving it alone for %.0f h",
            label,
            spec.url,
            error,
            backoff.total_seconds() / 3600,
        )
        return result
    except Exception as error:
        result.status = "error"
        result.http = getattr(error, "http", None)
        log.warning("%s %s failed: %s", label, spec.url, error)
        return result
    result.http, result.items = poll.http, poll.items
    if poll.not_modified:
        result.status = "not_modified"
    else:
        result.etag, result.last_modified = poll.etag, poll.last_modified
    return result
