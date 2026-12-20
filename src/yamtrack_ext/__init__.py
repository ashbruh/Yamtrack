"""Extras on top of Yamtrack's official REST API (ashbruh/Yamtrack fork).

Everything lives in this package and is loaded through ``yamtrack_ext.settings``,
so the fork never edits upstream files and syncing with upstream never conflicts.
Endpoints are served under ``/api/ext/v1/`` and authenticate exactly like the
official ``/api/v1/`` (``Authorization: Bearer <token>`` or ``X-API-Key``).
"""

EXT_VERSION = "1.0.0"
