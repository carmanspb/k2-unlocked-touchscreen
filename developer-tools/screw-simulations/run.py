#!/usr/bin/env python3
"""Compatibility launcher; feature verification lives with the feature."""
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from features.bed_screw_adjust.verification.run_simulations import *

if __name__ == '__main__':
    from features.bed_screw_adjust.verification.run_simulations import main
    main()
