import argparse
import asyncio
import json
import secrets
import time
import tomllib
from getpass import getpass
from pathlib import Path
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import HTTPException, Request, Response
from .storage import savePrivateJson

hasher = PasswordHasher()
cookie = "wad_admin"

def loadAdmins(path: Path):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

def adminLogin(app, path: Path, lifetime: int, origins: set):
    logins = {}
    attempts = []
    dummyHash = hasher.hash(secrets.token_urlsafe(32))
    verification = asyncio.Semaphore(2)

    def authenticated(request):
        token = request.cookies.get(cookie)
        if token not in logins:
            return False
        name, passwordHash, expires = logins[token]
        if expires <= time.monotonic() or loadAdmins(path).get(name) != passwordHash:
            del logins[token]
            return False
        return True

    @app.post("/login")
    async def login(data: dict, request: Request, response: Response):
        origin = request.headers.get("origin")
        if origin not in origins:
            raise HTTPException(403, "Invalid origin.")
        name, password = data.get("username"), data.get("password")
        if not isinstance(name, str) or not isinstance(password, str) or len(name) > 64 or len(password) > 1024:
            raise HTTPException(400, "Invalid credentials.")
        now = time.monotonic()
        address = request.client.host
        attempts[:] = [item for item in attempts if now - item[0] < 60]
        if len(attempts) >= 100 or sum(ip == address or user == name for _, ip, user in attempts) >= 5:
            raise HTTPException(429, "Too many login attempts. Try again in a minute.")
        attempt = (now, address, name)
        attempts.append(attempt)
        passwordHash = loadAdmins(path).get(name)
        try:
            async with verification:
                await asyncio.to_thread(hasher.verify, passwordHash or dummyHash, password)
        except VerifyMismatchError:
            raise HTTPException(401, "Invalid username or password.")
        if not passwordHash:
            raise HTTPException(401, "Invalid username or password.")
        if attempt in attempts:
            attempts.remove(attempt)
        for token, (_, _, expires) in list(logins.items()):
            if expires <= now:
                del logins[token]
        logins.pop(request.cookies.get(cookie), None)
        token = secrets.token_urlsafe(32)
        logins[token] = (name, passwordHash, now + lifetime)
        response.set_cookie(cookie, token, max_age=lifetime, httponly=True, samesite="strict",
                            secure=origin.startswith("https://"))
        return {"username": name}

    @app.post("/logout")
    async def logout(request: Request, response: Response):
        if request.headers.get("origin") not in origins:
            raise HTTPException(403, "Invalid origin.")
        logins.pop(request.cookies.get(cookie), None)
        response.delete_cookie(cookie)

    return authenticated

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Manage WAD administrators.")
    parser.add_argument("action", choices=("set", "remove", "list"))
    parser.add_argument("username", nargs="?")
    args = parser.parse_args()
    directory = Path(__file__).parent
    with (directory / "config.toml").open("rb") as file:
        path = directory / tomllib.load(file)["storage"]["adminsPath"]
    if path.resolve().is_relative_to((directory / "frontend").resolve()):
        parser.error("Store administrator credentials outside the frontend directory.")
    admins = loadAdmins(path)
    name = args.username
    if args.action == "list":
        for username in sorted(admins):
            print(username)
    else:
        if not name or len(name) > 64 or not name.isprintable() or name.strip() != name:
            parser.error("Enter a username of 1–64 characters without surrounding whitespace.")
        if args.action == "remove":
            if name not in admins:
                parser.error("Unknown administrator.")
            del admins[name]
        else:
            password = getpass(f"New password for {name}: ")
            if not 15 <= len(password) <= 1024:
                parser.error("Use 15–1024 characters.")
            if password != getpass("Repeat password: "):
                parser.error("Passwords do not match.")
            admins[name] = hasher.hash(password)
        savePrivateJson(path, admins)
        print(f"Updated {path}")
