"""Businesses-for-sale plug-in (WP 5E). Dubai local businesses (cafés, salons, restaurants, trading
companies...), AED.

Snapshot only: the Dubai business-for-sale portals have no public API and we don't scrape them
(AGENTS.md rule 2). The listings in data/snapshots/business.json are hand-made, fictional samples.
Each has `category`, `area` and `annual_net_profit_aed`; the Appraiser values a business as a
multiple of its annual net profit (like price per sq ft for property). Planted demo items:
  - demo_bargain: a JLT specialty café at 1.5x its profit, vs about 2.5x for 6 similar cafés (~40% below)
  - scam_bait: a Downtown restaurant "owner abroad, pay a reservation fee before you see the books"
"""
from . import SnapshotSource, register


@register
class BusinessSource(SnapshotSource):
    asset_type = "business"
    reason = "business-for-sale portals have no API and are not scraped"
