"""Container health probe: exit 0 when /api/health answers. Used by the Dockerfile HEALTHCHECK."""

import os
import sys
import urllib.request


def main() -> int:
    port = os.environ.get("APP_PORT", "8080")
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=3) as response:
            return 0 if response.status == 200 else 1
    except Exception:  # noqa: BLE001
        return 1


if __name__ == "__main__":
    sys.exit(main())
