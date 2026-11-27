# --- Shazil: error analysis — where does the remaining gap in correctness come from? ---
# Code written with help from Claude (Anthropic, Claude Opus 5.5). Disclosed per directives §9.
#
# Asked for in Prof. Elhamod's presentation feedback: "Debug the source... Is it RAG? reasoning?
# old model?" Prompt v3 missed 7 of 42 runs, on 4 agreements (MAT, CVGI, AMN, SGC). For each of them
# we run the same agreement under controlled changes, one at a time:
#
#   normal    the app exactly as it is (same chunks, same model)            -> the baseline
#   oracle    Gemini gets ONLY the correct section (+ cover page)           -> retrieval taken out
#   bigger    the normal chunks, but a stronger Gemini model                -> model size taken out
#
# Reading the result for each agreement:
#   - correct section missing from what we sent .................. RAG (retrieval)
#   - oracle fixes it ............................................. RAG noise (too many other chunks)
#   - oracle still wrong, bigger model fixes it ................... model too small
#   - oracle and bigger model both wrong .......................... reading the document itself:
#     reasoning about dates/tables, or a document problem (e.g. a redline whose crossed-out number
#     is lost when HTML becomes text) -> see the "document checks" printed for each agreement
#
# Usage (from the repo folder):
#   py eval/error_analysis.py --bigger <model name>      e.g. a Pro model your key can use
#   py eval/error_analysis.py                            normal + oracle only
#   py eval/error_analysis.py --list-models              print the models your key can call
#   py eval/error_analysis.py --only 12 --runs 1         one agreement, one run (cheap test)

import argparse
import csv
import datetime
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "cache")
TEST_SET = os.path.join(HERE, "test_set.csv")
MISSED_ROWS = ["4", "8", "12", "14"]     # MAT, CVGI, AMN, SGC: every row v3 got wrong at least once

# What v3 answered on the missed runs (results_extract-v3_20261107_1628.csv), for the printout.
V3_ANSWERS = {"4": "3.75 (run 1), 4.00 (run 2)", "8": "6.50 both runs", "12": "4.75 both runs",
              "14": "4.50 both runs"}


def base_section(s):
    m = re.search(r"\d{1,2}\.\d{1,2}", s or "")
    return m.group(0) if m else (s or "").strip()


def level_text(x):
    """3.75 -> '3.75', 7.0 -> '7.00': how a level is written in an agreement ('3.75 to 1.00')."""
    return f"{float(x):.2f}"


def pick_leverage(covenants, expected_name):
    from run_eval import pick_covenant
    return pick_covenant(covenants, expected_name)


def run_once(chunks, vectors, definitions, prompt, picked_override=None, model=None):
    """One extraction. picked_override replaces retrieval (oracle); model replaces the model."""
    import extractor
    saved_gather, saved_model = extractor.gather_chunks, extractor.GEN_MODEL
    try:
        if picked_override is not None:
            extractor.gather_chunks = lambda c, v: picked_override
        if model:
            extractor.GEN_MODEL = model
        return extractor.extract_covenants(chunks, vectors, definitions, prompt, "extract-v3")
    finally:
        extractor.gather_chunks, extractor.GEN_MODEL = saved_gather, saved_model


def document_checks(html, chunks, row):
    """Facts about the document itself, no model involved."""
    sec = base_section(row["expected_section"])
    sec_text = " ".join(c["text"] for c in chunks if base_section(c["section"]) == sec)
    exp = level_text(row["expected_level"])
    redline_tags = len(re.findall(r"<(?:strike|del|s)\b|line-through", html, re.I))
    insert_tags = len(re.findall(r"<ins\b|text-decoration:\s*underline", html, re.I))
    return {
        "expected_level_in_section_text": exp in sec_text,
        "different_levels_in_section": sorted(set(re.findall(r"\b(\d{1,2}\.\d{2}) to 1\.00", sec_text))),
        "strike_through_marks_in_html": redline_tags,
        "underline_marks_in_html": insert_tags,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bigger", default="", help="a stronger Gemini model name, e.g. a Pro model")
    ap.add_argument("--runs", type=int, default=2)
    ap.add_argument("--only", default="", help="comma-separated row ids, e.g. 12")
    ap.add_argument("--list-models", action="store_true")
    args = ap.parse_args()

    if args.list_models:
        from retrieval import client
        for m in client.models.list():
            if "generateContent" in (getattr(m, "supported_actions", None) or []):
                print(m.name)
        return

    import prompts
    from extractor import gather_chunks, GEN_MODEL
    from pipeline import load_document, doc_id

    rows = [r for r in csv.DictReader(open(TEST_SET, encoding="utf-8")) if r["id"] in MISSED_ROWS]
    if args.only:
        rows = [r for r in rows if r["id"] in {x.strip() for x in args.only.split(",")}]

    print(f"Normal model: {GEN_MODEL} | bigger model: {args.bigger or '(not run)'} | runs: {args.runs}\n")
    records, verdicts = [], []
    for row in rows:
        url = row["agreement_url"].strip()
        exp = float(row["expected_level"])
        sec = base_section(row["expected_section"])
        chunks_all, chunks, vectors, definitions = load_document(url, cache_dir=CACHE)
        html = open(os.path.join(CACHE, doc_id(url) + ".htm"), encoding="utf-8").read()

        picked = gather_chunks(chunks, vectors)
        sent = " ".join(c["text"] for c in picked)
        in_picked = any(base_section(c["section"]) == sec for c in picked)
        oracle = [{**c, "score": None} for c in chunks if base_section(c["section"]) == sec]
        cover = next((c for c in chunks if c["section"] == "front"), None)
        if cover:
            oracle = [{**cover, "score": None}] + oracle
        docs = document_checks(html, chunks_all, row)

        print(f'=== row {row["id"]} {row["ticker"]} ({row["case_type"]}) — expected {exp:.2f} in {row["expected_section"]};'
              f' v3 said {V3_ANSWERS[row["id"]]}')
        print(f'  retrieval: correct section among the {len(picked)} chunks sent: {in_picked}; '
              f'expected level "{level_text(exp)}" in the text sent: {level_text(exp) in sent}')
        print(f'  document:  {docs}')

        conditions = [("normal", None, None), ("oracle", oracle, None)]
        if args.bigger:
            conditions.append(("bigger", None, args.bigger))
        scores, failed = {}, []
        for name, override, model in conditions:
            hits, errors = 0, 0
            for k in range(args.runs):
                res = run_once(chunks, vectors, definitions, prompts.EXTRACT_PROMPT_V3, override, model)
                level, section, ok = "", "", False
                if res["status"] == "ok":
                    c = pick_leverage(res["data"]["covenants"], row["expected_covenant_name"])
                    if c:
                        level, section = c.get("level"), c.get("section")
                        try:
                            ok = abs(float(level) - exp) < 0.005 and base_section(section) == sec
                        except (TypeError, ValueError):
                            ok = False
                hits += ok
                errors += res["status"] != "ok"
                records.append({"id": row["id"], "ticker": row["ticker"], "condition": name, "run": k + 1,
                                "model": model or GEN_MODEL, "status": res["status"], "error": str(res.get("error", ""))[:200], "pred_level": level,
                                "pred_section": section, "correct": ok,
                                "section_in_retrieved": in_picked if name != "oracle" else True,
                                "tokens_in": res.get("tokens_in", 0)})
                why = "" if res["status"] == "ok" else f'  <- {res["status"]}: {str(res.get("error", ""))[:150]}'
                if res["status"] == "ok" and not level:
                    why = f'  <- no leverage covenant returned: {[(c.get("name"), c.get("level")) for c in res["data"]["covenants"]]}'
                print(f'  {name:<7} run {k + 1}: {"CORRECT" if ok else "wrong  "} level {level!s:<6} section {section}{why}')
            scores[name] = hits
            if errors == args.runs:
                failed.append(name)

        n = args.runs
        if not in_picked:
            verdict = "RAG: the correct section never reached the model"
        elif scores["oracle"] > scores["normal"]:
            verdict = "RAG noise: correct with only the right section, wrong with all 10 chunks"
        elif args.bigger and scores["bigger"] > scores["normal"]:
            verdict = "model size: the stronger model fixes it"
        elif docs["strike_through_marks_in_html"]:
            verdict = "document format: a redline (crossed-out text in the HTML); the crossed-out number is kept as plain text, so old and new numbers look the same to the model"
        else:
            verdict = "reasoning: right text, still the wrong number (dates / table rows / amendment timing)"
        if failed:
            verdict = f"INCOMPLETE: {', '.join(failed)} returned errors on every run (see the <- lines); fix and rerun"
        elif scores["normal"] == n and scores["oracle"] == n:
            verdict = "no longer wrong in these runs (the original miss was random variation)"
        verdicts.append((row["id"], row["ticker"], verdict))
        print(f"  VERDICT: {verdict}\n")

    print("========== SUMMARY ==========")
    for rid, ticker, v in verdicts:
        print(f"row {rid:>3} {ticker:<5} {v}")

    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    path = os.path.join(HERE, f"error_analysis_{stamp}.csv")
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(records[0].keys()))
        w.writeheader()
        w.writerows(records)
    print(f"\nSaved every run to {path}")


if __name__ == "__main__":
    main()
