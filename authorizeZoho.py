import os
import requests
from dotenv import load_dotenv


def auth() -> str:
    load_dotenv()

    refresh_token = os.getenv("ZOHO_REFRESH_TOKEN")
    client_id = os.getenv("ZOHO_CLIENT_ID")
    client_secret = os.getenv("ZOHO_CLIENT_SECRET")

    missing = [
        name
        for name, value in {
            "ZOHO_REFRESH_TOKEN": refresh_token,
            "ZOHO_CLIENT_ID": client_id,
            "ZOHO_CLIENT_SECRET": client_secret,
        }.items()
        if not value
    ]

    if missing:
        raise RuntimeError(f"Missing required environment variables: {', '.join(missing)}")

    token_resp = requests.post(
        "https://accounts.zoho.eu/oauth/v2/token",
        params={
            "refresh_token": refresh_token,
            "client_id": client_id,
            "client_secret": client_secret,
            "grant_type": "refresh_token",
        },
        timeout=100,
    )
    print(token_resp.text)

    if token_resp.status_code != 200:
        raise RuntimeError(
            f"Failed to obtain Zoho access token: "
            f"{token_resp.status_code} {token_resp.text}"
        )

    access_token = token_resp.json().get("access_token")

    if not access_token:
        raise RuntimeError(f"Zoho token response did not contain access_token: {token_resp.text}")

    return access_token


if __name__ == "__main__":
    print(auth())