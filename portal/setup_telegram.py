"""Register the HTTPS webhook from a trusted local shell."""
import argparse
import getpass
import json
import os
import re
from urllib.error import URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("site", help="Public HTTPS origin of UniJarvis")
    origin = urlparse(parser.parse_args().site)
    if origin.scheme != "https" or not origin.hostname or origin.username or origin.path not in ("", "/") or origin.query or origin.fragment:
        parser.error("Provide the public HTTPS origin, without a path.")
    token = os.getenv("TELEGRAM_BOT_TOKEN") or getpass.getpass("Telegram bot token: ")
    secret = os.getenv("TELEGRAM_WEBHOOK_SECRET") or getpass.getpass("Webhook secret from Render: ")
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token) or not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", secret):
        parser.error("Invalid bot token or webhook secret format.")
    request = Request(
        "https://api.telegram.org/bot" + token + "/setWebhook",
        data=json.dumps({
            "url": f"https://{origin.netloc}/telegram", "secret_token": secret,
            "allowed_updates": ["message"], "max_connections": 4,
        }).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urlopen(request, timeout=15) as result:
            if not json.load(result).get("ok"):
                raise SystemExit("Telegram rejected webhook registration.")
    except URLError:
        raise SystemExit("Webhook registration failed. Check the token and public HTTPS origin.") from None
    print("Telegram webhook registered.")


if __name__ == "__main__":
    main()

