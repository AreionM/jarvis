"""Secrets live in Windows Credential Manager via keyring, never in files or env vars.

Deliberately not ANTHROPIC_API_KEY as an environment variable: Claude Code would
pick that up and bill your coding to the API instead of your subscription.
"""

from __future__ import annotations

import getpass

import keyring
from keyring.errors import KeyringError, PasswordDeleteError

SERVICE = "jarvis"

KEYS = {
    "anthropic_api_key": "Claude API key (from your personal Claude Console account)",
    "spotify_client_id": "Spotify app Client ID (from the Spotify Developer Dashboard)",
}

# Only needed if you pick that cloud voice (`jarvis keys`: press Enter to skip).
OPTIONAL = {
    "elevenlabs_api_key": "ElevenLabs API key (optional, for the ElevenLabs voice)",
    "cartesia_api_key": "Cartesia API key (optional, for the Cartesia voice)",
    "todoist_api_token": "Todoist API token (optional, for 'feature idea' by voice)",
    "discord_client_id": "Discord app Application ID (optional, for the Discord link)",
    "discord_client_secret": "Discord app Client Secret (optional, for the Discord link)",
}

# Written by Jarvis itself (not asked for by `jarvis keys`).
INTERNAL = {
    "spotify_refresh_token": "Spotify sign-in, saved by `jarvis tool spotify login`",
    "discord_refresh_token": "Discord sign-in, saved by `jarvis discord login`",
}


def _check(name: str) -> None:
    if name not in KEYS and name not in OPTIONAL and name not in INTERNAL:
        raise KeyError(name)


def get(name: str) -> str | None:
    _check(name)
    return keyring.get_password(SERVICE, name)


def put(name: str, value: str) -> None:
    _check(name)
    keyring.set_password(SERVICE, name, value)


def delete(name: str) -> None:
    _check(name)
    try:
        keyring.delete_password(SERVICE, name)
    except PasswordDeleteError:
        pass


def is_set(name: str) -> bool:
    return bool(get(name))


def forget_all() -> int:
    """Delete everything Jarvis stored in Credential Manager (keys and sign-ins). Returns how many
    were there. Used when Jarvis is uninstalled, so no key outlives the program."""
    count = 0
    for name in (*KEYS, *OPTIONAL, *INTERNAL):
        try:
            if keyring.get_password(SERVICE, name):
                keyring.delete_password(SERVICE, name)
                count += 1
        except KeyringError:  # includes PasswordDeleteError: keep going so no other key survives
            pass
    return count


def setup_interactive() -> None:
    """Prompt for each key without echoing it, and store it in Credential Manager."""
    print("Jarvis key setup. Input is hidden; nothing is printed or written to disk.\n")
    for name, label in {**KEYS, **OPTIONAL}.items():
        status = "set" if is_set(name) else "not set"
        print(f"{label}: currently {status}.")
        value = getpass.getpass("  Paste new value (Enter to keep, '-' to delete): ").strip()
        if value == "-":
            try:
                keyring.delete_password(SERVICE, name)
                print("  Deleted.\n")
            except PasswordDeleteError:
                print("  Nothing to delete.\n")
        elif value:
            keyring.set_password(SERVICE, name, value)
            print("  Saved.\n")
        else:
            print("  Kept.\n")
    print("Done. Stored under 'jarvis' in Windows Credential Manager.")
