import sys

sys.path.insert(0, "/opt/firewall/src")

from skill_worker.firewall import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
