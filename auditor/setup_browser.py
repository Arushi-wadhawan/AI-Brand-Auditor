"""Install the Chromium build Playwright needs into the project's .playwright-browsers folder.

    python -m auditor.setup_browser
"""

from __future__ import annotations

import os
import subprocess
import sys

from auditor.browser import use_project_browsers


def main() -> int:
    use_project_browsers()
    target = os.environ["PLAYWRIGHT_BROWSERS_PATH"]
    print(f"Installing Chromium into {target}")
    return subprocess.call([sys.executable, "-m", "playwright", "install", "chromium"])


if __name__ == "__main__":
    sys.exit(main())
