"""Entry point of SaveHop.exe. Double-click opens the GUI; arguments work like the CLI."""

import sys

from savehop.cli import main

if __name__ == "__main__":
    code = main()
    if len(sys.argv) == 1 and code:
        input("Press Enter to close this window.")  # keep an error readable after a double-click
    sys.exit(code)
