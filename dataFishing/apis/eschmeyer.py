"""Eschmeyer's Catalog of Fishes (ECoF), read through the ECoF Data API.

Each species name is looked up with POST /v1/names/match?include=records, 200
names to a request. For each name the API returns the full record of every
catalog entry described as that name or whose current name it is: the entries
the catalog's species search lists. The row returned for the name is built
from those records with the same columns as before (see FIELDS):

- the entry whose current status is "Valid as" is used, or the first entry when
  none is (as before);
- Synonyms_Count is the number of entries whose current status is "Synonym of",
  or, when no entry is valid, the number of entries less one (as before);
- Habitat is built from the record's three habitat flags, in the order
  freshwater, brackish, marine;
- Type_Specimens is the primary type's specimens whatever the type kind
  (Holotype (unique), Paralectotypes and others included);
- Raw_Text is assembled from the record's fields in the order the catalog page
  prints them. The API does not return the page text, so it is not identical
  to it, and the status history is left out.

The key is read from ECOF_API_KEY (environment or apikeys.env); see
ecof_api.py.
"""

import asyncio
import logging
import os
import re
import time
from typing import Dict, List, Optional

import pandas as pd

from ..utils import load_api_keys
from .ecof_api import EcofApiError, EcofClient

FIELDS = [
    'Species_Name', 'Original_Epithet', 'Original_Genus', 'Original_Author_Year',
    'Status', 'Accepted_Name', 'Accepted_Author_Year', 'Family', 'Subfamily',
    'Type_Locality', 'Type_Specimens', 'Habitat', 'Synonyms_Count', 'Raw_Text',
]

COLUMN_ORDER = [
    'Species_Name', 'Status', 'Accepted_Name', 'Accepted_Author_Year',
    'Original_Genus', 'Original_Epithet', 'Original_Author_Year',
    'Family', 'Subfamily', 'Habitat', 'Type_Locality', 'Type_Specimens',
    'Synonyms_Count', 'Raw_Text',
]

RAW_TEXT_LENGTH = 200


def _plain(text: Optional[str]) -> str:
    """Catalog text without the *italics* marks and with single spaces."""
    return " ".join((text or "").replace("*", "").split())


def _no_period(text: Optional[str]) -> str:
    text = _plain(text)
    return text[:-1] if text.endswith(".") else text


def _status(record: dict) -> str:
    """Valid, Synonym or Uncertain, read from the "Current status:" line as before."""
    line = _plain(record.get("current_status_text"))
    if not line:
        return "-"
    if "Synonym of" in line:
        return "Synonym"
    if "Valid as" in line:
        return "Valid"
    return "Uncertain"


def _habitat(record: dict) -> str:
    flags = record.get("habitat") or {}
    words = [w for w in ("freshwater", "brackish", "marine") if flags.get(w)]
    return ", ".join(words) if words else "-"


def _raw_text(record: dict, habitat: str) -> str:
    desc = record.get("original_description") or {}
    primary = record.get("primary_type") or {}
    parts = [f"{record.get('epithet') or ''}, {record.get('described_in') or ''} "
             f"{record.get('author') or ''} {record.get('year') or ''}"
             + (f":{desc['pages']}" if desc.get("pages") else "")
             + (f" [ref. {record['reference_id']}]" if record.get("reference_id") else "")]
    if record.get("type_locality"):
        parts.append(_no_period(record["type_locality"]) + ".")
    if primary.get("specimens"):
        kind = f"{primary['kind']}: " if primary.get("kind") else ""
        parts.append(f"{kind}{_no_period(primary['specimens'])}.")
    if record.get("current_status_text"):
        parts.append(f"Current status: {_plain(record['current_status_text'])}")
    if record.get("family"):
        parts.append(record["family"] + (f": {record['subfamily']}" if record.get("subfamily") else "") + ".")
    if habitat != "-":
        parts.append(f"Habitat: {habitat}.")
    text = _plain(" ".join(parts))
    return text[:RAW_TEXT_LENGTH] + "..." if len(text) > RAW_TEXT_LENGTH else text


def record_fields(record: dict) -> Dict[str, str]:
    """The columns of one catalog entry, as the old page parser named them."""
    status = _status(record)
    genus = re.match(r"^(\S+(?:\s*\([^)]*\))?)", record.get("described_in") or "")
    author_year = " ".join(x for x in (record.get("author"), record.get("year")) if x)
    habitat = _habitat(record)
    accepted = status in ("Valid", "Synonym")
    return {
        'Original_Epithet': record.get("epithet") or "-",
        'Original_Genus': genus.group(1) if genus else "-",
        'Original_Author_Year': author_year or "-",
        'Status': status,
        'Accepted_Name': (record.get("current_name") or "-") if accepted else "-",
        'Accepted_Author_Year': (record.get("current_author") or "-") if accepted else "-",
        'Family': record.get("family") or "-",
        'Subfamily': record.get("subfamily") or "-",
        'Type_Locality': _no_period(record.get("type_locality")) or "-",
        'Type_Specimens': _no_period((record.get("primary_type") or {}).get("specimens")) or "-",
        'Habitat': habitat,
        'Raw_Text': _raw_text(record, habitat),
    }


def empty_row(species_name: str) -> Dict[str, str]:
    row = {field: '-' for field in FIELDS}
    row['Species_Name'] = species_name
    row['Synonyms_Count'] = '0'
    return row


def species_row(species_name: str, records: List[dict]) -> Dict[str, str]:
    """One output row for a species name from the records the API returned for it."""
    row = empty_row(species_name)
    if not records:
        return row
    entries = [record_fields(r) for r in records]
    valid_entry = None
    synonyms_count = 0
    for entry in entries:
        if entry['Status'] == 'Valid':
            valid_entry = entry
        elif entry['Status'] == 'Synonym':
            synonyms_count += 1
    if valid_entry is None:
        valid_entry = entries[0]
        synonyms_count = len(entries) - 1
    row.update(valid_entry)
    row['Synonyms_Count'] = str(synonyms_count)
    return row


def _log(log_file: Optional[str], level: str, message: str) -> None:
    getattr(logging, level.lower())(message)
    if log_file:
        with open(log_file, 'a+', encoding='utf-8') as f:
            f.write(f"{time.strftime('%Y/%m/%d - %H:%M:%S')} - {level} - {message}\n")


def make_client(**kwargs) -> EcofClient:
    """A client with the key from ECOF_API_KEY (environment or apikeys.env)."""
    load_api_keys(verbose=False)
    return EcofClient(max_retries=kwargs.get('max_retries', 3),
                      retry_delay=kwargs.get('retry_delay', 5))


def lookup_rows(species_list: List[str], client: EcofClient, verbose: bool = True,
                log_file: Optional[str] = None) -> List[Dict[str, str]]:
    """Rows for species_list, in its order. Raises EcofApiError on any refusal."""
    names = [s.strip() for s in species_list]
    query = sorted({n for n in names if len(n.split()) >= 2})
    results = client.match_records(query) if query else {}
    rows = []
    for name in names:
        if name not in results:
            _log(log_file, 'WARNING',
                 f"🐟 Eschmeyer - {name} Invalid species name format (must contain genus and species)")
            rows.append(empty_row(name))
            continue
        records = results[name].get("records") or []
        row = species_row(name, records)
        if not records:
            _log(log_file, 'WARNING', f"🐟 Eschmeyer - {name} No results found")
        elif verbose:
            _log(log_file, 'INFO',
                 f"🐟 Eschmeyer - {name} Found: Status: {row['Status']}, Family: {row['Family']}, "
                 f"Synonyms: {row['Synonyms_Count']}")
        rows.append(row)
    return rows


async def eschmeyer_taxonomy(**kwargs):
    """One species name. Returns [species_name, 'field;field;...'] as before.

    Fields that contain ';' are returned as they are; get_eschmeyer_data_batch
    does not go through this string.
    """
    species_name = kwargs.get('species_name', 'Alepes kleinii')
    output_folder = kwargs.get('output_folder', ".")
    log_file = os.path.join(output_folder, 'EschmeyerLog.txt') if kwargs.get('log_to_file', True) else None
    client = kwargs.get('client') or make_client(**kwargs)
    loop = asyncio.get_event_loop()
    rows = await loop.run_in_executor(
        None, lambda: lookup_rows([species_name], client, kwargs.get('verbose', True), log_file))
    return [species_name, ';'.join(rows[0][f] for f in FIELDS)]


async def get_eschmeyer_data_batch(species_list, **kwargs):
    """A DataFrame with one row per name, columns COLUMN_ORDER.

    Requests are sequential, 200 names each, paced to the key's per-minute
    limit. max_concurrent and time_delay are accepted and not used. Any error
    from the API raises EcofApiError with the API's message.
    """
    verbose = kwargs.get('verbose', True)
    output_folder = kwargs.get('output_folder', ".")
    log_file = os.path.join(output_folder, 'EschmeyerLog.txt') if kwargs.get('log_to_file', True) else None
    client = kwargs.get('client') or make_client(**kwargs)

    if verbose:
        logging.info(f"🐟 Eschmeyer - Starting taxonomy lookup for {len(species_list)} species "
                     f"through the ECoF Data API...")
    loop = asyncio.get_event_loop()
    try:
        taxonomy_data = await loop.run_in_executor(
            None, lambda: lookup_rows(list(species_list), client, verbose, log_file))
    except EcofApiError as e:
        _log(log_file, 'ERROR', f"🐟 Eschmeyer - {e}")
        raise

    df_taxonomy = pd.DataFrame(taxonomy_data, columns=FIELDS)
    if not df_taxonomy.empty:
        df_taxonomy = df_taxonomy.reindex(columns=COLUMN_ORDER)
        df_taxonomy['sort_key'] = df_taxonomy.apply(
            lambda row: (
                0 if row['Family'] != '-' else 1,
                0 if row['Status'] != '-' else 1,
                0 if row['Species_Name'] != '-' else 1,
                row['Family'] if row['Family'] != '-' else 'zzz',
                row['Status'] if row['Status'] != '-' else 'zzz',
                row['Species_Name'] if row['Species_Name'] != '-' else 'zzz'
            ), axis=1
        )
        df_taxonomy = df_taxonomy.sort_values('sort_key').drop('sort_key', axis=1)

    if verbose:
        successful_records = len(df_taxonomy[df_taxonomy['Status'] != '-'])
        total_synonyms = df_taxonomy['Synonyms_Count'].apply(lambda x: int(x) if x.isdigit() else 0).sum()
        logging.info(f"🐟 Eschmeyer - Taxonomy lookup completed: {successful_records}/{len(species_list)} species found")
        if total_synonyms > 0:
            logging.info(f"🐟 Eschmeyer - Total synonyms found: {total_synonyms}")
        logging.info(f"🐟 Eschmeyer - ECoF Data API: {client.requests} requests, "
                     f"{client.records} records counted against the key")

    return df_taxonomy
