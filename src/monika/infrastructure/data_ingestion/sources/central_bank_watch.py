# ==============================================================================
# File: data_sources/central_bank_watch.py
# ==============================================================================

"""
Fetcher Ekspektasi Keputusan Suku Bunga & Kurva Yield Bank Sentral Global (Async).

Mengambil probabilitas perubahan suku bunga masa depan (Hike %, Hold %, Cut %),
suku bunga saat ini, dan jadwal rapat bank sentral berikutnya dari:
  - https://centralbank.watch/ (Fed, ECB, BoE, BoJ, RBA)
  - https://centralbank.watch/tools/yield-curve/ (Sovereign curves 2Y & 10Y)

Sumber data agregat ini tidak memerlukan browser headless (pure HTTP aiohttp).
"""

import asyncio
import logging
import re
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional

import lxml.etree as lxml_etree
import lxml.html as lxml_html
from dateutil import parser as date_parser
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from monika.core.primitives import clock
from monika.infrastructure.llm.rate_limiting.http_retry import fetch_with_retry
from monika.infrastructure.database.models import BondYieldData, CentralBankRateExpectation, InterestRate
from monika.infrastructure.database.safe_ops import safe_commit

logger = logging.getLogger("TradingAgent.CentralBankWatch")

CBW_BASE_URL = "https://centralbank.watch/"
CBW_YIELD_URL = "https://centralbank.watch/tools/yield-curve/"

# Pemetaan class HTML kartu ke kode bank sentral standar
CARD_CLASS_TO_BANK = {
    "fed": "FED",
    "ecb": "ECB",
    "boe": "BOE",
    "boj": "BOJ",
    "rba": "RBA",
}

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}


def _cbw_parse_html(html: str) -> Optional[lxml_html.HtmlElement]:
    try:
        parser = lxml_html.HTMLParser(no_network=True, collect_ids=False)
        doc = lxml_html.fromstring(html, parser=parser)
        if doc.tag.lower() not in ("html", "body"):
            wrapper = lxml_html.Element("body")
            wrapper.append(doc)
            return wrapper
        return doc
    except lxml_etree.ParserError, ValueError:
        return None


def _cbw_text(el: lxml_html.HtmlElement) -> str:
    return "".join(el.itertext()).strip()


def _parse_cbw_expectations_html(html: str) -> list[dict[str, Any]]:
    doc = _cbw_parse_html(html)
    if doc is None:
        return []

    parsed: list[dict[str, Any]] = []
    cards = doc.xpath(".//div[contains(concat(' ', normalize-space(@class), ' '), ' cb-card ')]")
    for cls_key, bank_code in CARD_CLASS_TO_BANK.items():
        try:
            card = next((c for c in cards if cls_key in (c.get("class") or "")), None)
            if card is None:
                continue

            m_date_els = card.xpath(".//p[contains(concat(' ', normalize-space(@class), ' '), ' cb-meeting-date ')]")
            m_date_str = _cbw_text(m_date_els[0]) if m_date_els else "N/A"

            rate_els = card.xpath(".//p[contains(concat(' ', normalize-space(@class), ' '), ' current-rate ')]")
            cur_rate = 0.0
            if rate_els:
                rate_m = re.search(r"([\d\.]+)%", "".join(rate_els[0].itertext()))
                if rate_m:
                    cur_rate = float(rate_m.group(1))

            prob_disp = card.xpath(".//div[contains(concat(' ', normalize-space(@class), ' '), ' prob-display ')]")
            probs = {"hike": 0.0, "hold": 0.0, "cut": 0.0}
            if prob_disp:
                for item in prob_disp[0].xpath(
                    ".//div[contains(concat(' ', normalize-space(@class), ' '), ' prob-item ')]"
                ):
                    text = _cbw_text(item)
                    val_m = re.search(r"([\d\.]+)%", text)
                    val = float(val_m.group(1)) if val_m else 0.0
                    if "Hike" in text:
                        probs["hike"] = val
                    elif "No Change" in text or "Hold" in text:
                        probs["hold"] = val
                    elif "Cut" in text:
                        probs["cut"] = val

            parsed.append(
                {
                    "bank": bank_code,
                    "meeting_date": m_date_str,
                    "current_rate": cur_rate,
                    "prob_hike": probs["hike"],
                    "prob_hold": probs["hold"],
                    "prob_cut": probs["cut"],
                }
            )
        except Exception as bank_err:
            logger.warning(f"Error parsing card {cls_key} ({bank_code}): {bank_err}")
    return parsed


def _parse_cbw_yields_html(html: str) -> Optional[dict[str, float]]:
    doc = _cbw_parse_html(html)
    if doc is None:
        return None
    tables = doc.xpath(".//table")
    if not tables:
        return None
    table = tables[0]
    tbodies = table.xpath("./tbody")
    container = tbodies[0] if tbodies else table
    yields_found: dict[str, float] = {}

    for row in container.xpath(".//tr"):
        tds = row.xpath(".//td")
        if len(tds) < 5:
            continue
        country_text = "".join(tds[0].itertext()).lower()
        try:
            y2_str = _cbw_text(tds[3])
            y10_str = _cbw_text(tds[4])
            y2 = float(y2_str) if y2_str and y2_str != "-" else None
            y10 = float(y10_str) if y10_str and y10_str != "-" else None
            prefix: Optional[str] = None
            if "united states" in country_text:
                prefix = "US"
            elif "eurozone" in country_text or "germany" in country_text:
                prefix = "DE"
            elif "united kingdom" in country_text:
                prefix = "UK"
            elif "australia" in country_text:
                prefix = "AU"
            elif "japan" in country_text:
                prefix = "JP"
            if prefix is not None:
                if y2 is not None:
                    yields_found[f"{prefix}_2Y"] = y2
                if y10 is not None:
                    yields_found[f"{prefix}_10Y"] = y10
        except Exception as row_err:
            logger.debug(f"CentralBankWatch: Lewati baris yield {country_text}: {row_err}")

    return yields_found


class CentralBankWatchFetcher:
    """
    Fetcher ekspektasi suku bunga & sovereign bond yields untuk 5 bank sentral utama.
    Berjalan cepat tanpa browser headless via HTTP async retry.
    """

    _sovereign_yields_cache: tuple[float, Dict[str, float]] = (0.0, {})

    def __init__(self, session: AsyncSession):
        self.session = session

    async def fetch_expectations(self) -> Dict[str, Dict[str, Any]]:
        """
        Mengambil probabilitas suku bunga (Hike, Hold, Cut) & tanggal rapat berikutnya.
        Menyimpan ke CentralBankRateExpectation dan mengupdate InterestRate.next_meeting_date.
        """
        html = await fetch_with_retry(
            CBW_BASE_URL,
            headers=DEFAULT_HEADERS,
            response_type="text",
            timeout=15,
            max_retries=2,
            base_delay=0.5,
        )
        if not html or not isinstance(html, str):
            logger.warning("CentralBankWatch: Gagal mengambil HTML ekspektasi suku bunga")
            return {}

        parsed_cards = await asyncio.to_thread(_parse_cbw_expectations_html, html)
        extracted: Dict[str, Dict[str, Any]] = {}
        now_utc = clock.now()

        for bank_data in parsed_cards:
            bank_code = bank_data["bank"]
            m_date_str = bank_data["meeting_date"]
            cur_rate = bank_data["current_rate"]
            probs = {
                "hike": bank_data["prob_hike"],
                "hold": bank_data["prob_hold"],
                "cut": bank_data["prob_cut"],
            }
            try:
                # Simpan ke tabel CentralBankRateExpectation (dengan deduplikasi untuk mencegah bloat)
                latest_exp = (
                    await self.session.execute(
                        select(CentralBankRateExpectation)
                        .where(CentralBankRateExpectation.bank == bank_code)
                        .order_by(CentralBankRateExpectation.fetched_at.desc(), CentralBankRateExpectation.id.desc())
                        .limit(1)
                    )
                ).scalar_one_or_none()

                if (
                    latest_exp
                    and latest_exp.meeting_date == m_date_str
                    and abs((latest_exp.current_rate or 0.0) - cur_rate) < 1e-4
                    and abs((latest_exp.prob_hike or 0.0) - probs["hike"]) < 1e-4
                    and abs((latest_exp.prob_hold or 0.0) - probs["hold"]) < 1e-4
                    and abs((latest_exp.prob_cut or 0.0) - probs["cut"]) < 1e-4
                ):
                    latest_exp.fetched_at = now_utc
                else:
                    record = CentralBankRateExpectation(
                        bank=bank_code,
                        meeting_date=m_date_str,
                        current_rate=cur_rate,
                        prob_hike=probs["hike"],
                        prob_hold=probs["hold"],
                        prob_cut=probs["cut"],
                        source="centralbank.watch",
                        fetched_at=now_utc,
                    )
                    self.session.add(record)

                extracted[bank_code] = bank_data

                # Upsert policy rate dan next_meeting_date pada InterestRate
                parsed_dt = None
                if m_date_str and m_date_str != "N/A":
                    try:
                        parsed_dt = date_parser.parse(m_date_str)
                        if parsed_dt.tzinfo is None:
                            parsed_dt = parsed_dt.replace(tzinfo=timezone.utc)
                    except Exception as parse_err:
                        logger.debug(f"Gagal parse tanggal rapat {m_date_str} untuk {bank_code}: {parse_err}")

                try:
                    latest_rate_res = await self.session.execute(
                        select(InterestRate)
                        .where(InterestRate.bank == bank_code)
                        .order_by(InterestRate.effective_date.desc(), InterestRate.id.desc())
                        .limit(1)
                    )
                    rate_row = latest_rate_res.scalar_one_or_none()
                    if rate_row is None:
                        # Buat record baru jika bank belum ada di tabel InterestRate (e.g. RBA)
                        if cur_rate > 0.0:
                            new_rate = InterestRate(
                                bank=bank_code,
                                rate_percent=cur_rate,
                                effective_date=now_utc,
                                next_meeting_date=parsed_dt,
                            )
                            self.session.add(new_rate)
                    else:
                        if parsed_dt:
                            rate_row.next_meeting_date = parsed_dt
                        if cur_rate > 0.0 and abs(rate_row.rate_percent - cur_rate) > 1e-4:
                            # Suku bunga berubah: insert baris baru untuk menjaga histori audit
                            new_rate = InterestRate(
                                bank=bank_code,
                                rate_percent=cur_rate,
                                effective_date=now_utc,
                                next_meeting_date=parsed_dt,
                            )
                            self.session.add(new_rate)
                except Exception as ir_err:
                    logger.warning(f"Gagal sinkronisasi InterestRate untuk {bank_code}: {ir_err}")

            except Exception as bank_err:
                logger.warning(f"Error saving CBW expectation ({bank_code}): {bank_err}")

        if extracted:
            await safe_commit(self.session, label="CentralBankWatch.expectations")
            logger.info(f"CentralBankWatch: Berhasil simpan ekspektasi untuk {list(extracted.keys())}")

        return extracted

    async def fetch_sovereign_yields(self, force: bool = False, cache_ttl_sec: float = 0.0) -> Dict[str, float]:
        """
        Mengambil yield obligasi sovereign 2Y & 10Y dari tabel Sovereign Yield Curve Monitor.
        Menyimpan record DE_2Y, DE_10Y, UK_2Y, UK_10Y, AU_2Y, AU_10Y, JP_2Y, JP_10Y, US_2Y, US_10Y ke BondYieldData.
        """
        if (
            not force
            and cache_ttl_sec > 0
            and (time.time() - self._sovereign_yields_cache[0]) < cache_ttl_sec
            and self._sovereign_yields_cache[1]
        ):
            logger.debug(
                f"CentralBankWatch: Menggunakan data kurva yield sovereign dari cache recente (< {cache_ttl_sec:.0f}s)"
            )
            return dict(self._sovereign_yields_cache[1])

        html = await fetch_with_retry(
            CBW_YIELD_URL,
            headers=DEFAULT_HEADERS,
            response_type="text",
            timeout=15,
            max_retries=2,
            base_delay=0.5,
        )
        if not html or not isinstance(html, str):
            logger.warning("CentralBankWatch: Gagal mengambil HTML kurva yield sovereign")
            return {}

        yields_found = await asyncio.to_thread(_parse_cbw_yields_html, html)
        if yields_found is None:
            logger.warning("CentralBankWatch: Tabel yield tidak ditemukan di halaman yield-curve")
            return {}

        now_utc = clock.now()
        today_date = now_utc.replace(hour=0, minute=0, second=0, microsecond=0)

        for ct, y_val in yields_found.items():
            exists_q = await self.session.execute(
                select(BondYieldData)
                .where(BondYieldData.country_tenor == ct)
                .where(BondYieldData.date == today_date)
                .limit(1)
            )
            existing_rec = exists_q.scalar_one_or_none()
            if existing_rec:
                existing_rec.yield_percent = y_val
            else:
                self.session.add(
                    BondYieldData(
                        country_tenor=ct,
                        date=today_date,
                        yield_percent=y_val,
                    )
                )

        if yields_found:
            CentralBankWatchFetcher._sovereign_yields_cache = (time.time(), dict(yields_found))
            await safe_commit(self.session, label="CentralBankWatch.yields")
            logger.info(f"CentralBankWatch: Berhasil simpan kurva yield: {yields_found}")

        return yields_found

    async def fetch_all(self, cache_ttl_sec: float = 300.0) -> Dict[str, Any]:
        """Menjalankan pengambilan ekspektasi suku bunga dan sovereign yield sekaligus."""
        exp = await self.fetch_expectations()
        yld = await self.fetch_sovereign_yields(cache_ttl_sec=cache_ttl_sec)
        return {
            "expectations": exp,
            "yields": yld,
        }
