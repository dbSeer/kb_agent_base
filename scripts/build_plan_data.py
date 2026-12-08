"""Build the structured plan table from the CMS QHP Landscape files.

Source: CMS "QHP Landscape - Individual Market Medical" public use files,
one row per plan per county for every HealthCare.gov state.
  https://data.healthcare.gov/datafile/py2027/individual_market_medical.zip
  https://data.healthcare.gov/datafile/py2026/individual_market_medical.zip

Usage:
  python -I scripts/build_plan_data.py OUT.duckdb YEAR=FILE.xlsx [YEAR=FILE.xlsx ...]
"""
import re
import sys
from datetime import date

import duckdb
import pandas as pd

# Clean column name -> how the CMS header starts (matched case- and space-insensitively).
TEXT = {
    "state": "State Code",
    "county_fips": "FIPS County Code",
    "county": "County Name",
    "metal_level": "Metal Level",
    "issuer": "Issuer Name",
    "plan_id": "Plan ID (Standard Component)",
    "plan_name": "Plan Marketing Name",
    "standardized_option": "Standardized Plan Option",
    "plan_type": "Plan Type",
    "rating_area": "Rating Area",
    "child_only_offering": "Child Only Offering",
    "customer_service_phone": "Customer Service Phone Number Toll Free",
    "network_url": "Network URL",
    "brochure_url": "Plan Brochure URL",
    "sbc_url": "Summary of Benefits URL",
    "formulary_url": "Drug Formulary URL",
    "primary_care_visit": "Primary Care Physician - Standard",
    "specialist_visit": "Specialist - Standard",
    "emergency_room": "Emergency Room - Standard",
    "inpatient_facility": "Inpatient Facility - Standard",
    "generic_drugs": "Generic Drugs - Standard",
    "preferred_brand_drugs": "Preferred Brand Drugs - Standard",
    "specialty_drugs": "Specialty Drugs - Standard",
    "drug_deductible_note": "Drug Deductible - Individual - Standard",
}
MONEY = {
    "premium_child": "Premium Child Age 0-14",
    "premium_age_21": "Premium Adult Individual Age 21",
    "premium_age_27": "Premium Adult Individual Age 27",
    "premium_age_30": "Premium Adult Individual Age 30",
    "premium_age_40": "Premium Adult Individual Age 40",
    "premium_age_50": "Premium Adult Individual Age 50",
    "premium_age_60": "Premium Adult Individual Age 60",
    "premium_couple_age_40": "Premium Couple 40",
    "premium_couple_age_60": "Premium Couple 60",
    "premium_family_4_age_40": "Couple+2 children, Age 40",
    "premium_single_parent_1_child_age_30": "Individual+1 child, Age 30",
    "deductible_individual": "Medical Deductible - Individual - Standard",
    "deductible_family": "Medical Deductible - Family - Standard",
    "drug_deductible_individual": "Drug Deductible - Individual - Standard",
    "max_out_of_pocket_individual": "Medical Maximum Out Of Pocket - Individual - Standard",
    "max_out_of_pocket_family": "Medical Maximum Out Of Pocket - Family - Standard",
    "csr73_deductible_individual": "Medical Deductible - Individual - 73 Percent",
    "csr73_max_out_of_pocket_individual": "Medical Maximum Out Of Pocket - Individual - 73 Percent",
    "csr87_deductible_individual": "Medical Deductible - Individual - 87 Percent",
    "csr87_max_out_of_pocket_individual": "Medical Maximum Out Of Pocket - Individual - 87 Percent",
    "csr94_deductible_individual": "Medical Deductible - Individual - 94 Percent",
    "csr94_max_out_of_pocket_individual": "Medical Maximum Out Of Pocket -individual - 94 Percent",
}


def _norm(s):
    return re.sub(r"[^a-z0-9%+]", "", str(s).lower())


def _money(v):
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return None
    m = re.fullmatch(r"\$?\s*([0-9][0-9,]*(?:\.[0-9]+)?)", str(v).strip())
    return float(m.group(1).replace(",", "")) if m else None


def load(path, year):
    raw = pd.read_excel(path, sheet_name=0, header=1, dtype=str, engine="calamine")
    cols = {_norm(c): c for c in raw.columns}
    out = pd.DataFrame({"plan_year": year}, index=raw.index)
    for name, header in {**TEXT, **MONEY}.items():
        key = _norm(header)
        src = cols.get(key) or next((c for k, c in cols.items() if k.startswith(key)), None)
        if src is None:
            print(f"  {year}: no column for {name} ({header!r})", file=sys.stderr)
            out[name] = None
            continue
        out[name] = raw[src].map(_money) if name in MONEY else raw[src].where(raw[src].notna(), None)
    out = out[out["plan_id"].notna()]
    print(f"  {year}: {len(out):,} plan-county rows, {out['plan_id'].nunique():,} plans, "
          f"{out['state'].nunique()} states", file=sys.stderr)
    return out


def main():
    out_path, inputs = sys.argv[1], sys.argv[2:]
    frames = []
    for arg in inputs:
        year, path = arg.split("=", 1)
        frames.append(load(path, int(year)))
    df = pd.concat(frames, ignore_index=True)
    con = duckdb.connect(out_path)
    con.execute("DROP TABLE IF EXISTS plans")
    con.execute("CREATE TABLE plans AS SELECT * FROM df")
    con.execute("DROP TABLE IF EXISTS dataset_info")
    con.execute(
        "CREATE TABLE dataset_info AS SELECT ? AS source, ? AS loaded_on, ? AS plan_years",
        ["CMS QHP Landscape - Individual Market Medical (HealthCare.gov states)",
         date.today().isoformat(), ", ".join(sorted({a.split('=')[0] for a in inputs}))],
    )
    print(con.execute("SELECT plan_year, count(*), count(DISTINCT plan_id) FROM plans GROUP BY 1 ORDER BY 1").fetchall())
    con.close()


if __name__ == "__main__":
    main()
