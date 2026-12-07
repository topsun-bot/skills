"""One-command local deployment; Python is the only prerequisite."""
import sys
from pathlib import Path

if sys.version_info < (3, 10):
    print('需要 Python 3.10 或以上版本。', file=sys.stderr)
    raise SystemExit(1)
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent / 'scripts'))
from deploy import main

if __name__ == '__main__':
    raise SystemExit(main())
