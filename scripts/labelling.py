"""make eval-labels: write data/eval/labelling.csv (gitignored) for the owner to label.
make eval-import: validate the labelled CSV and write it back into the eval files (all-or-nothing).
See LABELLING.md."""
import sys

from retrofit_agent import labelling

cmd, force = (sys.argv[1] if len(sys.argv) > 1 else ""), "--force" in sys.argv
if cmd == "export":
    if labelling.CSV_PATH.exists() and not force:
        sys.exit(f"{labelling.CSV_PATH} exists and may hold your labels; not overwritten "
                 "(make eval-labels FORCE=1 to replace it)")
    n = labelling.export()
    print(f"{n} rows -> {labelling.CSV_PATH} (gitignored; UPRNs only, but EPC-derived: keep it local)")
elif cmd == "import":
    r = labelling.import_labels()
    if r.errors:
        print(f"{len(r.errors)} problem(s); nothing was written:")
        for e in r.errors:
            print("  -", e)
        sys.exit(1)
    print(f"imported: {r.checked} checked, {r.unchecked} unchecked, {r.corrected} with corrections")
    print(f"-> eval/questions.jsonl, {labelling.PRIVATE}, {labelling.NOTES}")
else:
    sys.exit("usage: labelling.py export [--force] | import")
