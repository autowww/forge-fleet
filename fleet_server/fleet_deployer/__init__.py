"""Standalone next-gen Fleet deploy control plane.

fleet-deployer inventories opted-in apps, queues multi-host plans, and
executes channel-specific deploys. Existing Market Studio and managed-service
rollout routes stay independent until an app is migrated into this catalog.
"""

from fleet_server.fleet_deployer.catalog import load_catalog, seed_catalog
from fleet_server.fleet_deployer.http import handle

__all__ = ["handle", "load_catalog", "seed_catalog"]
