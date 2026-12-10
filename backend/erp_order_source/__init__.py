"""Opt-in ERP original-order source. Mounting alone performs no database I/O."""
import os

from .config import read_config


def mount_erp_order_source_if_enabled(api_router, db, env=None):
    config = read_config(os.environ if env is None else env)
    if config is None:
        return False
    from .metadata import MongoSourceMetadata
    from .routes import make_erp_order_source_router
    from .service import OriginalSourceService
    api_router.include_router(make_erp_order_source_router(
        OriginalSourceService(db, config), MongoSourceMetadata(db)))
    return True
