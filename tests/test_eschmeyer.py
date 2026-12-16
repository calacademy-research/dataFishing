"""Tests of the Eschmeyer module and its ECoF Data API client.

The offline tests replay a recorded API response (tests/fixtures) and need no
key. The live test at the end runs only when ECOF_API_KEY is set; it sends one
request for one name.

    pip install -e . pytest
    pytest tests/test_eschmeyer.py
"""

import asyncio
import json
import os

import pytest

from dataFishing.apis import ecof_api
from dataFishing.apis.ecof_api import EcofApiError, EcofClient, USER_AGENT
from dataFishing.apis.eschmeyer import (COLUMN_ORDER, FIELDS, eschmeyer_taxonomy,
                                        get_eschmeyer_data_batch, lookup_rows)

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "names_match_records.json")
with open(FIXTURE, encoding="utf-8") as f:
    RECORDED = json.load(f)
RECORDED_ROWS = {row["input"]: row for row in RECORDED["results"]}

HEADERS = {"X-RateLimit-Limit": "60", "X-RateLimit-Remaining": "59",
           "X-RateLimit-Reset": "1797411420", "X-Records-Counted": "3"}


class FakeResponse:
    def __init__(self, status, body, headers=None):
        self.status_code = status
        self.ok = status < 400
        self._body = body
        self.headers = dict(HEADERS if headers is None else headers)
        self.text = json.dumps(body)
        self.url = "https://example.invalid/v1/names/match"

    def json(self):
        return self._body


class FakeSession:
    """Answers names/match from the recorded response; or replays a queue of responses."""

    def __init__(self, queue=None):
        self.headers = {}
        self.calls = []
        self.queue = list(queue or [])

    def request(self, method, url, timeout=None, params=None, json=None):
        self.calls.append({"method": method, "url": url, "params": params, "json": json,
                           "headers": dict(self.headers)})
        if self.queue:
            return self.queue.pop(0)
        if url.endswith("/v1/me"):
            return FakeResponse(200, {"tier": "researcher",
                                      "last_30_days": {"records_remaining": 4900}})
        results = []
        for name in json["names"]:
            row = RECORDED_ROWS.get(name, {"input": name, "matches": [], "records": []})
            results.append(row)
        return FakeResponse(200, {"results": results})


@pytest.fixture
def no_sleep(monkeypatch):
    slept = []
    monkeypatch.setattr(ecof_api.time, "sleep", lambda s: slept.append(s))
    return slept


def client(session):
    return EcofClient(key="ecof_test", url="https://example.invalid", session=session)


def test_valid_species_row():
    rows = lookup_rows(["Alepes kleinii"], client(FakeSession()), verbose=False)
    row = rows[0]
    assert row["Species_Name"] == "Alepes kleinii"
    assert row["Status"] == "Valid"
    assert row["Accepted_Name"] == "Alepes kleinii"
    assert row["Accepted_Author_Year"] == "(Bloch 1793)"
    assert row["Original_Genus"] == "Scomber"
    assert row["Original_Epithet"] == "kleinii"
    assert row["Original_Author_Year"] == "Bloch [M. E.] 1793"
    assert row["Family"] == "Carangidae"
    assert row["Subfamily"] == "Caranginae"
    assert row["Habitat"] == "marine"
    assert row["Type_Locality"] == "Malabar coast, India"
    assert row["Type_Specimens"] == "ZMB 1580"
    assert row["Synonyms_Count"] == "11"
    assert row["Raw_Text"].startswith("kleinii, Scomber Bloch [M. E.] 1793:86 [ref. 4868]")


def test_author_without_parentheses_is_kept():
    # The page parser read the accepted name only when its author was in parentheses.
    row = lookup_rows(["Sebastes caurinus"], client(FakeSession()), verbose=False)[0]
    assert row["Accepted_Name"] == "Sebastes caurinus"
    assert row["Accepted_Author_Year"] == "Richardson 1844"


def test_unknown_name_and_one_word_name():
    session = FakeSession()
    rows = lookup_rows(["Notarealname fishus", "Salmo"], client(session), verbose=False)
    assert rows[0] == dict(rows[0], Status="-", Family="-", Synonyms_Count="0", Raw_Text="-")
    assert rows[1]["Species_Name"] == "Salmo" and rows[1]["Status"] == "-"
    assert [c["json"]["names"] for c in session.calls] == [["Notarealname fishus"]]


def test_key_in_header_only_and_named_user_agent():
    session = FakeSession()
    lookup_rows(["Alepes kleinii"], client(session), verbose=False)
    call = session.calls[0]
    assert call["headers"]["X-API-Key"] == "ecof_test"
    assert call["headers"]["User-Agent"] == USER_AGENT
    assert USER_AGENT.startswith("dataFishing-ecof/") and USER_AGENT.endswith("(ECoF Data API)")
    assert "ecof_test" not in call["url"] and "ecof_test" not in json.dumps(call["params"])
    assert call["url"] == "https://example.invalid/v1/names/match"
    assert call["params"] == {"include": "records"}


def test_names_sent_200_to_a_request_in_order():
    session = FakeSession()
    names = [f"Genus species{i}" for i in range(450)]
    rows = lookup_rows(names, client(session), verbose=False)
    assert [len(c["json"]["names"]) for c in session.calls] == [200, 200, 50]
    assert [r["Species_Name"] for r in rows] == names


def test_duplicate_names_sent_once():
    session = FakeSession()
    rows = lookup_rows(["Alepes kleinii", " Alepes kleinii "], client(session), verbose=False)
    assert session.calls[0]["json"]["names"] == ["Alepes kleinii"]
    assert rows[0]["Status"] == rows[1]["Status"] == "Valid"


def test_missing_key(monkeypatch):
    monkeypatch.delenv("ECOF_API_KEY", raising=False)
    with pytest.raises(EcofApiError, match="ECOF_API_KEY is not set"):
        EcofClient(session=FakeSession())


def test_rejected_key_stops_with_api_message():
    body = {"error": {"code": "key_unknown", "message": "The API key is not known."}}
    session = FakeSession([FakeResponse(401, body, {})])
    with pytest.raises(EcofApiError) as e:
        lookup_rows(["Alepes kleinii"], client(session), verbose=False)
    assert "key_unknown" in str(e.value) and "The API key is not known." in str(e.value)
    assert "ECOF_API_KEY" in str(e.value)


def test_per_minute_429_waits_and_retries(no_sleep):
    body = {"error": {"code": "requests_per_minute", "message": "Over the limit.", "retry_after": 17}}
    session = FakeSession([FakeResponse(429, body, {"Retry-After": "17"})])
    rows = lookup_rows(["Alepes kleinii"], client(session), verbose=False)
    assert no_sleep == [18]
    assert len(session.calls) == 2 and rows[0]["Status"] == "Valid"


@pytest.mark.parametrize("code", ["requests_per_day", "records_per_30_days"])
def test_daily_and_30_day_limits_stop(no_sleep, code):
    body = {"error": {"code": code, "message": "Limit reached.", "retry_after": 3600,
                      "available_on": "2027-01-10", "records_requested": 400,
                      "records_remaining": 12}}
    session = FakeSession([FakeResponse(429, body, {"Retry-After": "3600"})])
    with pytest.raises(EcofApiError) as e:
        lookup_rows(["Alepes kleinii"], client(session), verbose=False)
    assert code in str(e.value) and "2027-01-10" in str(e.value)
    assert len(session.calls) == 1 and no_sleep == []


def test_server_error_stops_without_retry(no_sleep):
    body = {"error": {"code": "internal_error", "message": "Internal error."}}
    session = FakeSession([FakeResponse(500, body, {})])
    with pytest.raises(EcofApiError, match="internal_error"):
        lookup_rows(["Alepes kleinii"], client(session), verbose=False)
    assert len(session.calls) == 1


def test_waits_for_next_minute_when_none_left(no_sleep, monkeypatch):
    monkeypatch.setattr(ecof_api.time, "time", lambda: 1797411400.0)
    last = dict(HEADERS, **{"X-RateLimit-Remaining": "0"})
    session = FakeSession([FakeResponse(200, {"results": [RECORDED_ROWS["Alepes kleinii"]]}, last)])
    c = client(session)
    lookup_rows(["Alepes kleinii"], c, verbose=False)
    lookup_rows(["Alepes kleinii"], c, verbose=False)
    assert no_sleep == [21.0]
    assert c.requests == 2 and c.records == 6


def test_batch_dataframe_keeps_columns(tmp_path):
    df = asyncio.run(get_eschmeyer_data_batch(
        ["Notarealname fishus", "Alepes kleinii"], client=client(FakeSession()),
        verbose=False, log_to_file=True, output_folder=str(tmp_path)))
    assert list(df.columns) == COLUMN_ORDER
    assert df.iloc[0]["Species_Name"] == "Alepes kleinii"
    assert (tmp_path / "EschmeyerLog.txt").exists()


def test_single_name_string_form():
    result = asyncio.run(eschmeyer_taxonomy(species_name="Alepes kleinii",
                                            client=client(FakeSession()), log_to_file=False))
    assert result[0] == "Alepes kleinii"
    assert result[1].split(";")[:len(FIELDS) - 1][4] == "Valid"


@pytest.mark.skipif(not os.environ.get("ECOF_API_KEY"), reason="ECOF_API_KEY not set")
def test_live_one_name():
    c = EcofClient()
    rows = lookup_rows(["Alepes kleinii"], c, verbose=False)
    assert rows[0]["Status"] == "Valid"
    assert rows[0]["Family"] == "Carangidae"
    assert c.requests == 1
