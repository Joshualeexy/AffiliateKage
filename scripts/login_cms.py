#!/usr/bin/env python3
"""
AffiliateKage - Authenticate with Ejiroinspire CMS and save API token to .env
"""

import sys
import os
import getpass
import requests
from pathlib import Path
from dotenv import set_key, load_dotenv

PROJECT_DIR = Path(__file__).resolve().parent.parent
ENV_PATH = PROJECT_DIR / ".env"

load_dotenv(ENV_PATH)
API_URL = os.getenv("API_URL", "https://api.ejiroinspire.com/api/admin")
# Base URL for auth (remove trailing /automation if any)
BASE_ADMIN_URL = API_URL.rstrip("/")
if BASE_ADMIN_URL.endswith("/automation"):
    BASE_ADMIN_URL = BASE_ADMIN_URL[:-11]

def login():
    print("=" * 60)
    print("  AffiliateKage - Connect to Ejiroinspire CMS")
    print("=" * 60)
    print(f"Target CMS: {BASE_ADMIN_URL}")
    print()

    email = os.getenv("CMS_ADMIN_EMAIL")
    if not email:
        email = input("Admin Email: ").strip()

    password = os.getenv("CMS_ADMIN_PASSWORD")
    if not password:
        password = getpass.getpass("Admin Password: ").strip()

    if not email or not password:
        print("Error: Email and password are required.")
        sys.exit(1)

    login_url = f"{BASE_ADMIN_URL}/login"
    print(f"\nAuthenticating with {login_url}...")

    try:
        resp = requests.post(
            login_url,
            json={"email": email, "password": password},
            headers={"Accept": "application/json", "Content-Type": "application/json"},
            timeout=15,
        )

        if resp.status_code == 422:
            print(f"Authentication failed: {resp.json().get('message', 'Invalid credentials.')}")
            sys.exit(1)
        elif resp.status_code != 200:
            print(f"Authentication error ({resp.status_code}): {resp.text}")
            sys.exit(1)

        data = resp.json()
        token = data.get("token")
        user = data.get("user", {})

        if not token:
            print("Error: No token returned in login response.")
            sys.exit(1)

        print(f"✓ Authenticated as: {user.get('name', email)} ({user.get('email', email)})")

        # Save token and API_URL to .env
        set_key(str(ENV_PATH), "API_URL", BASE_ADMIN_URL)
        set_key(str(ENV_PATH), "API_TOKEN", token)

        print(f"✓ Saved API_URL and API_TOKEN to {ENV_PATH}")

        # Verify token by checking categories endpoint
        verify_url = f"{BASE_ADMIN_URL}/categories"
        verify_resp = requests.get(
            verify_url,
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            timeout=10,
        )

        if verify_resp.status_code == 200:
            categories = verify_resp.json().get("data", [])
            print(f"✓ Verified CMS connection! Found {len(categories)} categories.")
            for cat in categories[:5]:
                print(f"   - [{cat.get('id')}] {cat.get('name')}")
        else:
            print(f"Warning: Token verification returned {verify_resp.status_code}: {verify_resp.text}")

        print("\nCMS connection successfully established!")

    except requests.RequestException as e:
        print(f"Network error connecting to CMS: {e}")
        sys.exit(1)

if __name__ == "__main__":
    login()
