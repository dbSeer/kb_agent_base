"""Write a <file>.metadata.json sidecar per document from the industry's manifest.csv.

    python scripts/make_metadata.py health-insurance/docs /tmp/meta
    aws s3 sync /tmp/meta s3://<bucket>/docs/

The KB returns these attributes on every passage: the app shows `title` and
links to `source_url` (the public page) instead of the private S3 file.
"""
import csv, json, os, sys

docs, out = sys.argv[1], sys.argv[2]
n = 0
for r in csv.DictReader(open(os.path.join(docs, "manifest.csv"), encoding="utf-8")):
    f = r["local_file"].strip()
    if not f or not os.path.exists(os.path.join(docs, f)):
        continue
    title, who = r["title"].strip(), r["insurer"].strip()
    if who and who not in title and not who.startswith("General"):
        title = f"{title} ({who})"
    attrs = {"title": title, "source_url": r["source_url"].strip(), "insurer": who,
             "doc_type": r["doc_type"].strip(), "plan_year": r["plan_year"].strip()}
    p = os.path.join(out, f + ".metadata.json")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    json.dump({"metadataAttributes": {k: v for k, v in attrs.items() if v}}, open(p, "w"))
    n += 1
print(f"{n} sidecars -> {out}")
