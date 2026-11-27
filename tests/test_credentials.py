from datetime import datetime, timedelta, timezone
import json

import pytest

from asset_intelligence import core, credentials


class StoreError(Exception):
    pass


class FakeStore:
    CRED_TYPE_GENERIC = 1
    CRED_PERSIST_LOCAL_MACHINE = 2
    record = None

    def CredWrite(self, record, flags):
        self.record = record

    def CredRead(self, name, kind, flags):
        if self.record is None:
            raise StoreError()
        assert name == self.record["TargetName"]
        assert kind == self.record["Type"]
        return self.record


def test_credential_store_roundtrip_and_expiry(monkeypatch):
    store = FakeStore()
    monkeypatch.setattr(credentials, "_windows_store", lambda: (store, StoreError))
    token = "sample-test-token-without-live-access"
    now = datetime.now(timezone.utc)
    assert credentials.read_pinterest_token() == ""
    credentials.write_pinterest_token(token, now + timedelta(hours=1))
    assert store.record["Persist"] == FakeStore.CRED_PERSIST_LOCAL_MACHINE
    assert credentials.read_pinterest_token() == token
    with pytest.raises(ValueError, match="到期时间"):
        credentials.write_pinterest_token(token, now - timedelta(hours=1))
    store.record["CredentialBlob"] = json.dumps({
        "token": token, "expires_at": (now - timedelta(hours=1)).isoformat(),
    }).encode()
    assert credentials.read_pinterest_token() == ""


def test_environment_overrides_local_credential(monkeypatch):
    monkeypatch.setattr(core, "read_pinterest_token", lambda: "stored-token")
    monkeypatch.delenv("PINTEREST_ACCESS_TOKEN", raising=False)
    assert core.Settings.from_env().pinterest_token == "stored-token"
    monkeypatch.setenv("PINTEREST_ACCESS_TOKEN", " environment-token ")
    assert core.Settings.from_env().pinterest_token == "environment-token"
