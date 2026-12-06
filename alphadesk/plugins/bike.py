"""Motorbikes plug-in (WP 5E, decision D3: bike = motorbikes). Dubai market, AED.

Snapshot only, like cars: dubizzle and the other UAE vehicle sites forbid scraping (docs/research/R3.md).
data/snapshots/bike.json uses the car snapshot format (make, model, trim, year, mileage_km, ...), so the
Scout and the Appraiser treat bikes like cars. Planted demo items:
  - demo_bargain: a 2022 BMW R 1250 GS Adventure at AED 42,000 vs ~65,000 for 5 others ("leaving UAE")
  - scam_bait: a too-cheap Harley Street Glide "I am in Oman, pay the shipping deposit"
"""
from . import SnapshotSource, register


@register
class BikeSource(SnapshotSource):
    asset_type = "bike"
    reason = "UAE vehicle sites forbid scraping (R3)"
