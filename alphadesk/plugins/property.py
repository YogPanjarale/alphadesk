"""Property plug-in (WP 2B). Dubai market, AED, apartments for sale.

Snapshot only, until R1 (WP 1C) finds an allowed live source. The big Dubai portals are not
scraped. Dubai Land Department transaction data (open data) may later serve as sold-price
comparables for the Appraiser; that belongs to R1/R4 and WP 3B.

The listings in data/snapshots/property.json are hand-made. Planted demo items:
  - demo_bargain: "the cheap flat" from the demo (SPEC §10), a JVC 1-bed far below its comparables
  - scam_bait: a Downtown flat with "no viewings, pay a deposit to reserve" (breaks the starting
    rule "never pay before viewing", SPEC §2)
"""
from . import SnapshotSource, register


@register
class PropertySource(SnapshotSource):
    asset_type = "property"
    reason = "no allowed live source yet (R1 pending)"
