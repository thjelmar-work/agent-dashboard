"""PyInstaller entry point: runs winapp.main() from the project folder's modules."""
import sys

import winapp

if __name__ == "__main__":
    sys.exit(winapp.main(sys.argv[1:]))
