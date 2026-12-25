"""Deterministic synthetic data generator for the claim reconciliation prototype.

No database connection is needed. Outputs:
  sql/03_seed_synthetic_data.sql   run in pgAdmin; truncates and reloads the seed tables
  data/generated/ground_truth.csv  expected classification per claim (used by tests)

Standard library only. From the project root:
    python scripts/generate_synthetic_data.py
"""
from __future__ import annotations

import csv
import random
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

SEED = 42
ROOT = Path(__file__).resolve().parent.parent
SQL_OUT = ROOT / "sql" / "03_seed_synthetic_data.sql"
TRUTH_OUT = ROOT / "data" / "generated" / "ground_truth.csv"

SNAPSHOT_TS = datetime(2026, 6, 30, 18, 0, tzinfo=timezone.utc)  # fixed ITD snapshot time
SNAPSHOT_DATE = SNAPSHOT_TS.date()
TOLERANCE = Decimal("5.00")
CENT = Decimal("0.01")
INSERT_CHUNK = 500

# (tpa_code, client_code, ITD claim count) - totals 1,000 claims; TPA01/CL100 is the rich slice
SCOPES = [
    ("TPA01", "CL100", 350),
    ("TPA01", "CL200", 130),
    ("TPA02", "CL100", 130),
    ("TPA02", "CL200", 130),
    ("TPA03", "CL100", 130),
    ("TPA03", "CL200", 130),
]

CLEAN = "CLEAN"
SUB_TOLERANCE = "SUB_TOLERANCE"
ORPHAN = "ERR_ORPHAN_TXN"
PLANTED = {  # planted category -> number of ITD claims
    "ERR_DUP_TXN": 20,
    "ERR_MISSING_BATCH": 20,
    "ERR_TIMING_CUTOFF": 20,
    "ERR_VOID_MISMATCH": 15,
    "ERR_MANUAL_ADJ": 15,
    "ERR_ROUNDING_FX": 15,
}
SUB_TOLERANCE_COUNT = 30
ORPHAN_COUNT = 15  # extra claims that exist only in claim_transactions

EXPECTED_CODE = {CLEAN: "", SUB_TOLERANCE: "", ORPHAN: ORPHAN, **{k: k for k in PLANTED}}

FIRST_NAMES = ["Asha", "Ben", "Carla", "Dev", "Elena", "Farid", "Grace", "Hiro", "Ines", "Jamal",
               "Kavya", "Liam", "Maya", "Noah", "Olga", "Pedro", "Quinn", "Rosa", "Sam", "Tara"]
LAST_NAMES = ["Patel", "Okafor", "Silva", "Nguyen", "Kowalski", "Haddad", "Murphy", "Tanaka",
              "Rossi", "Khan", "Mensah", "Lopez", "Brown", "Ivanova", "Dubois"]
LINES_OF_BUSINESS = ["AUTO", "PROPERTY", "GENERAL_LIABILITY", "WORKERS_COMP"]
TXN_TYPES = ["PAYMENT", "EXPENSE", "RESERVE", "RECOVERY"]
TXN_WEIGHTS = [45, 25, 20, 10]

# Column order for each table (emission order matters for FK-free loading)
MAPPING_COLS = ["tpa_code", "client_code", "rounding_precision", "currency_code",
                "reversal_sign_convention", "cutoff_hour_utc"]
ETL_COLS = ["batch_id", "tpa_code", "source_table", "load_status", "record_count",
            "expected_count", "load_timestamp", "error_message"]
ITD_COLS = ["tpa_code", "claim_number", "claimant_number", "client_code", "claimant_name",
            "accident_date", "policy_number", "net_incurred", "paid_amount", "reserve_amount",
            "expense_amount", "recovery_amount", "claim_status", "line_of_business", "currency",
            "data_load_timestamp"]
TXN_COLS = ["transaction_id", "tpa_code", "claim_number", "claimant_number", "client_code",
            "claimant_name", "policy_number", "accident_date", "transaction_date",
            "transaction_type", "net_incurred", "transaction_status", "batch_id",
            "data_load_timestamp"]
ADJ_COLS = ["adjustment_id", "tpa_code", "claim_number", "adjustment_type", "adjustment_amount",
            "reason_code", "applied_in_itd", "applied_in_txn", "adjusted_by", "adjusted_at"]


class Ids:
    def __init__(self) -> None:
        self.n = 0

    def next(self, prefix: str = "TXN") -> str:
        self.n += 1
        return f"{prefix}-{self.n:07d}"


def random_date(rng: random.Random, start: date) -> date:
    span = max((SNAPSHOT_DATE - start).days, 0)
    return start + timedelta(days=rng.randint(0, span))


def rand_amount(rng: random.Random, ttype: str) -> Decimal:
    if ttype == "PAYMENT":
        cents = rng.randint(10_000, 900_000)
    elif ttype == "EXPENSE":
        cents = rng.randint(1_000, 300_000)
    elif ttype == "RESERVE":
        cents = rng.randint(50_000, 500_000)
    else:  # RECOVERY reduces incurred
        cents = -rng.randint(500, 20_000)
    return Decimal(cents) / 100


def new_claim(rng: random.Random, number: str, tpa: str, client: str, seq: int,
              category: str) -> dict:
    return {
        "tpa_code": tpa,
        "client_code": client,
        "claim_number": number,
        "claimant_number": f"CMT-{seq:06d}",
        "claimant_name": f"{rng.choice(FIRST_NAMES)} {rng.choice(LAST_NAMES)}",
        "policy_number": f"POL-{tpa}-{client}-{seq:05d}",
        "accident_date": date(2025, 7, 1) + timedelta(days=rng.randint(0, 330)),
        "line_of_business": rng.choice(LINES_OF_BUSINESS),
        "claim_status": rng.choice(["OPEN", "CLOSED", "REOPENED"]),
        "currency": "USD",
        "category": category,
        "txns": [],
        "adjustments": [],
        "etl": [],
        "itd_net": Decimal("0.00"),
    }


def add_txn(claim: dict, ids: Ids, ttype: str, amount: Decimal, tdate: date, batch: str,
            load_ts: datetime, status: str = "POSTED") -> dict:
    row = {
        "transaction_id": ids.next(),
        "tpa_code": claim["tpa_code"],
        "claim_number": claim["claim_number"],
        "claimant_number": claim["claimant_number"],
        "client_code": claim["client_code"],
        "claimant_name": claim["claimant_name"],
        "policy_number": claim["policy_number"],
        "accident_date": claim["accident_date"],
        "transaction_date": tdate,
        "transaction_type": ttype,
        "net_incurred": amount.quantize(CENT),
        "transaction_status": status,
        "batch_id": batch,
        "data_load_timestamp": load_ts,
    }
    claim["txns"].append(row)
    return row


def build_itd_claim(rng: random.Random, ids: Ids, c: dict) -> None:
    cat = c["category"]
    tpa = c["tpa_code"]
    count = rng.randint(20, 24) if cat == "ERR_ROUNDING_FX" else rng.randint(12, 28)

    # Clean baseline: every row loaded before the ITD snapshot, so no cutoff noise.
    for i in range(count):
        ttype = "PAYMENT" if i == 0 else rng.choices(TXN_TYPES, TXN_WEIGHTS)[0]
        tdate = random_date(rng, c["accident_date"])
        load_ts = SNAPSHOT_TS - timedelta(hours=rng.randint(2, 1440))
        add_txn(c, ids, ttype, rand_amount(rng, ttype), tdate, f"{tpa}-{tdate:%Y%m}", load_ts)

    base = sum((t["net_incurred"] for t in c["txns"]), Decimal("0"))
    payment = next(t for t in c["txns"] if t["transaction_type"] == "PAYMENT")
    itd = base

    if cat == SUB_TOLERANCE:
        cents = rng.randint(1, 495) * rng.choice([-1, 1])  # |variance| <= 4.95
        itd = base + Decimal(cents) / 100

    elif cat == "ERR_DUP_TXN":
        dup = dict(payment)  # identical date, type, amount, batch and timestamp
        dup["transaction_id"] = ids.next("TXN-DUP")
        c["txns"].append(dup)

    elif cat == "ERR_MISSING_BATCH":
        amount = Decimal(rng.randint(10_000, 80_000)) / 100
        batch = f"{tpa}-FAIL-{c['claim_number']}"
        add_txn(c, ids, "PAYMENT", amount, SNAPSHOT_DATE - timedelta(days=5), batch,
                SNAPSHOT_TS - timedelta(hours=1), status="FAILED_BATCH")
        c["etl"].append({
            "batch_id": batch, "tpa_code": tpa, "source_table": "claim_transactions",
            "load_status": "FAILED", "record_count": 0, "expected_count": 1,
            "load_timestamp": SNAPSHOT_TS - timedelta(hours=1),
            "error_message": f"Upstream feed failed for {c['claim_number']}: 1 of 1 transactions not loaded",
        })
        itd = base + amount  # ITD includes the payment that never reached the ledger

    elif cat == "ERR_TIMING_CUTOFF":
        late = Decimal(rng.randint(5_000, 90_000)) / 100
        add_txn(c, ids, "PAYMENT", late, SNAPSHOT_DATE, f"{tpa}-{SNAPSHOT_DATE:%Y%m}",
                SNAPSHOT_TS + timedelta(hours=rng.randint(1, 4)))  # loaded after the snapshot
        # ITD stays at base: the snapshot was taken before this row arrived

    elif cat == "ERR_VOID_MISMATCH":
        # Void posted with a positive sign, doubling the payment instead of offsetting it
        add_txn(c, ids, "VOID_REVERSAL", payment["net_incurred"], payment["transaction_date"],
                payment["batch_id"], payment["data_load_timestamp"])

    elif cat == "ERR_MANUAL_ADJ":
        adj = Decimal(rng.randint(5_000, 80_000)) / 100
        itd = base + adj
        c["adjustments"].append({
            "adjustment_id": f"ADJ-{c['claim_number']}",
            "tpa_code": tpa,
            "claim_number": c["claim_number"],
            "adjustment_type": "RESERVE_OVERRIDE",
            "adjustment_amount": adj.quantize(CENT),
            "reason_code": "MANUAL_RESERVE_CHANGE",
            "applied_in_itd": True,
            "applied_in_txn": False,
            "adjusted_by": "bsa.analyst01",
            "adjusted_at": SNAPSHOT_TS - timedelta(days=rng.randint(1, 30)),
        })

    elif cat == "ERR_ROUNDING_FX":
        drift = Decimal(rng.randint(550, 4_500)) / 100  # 5.50 .. 45.00
        itd = base + drift
        c["currency"] = rng.choice(["EUR", "CAD"])

    c["itd_net"] = itd.quantize(CENT)


def build_orphan(rng: random.Random, ids: Ids, c: dict) -> None:
    for _ in range(rng.randint(2, 4)):
        tdate = random_date(rng, c["accident_date"])
        amount = Decimal(rng.randint(2_000, 50_000)) / 100  # 20.00 .. 500.00 each
        add_txn(c, ids, "PAYMENT", amount, tdate, f"{c['tpa_code']}-{tdate:%Y%m}",
                SNAPSHOT_TS - timedelta(hours=rng.randint(2, 1440)))
    # no ITD row: itd_net stays 0.00


def build_claims(rng: random.Random) -> list[dict]:
    ids = Ids()
    scopes = [(tpa, client) for tpa, client, n in SCOPES for _ in range(n)]
    assert len(scopes) == 1000
    rng.shuffle(scopes)

    planted_total = sum(PLANTED.values())
    categories = (
        [CLEAN] * (1000 - SUB_TOLERANCE_COUNT - planted_total)
        + [SUB_TOLERANCE] * SUB_TOLERANCE_COUNT
        + [cat for cat, n in PLANTED.items() for _ in range(n)]
    )
    rng.shuffle(categories)

    claims = []
    seq = 0
    for i in range(1000):
        seq += 1
        tpa, client = scopes[i]
        c = new_claim(rng, f"CLM-{i + 1:06d}", tpa, client, seq, categories[i])
        build_itd_claim(rng, ids, c)
        claims.append(c)

    for k in range(ORPHAN_COUNT):
        seq += 1
        tpa, client = scopes[k]
        c = new_claim(rng, f"CLM-ORPH-{k + 1:04d}", tpa, client, seq, ORPHAN)
        build_orphan(rng, ids, c)
        claims.append(c)
    return claims


def build_etl_rows(claims: list[dict]) -> list[dict]:
    counts: Counter = Counter()
    tpa_of: dict[str, str] = {}
    for c in claims:
        for t in c["txns"]:
            if t["transaction_status"] == "FAILED_BATCH":
                continue
            counts[t["batch_id"]] += 1
            tpa_of[t["batch_id"]] = t["tpa_code"]
    rows = [{
        "batch_id": b, "tpa_code": tpa_of[b], "source_table": "claim_transactions",
        "load_status": "SUCCESS", "record_count": n, "expected_count": n,
        "load_timestamp": SNAPSHOT_TS - timedelta(hours=1), "error_message": None,
    } for b, n in sorted(counts.items())]
    for c in claims:
        rows.extend(c["etl"])
    return rows


def build_itd_rows(claims: list[dict]) -> list[dict]:
    rows = []
    for c in claims:
        if c["category"] == ORPHAN:
            continue
        posted = [t for t in c["txns"] if t["transaction_status"] == "POSTED"]

        def total(ttype: str) -> Decimal:
            return sum((t["net_incurred"] for t in posted if t["transaction_type"] == ttype),
                       Decimal("0"))

        reserve = total("RESERVE") + sum((a["adjustment_amount"] for a in c["adjustments"]),
                                         Decimal("0"))
        rows.append({
            "tpa_code": c["tpa_code"], "claim_number": c["claim_number"],
            "claimant_number": c["claimant_number"], "client_code": c["client_code"],
            "claimant_name": c["claimant_name"], "accident_date": c["accident_date"],
            "policy_number": c["policy_number"], "net_incurred": c["itd_net"],
            "paid_amount": total("PAYMENT"), "reserve_amount": reserve,
            "expense_amount": total("EXPENSE"), "recovery_amount": total("RECOVERY"),
            "claim_status": c["claim_status"], "line_of_business": c["line_of_business"],
            "currency": c["currency"], "data_load_timestamp": SNAPSHOT_TS,
        })
    return rows


def build_truth_rows(claims: list[dict]) -> list[dict]:
    rows = []
    for c in claims:
        posted_sum = sum((t["net_incurred"] for t in c["txns"]
                          if t["transaction_status"] == "POSTED"), Decimal("0"))
        variance = (c["itd_net"] - posted_sum).quantize(CENT)
        status = "Reconciled" if abs(variance) <= TOLERANCE else "Not Reconciled"
        expected_status = "Reconciled" if c["category"] in (CLEAN, SUB_TOLERANCE) else "Not Reconciled"
        assert status == expected_status, (c["claim_number"], c["category"], variance)
        rows.append({
            "tpa_code": c["tpa_code"], "client_code": c["client_code"],
            "claim_number": c["claim_number"], "category": c["category"],
            "expected_status": status, "expected_error_type": EXPECTED_CODE[c["category"]],
            "itd_net_incurred": c["itd_net"], "txn_sum_net_incurred": posted_sum.quantize(CENT),
            "variance_amount": variance,
        })
    return rows


def sql_value(v) -> str:
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, Decimal):
        return format(v.quantize(CENT), "f")
    if isinstance(v, int):
        return str(v)
    if isinstance(v, (datetime, date)):
        return f"'{v.isoformat()}'"
    return "'" + str(v).replace("'", "''") + "'"


def emit_inserts(out: list[str], table: str, cols: list[str], rows: list[dict]) -> None:
    for start in range(0, len(rows), INSERT_CHUNK):
        chunk = rows[start:start + INSERT_CHUNK]
        values = ",\n".join(
            "(" + ", ".join(sql_value(r[c]) for c in cols) + ")" for r in chunk
        )
        out.append(f"INSERT INTO {table} ({', '.join(cols)}) VALUES\n{values};\n")


def write_sql(claims: list[dict]) -> dict[str, int]:
    mapping = [{
        "tpa_code": t, "client_code": cl, "rounding_precision": 2, "currency_code": "USD",
        "reversal_sign_convention": "NEGATIVE_OFFSET", "cutoff_hour_utc": 18,
    } for t, cl, _ in SCOPES]
    etl = build_etl_rows(claims)
    itd = build_itd_rows(claims)
    txns = [t for c in claims for t in c["txns"]]
    adjs = [a for c in claims for a in c["adjustments"]]

    out = [
        "-- =============================================================================",
        "-- 03_seed_synthetic_data.sql - GENERATED by scripts/generate_synthetic_data.py (seed 42)",
        "-- Do not edit by hand; regenerate instead.",
        "-- Run in pgAdmin Query Tool AFTER 01_schema.sql. Safe to re-run: it truncates first.",
        "-- Clears only the seed tables (not reconciliation_runs / reconciliation_exceptions).",
        "-- =============================================================================",
        "BEGIN;",
        "TRUNCATE claim_adjustments_audit, claim_transactions, claim_itd_summary, "
        "etl_batch_log, tpa_data_mapping;",
        "",
    ]
    emit_inserts(out, "tpa_data_mapping", MAPPING_COLS, mapping)
    emit_inserts(out, "etl_batch_log", ETL_COLS, etl)
    emit_inserts(out, "claim_itd_summary", ITD_COLS, itd)
    emit_inserts(out, "claim_transactions", TXN_COLS, txns)
    emit_inserts(out, "claim_adjustments_audit", ADJ_COLS, adjs)
    out.append("COMMIT;")
    out.append("")
    SQL_OUT.parent.mkdir(parents=True, exist_ok=True)
    SQL_OUT.write_text("\n".join(out), encoding="utf-8")
    return {"tpa_data_mapping": len(mapping), "etl_batch_log": len(etl),
            "claim_itd_summary": len(itd), "claim_transactions": len(txns),
            "claim_adjustments_audit": len(adjs)}


def write_truth(rows: list[dict]) -> None:
    TRUTH_OUT.parent.mkdir(parents=True, exist_ok=True)
    with open(TRUTH_OUT, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)


def main() -> None:
    rng = random.Random(SEED)
    claims = build_claims(rng)
    truth = build_truth_rows(claims)
    counts = write_sql(claims)
    write_truth(truth)

    print(f"Wrote {SQL_OUT.relative_to(ROOT)}")
    print(f"Wrote {TRUTH_OUT.relative_to(ROOT)}")
    print("Row counts:")
    for table, n in counts.items():
        print(f"  {table:<26} {n:>7}")
    print("Claims by category (self-check passed):")
    for cat, n in Counter(t["category"] for t in truth).most_common():
        print(f"  {cat:<20} {n:>5}")


if __name__ == "__main__":
    main()
