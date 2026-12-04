# ==============================================================================
# File: scrapers/models.py
# ==============================================================================

from dataclasses import dataclass
from typing import List, Optional, Union


@dataclass
class CalendarEvent:
    time: str
    currency: str
    impact: str  # contoh: High, Medium, Low
    event_name: str
    actual: Optional[str] = None
    forecast: Optional[str] = None
    previous: Optional[str] = None
    country: Optional[str] = None
    surprise_score: Optional[float] = None


@dataclass
class ScrapedNews:
    title: str
    url: str
    source: str
    timestamp: Optional[str] = None
    summary: Optional[str] = None
    full_content: Optional[str] = None
    metadata_json: Optional[str] = None
    impact: Optional[str] = None
    sentiment: Optional[str] = None
    key_data_point: Optional[str] = None
    currency_tags_hint: Optional[str] = None


@dataclass
class ScrapedTweet:
    id: str
    username: str
    content: str
    url: str
    timestamp: str
    is_retweet: bool = False
    retweet_context: Optional[str] = None
    media_urls: Optional[List[str]] = None
    tweet_id: Optional[str] = None
    is_pinned: bool = False


@dataclass
class FedProbability:
    target_range: str
    probability: float
    action: str
    prior_1d: Optional[float] = None
    prior_1w: Optional[float] = None
    prior_1m: Optional[float] = None


@dataclass
class FedMeeting:
    meeting_date: str
    current_rate_ref: Union[float, str]
    probabilities: List[FedProbability]
    most_likely: str


class ScraperFetchError(RuntimeError):
    """Raised when an upstream scraper fails to fetch or parse required data."""


class ScraperRateLimitError(ScraperFetchError):
    """Raised when an upstream endpoint rate-limits (HTTP 429) or returns an anti-bot challenge."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 429,
        is_antibot_challenge: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.is_antibot_challenge = is_antibot_challenge
        self.is_rate_limited = True
