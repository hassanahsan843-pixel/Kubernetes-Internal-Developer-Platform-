"""Made-up secrets, and the careless ways in which programs print them."""

import json
import secrets
import string

LETTERS = string.ascii_letters + string.digits


def random(length, letters=LETTERS):
    return "".join(secrets.choice(letters) for _ in range(length))


def made_up():
    """Values in the shape of real secrets. None of them opens anything."""
    return {
        "GitHub token": f"ghp_{random(36)}",
        "GitHub fine-grained token": f"github_pat_{random(60)}",
        "AWS key": f"AKIA{random(16, string.ascii_uppercase + string.digits)}",
        "login token": f"eyJ{random(20)}.eyJ{random(30)}.{random(40)}",
        "password": random(18),
        "password in an address": random(16),
        "header": random(30),
        "private key": random(64),
    }


def print_lines(values, mark):
    return [
        f"{mark} calling with {values['GitHub token']} and {values['GitHub fine-grained token']}",
        json.dumps({"level": "ERROR", "message": f"{mark} key {values['AWS key']}",
                    "exception": f"login token {values['login token']}"}),
        json.dumps({"message": f"{mark} settings", "password": values["password"]}),
        f"{mark} postgres://app:{values['password in an address']}@db:5432/app",
        f"{mark} Authorization: Bearer {values['header']}",
        f"-----BEGIN PRIVATE KEY-----\n{values['private key']}\n-----END PRIVATE KEY-----",
    ]  # fmt: skip


def span_attributes(values):
    return {f"note{i}": line for i, line in enumerate(print_lines(values, "note"))} | {
        "url.query": f"password={values['password']}",
        "http.request.header.cookie": values["header"],
    }


def leaks(text, values):
    return [name for name, value in values.items() if value in text]
