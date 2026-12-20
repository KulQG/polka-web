import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().with_name("_polka")))
from server import application
