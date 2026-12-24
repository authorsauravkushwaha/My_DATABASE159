import json
import os
import smtplib

import pytest
from fastapi import HTTPException

from app import otp_delivery


def test_file_delivery_is_explicit_development_only_and_private(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OTP_DELIVERY", "file")
    monkeypatch.setenv("APP_ENV", "production")
    with pytest.raises(HTTPException) as error:
        otp_delivery.send_otp("customer@example.com", "123456", "challenge", "signup", "project")
    assert error.value.status_code == 503
    assert not (tmp_path / ".kestrel").exists()
    monkeypatch.setenv("APP_ENV", "development")
    otp_delivery.send_otp("customer@example.com", "123456", "challenge", "signup", "project")
    path = tmp_path / ".kestrel/otp-outbox.ndjson"
    assert json.loads(path.read_text())["code"] == "123456"
    assert os.stat(path).st_mode & 0o777 == 0o600


def test_smtp_requires_tls_and_does_not_fall_back_to_file(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OTP_DELIVERY", "smtp")
    monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("SMTP_FROM", "noreply@example.com")
    monkeypatch.delenv("SMTP_SSL", raising=False)
    calls = []

    class SMTP:
        def __init__(self, host, port, timeout):
            calls.append((host, port, timeout))

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def starttls(self, context):
            calls.append("tls")

        def send_message(self, message):
            calls.append(message)

    monkeypatch.setattr(smtplib, "SMTP", SMTP)
    otp_delivery.send_otp("customer@example.com", "123456", "challenge", "signup", "project")
    assert calls[0] == ("smtp.example.com", 587, 10)
    assert calls[1] == "tls" and calls[2]["To"] == "customer@example.com"

    def fail(*args, **kwargs):
        raise OSError("unreachable")

    monkeypatch.setattr(smtplib, "SMTP", fail)
    with pytest.raises(HTTPException) as error:
        otp_delivery.send_otp("customer@example.com", "123456", "challenge", "signup", "project")
    assert error.value.status_code == 503
    assert not (tmp_path / ".kestrel").exists()


def test_missing_email_delivery_fails_closed(monkeypatch):
    monkeypatch.delenv("OTP_DELIVERY", raising=False)
    monkeypatch.delenv("SMTP_HOST", raising=False)
    monkeypatch.delenv("SMTP_FROM", raising=False)
    assert otp_delivery.delivery_mode() == "unconfigured"
    with pytest.raises(HTTPException):
        otp_delivery.ensure_delivery()
