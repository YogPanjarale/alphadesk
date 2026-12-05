"""Cars plug-in (WP 2B). Dubai market, AED.

Snapshot only: dubizzle, DubiCars and YallaMotor all forbid scraping and have no public API
(docs/research/R3.md). The listings in data/snapshots/car.json are hand-made, with prices set
from dubizzle's public used-car market reports. Planted demo items:
  - demo_bargain: a 2022 Land Cruiser GXR far below its comparables ("leaving the UAE")
  - scam_bait: a too-cheap Patrol whose seller wants a deposit before any viewing
"""
from . import SnapshotSource, register


@register
class CarSource(SnapshotSource):
    asset_type = "car"
    reason = "UAE car sites forbid scraping (R3)"
