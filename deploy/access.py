"""Set the Shermos pilot roster on the server. Replaces the previous roster."""
import argparse
import os
from pathlib import Path
import re
import subprocess
import tempfile


def phone(value):
    digits = re.sub(r"[ +()-]", "", value)
    if not re.fullmatch(r"[1-9][0-9]{6,14}", digits):
        raise argparse.ArgumentTypeError("Expected international number with country code")
    return digits


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner", type=phone, action="append", required=True)
    parser.add_argument("--master", type=phone, action="append", default=[])
    parser.add_argument("--client", type=phone, action="append", default=[])
    parser.add_argument("--public", action="store_true", help="Respond to all private chats")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    env = root / ".env"
    lines = env.read_text().splitlines()
    values = dict(line.split("=", 1) for line in lines if "=" in line and not line.startswith("#"))
    staff = {*args.owner, *args.master}
    if staff.intersection(args.client) or values["WAHA_PHONE"] in staff.union(args.client):
        parser.error("Use separate company, staff and test client numbers")
    roster = {
        "OWNER_NUMBERS": ",".join(dict.fromkeys(args.owner)),
        "MANAGER_WHATSAPP_NUMBERS": ",".join(sorted(staff)),
        "WAHA_AUDIENCE": "*" if args.public else ",".join(args.client),
    }
    keep = [line for line in lines if line.partition("=")[0] not in roster]
    with tempfile.NamedTemporaryFile(mode="w", dir=root / "data", delete=False) as file:
        file.write("\n".join(keep + [f"{key}={value}" for key, value in roster.items()]) + "\n")
    os.replace(file.name, env)
    subprocess.run([str(root / "deploy/dc"), "up", "-d", "--no-deps", "api", "worker", "projects"], check=True)


if __name__ == "__main__":
    main()
