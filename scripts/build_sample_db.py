"""Build the sample database:  python scripts/build_sample_db.py"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from askdb.db import build_sample_db, connect_readonly, schema_text  # noqa: E402

if __name__ == "__main__":
    path = build_sample_db()
    con = connect_readonly(path)
    print(f"Built {path}\n")
    print(schema_text(con))
    con.close()
