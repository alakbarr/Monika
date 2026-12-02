# ==============================================================================
# File: scrapers/news/rss_oil_energy.py
# ==============================================================================

"""Crude oil, OPEC+, and global energy supply RSS scraper (OilPrice, EIA Today in Energy, Rigzone)."""

from monika.infrastructure.data_ingestion.scrapers.news.rss_base import RssBaseScraper


class OilEnergyRssScraper(RssBaseScraper):
    def __init__(self):
        super().__init__(
            source_name="oil_energy",
            feed_url="https://oilprice.com/rss/main",
            extra_feed_urls=(
                "https://www.eia.gov/rss/todayinenergy.xml",
                "https://www.rigzone.com/news/rss/rigzone_latest.aspx",
            ),
            stale_threshold_days=14,
        )
