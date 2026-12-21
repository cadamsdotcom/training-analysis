"""Read KEY=VALUE lines from .env next to the scripts (stdlib only)."""
import os
import sys


def load_dotenv(path=os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")):
    """Read KEY=VALUE lines from .env next to this script. Variables already set in the
    environment win. Values are never printed."""
    if not os.path.exists(path):
        return
    if os.stat(path).st_mode & 0o077:
        print(f"Note: {path} is readable by other users; `chmod 600 {path}` keeps the API key private.", file=sys.stderr)
    for line in open(path):
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.removeprefix("export ").split("=", 1)
        k, v = k.strip(), v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
            v = v[1:-1]
        os.environ.setdefault(k, v)


