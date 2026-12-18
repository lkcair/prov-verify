import json
import os
import re
import statistics
from math import comb
from pathlib import Path

from params import MINICHECK_THRESHOLD, WRONG_FACTOR

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
OUT = ROOT / "paper" / "gen-numbers.tex"
THESIS = Path("thesis")

ROWS = {"writer_number": "WNum", "writer_binding": "WBind", "market_value": "Mkt", "filings_value": "Fil",
        "solvency_value": "Solv", "entity": "Entity", "inputs": "Inputs", "summary": "Summary", "direction": "Dir",
        "notrace": "NoTrace", "control": "Ctrl", "sentence": "Sent", "evidence": "Evid", "all": "All"}
COLUMNS = {"spans": "Spans", "span_search": "Search", "lineage": "Lineage", "closure": "Closure", "presence": "Pres",
           "nli": "Nli", "hhem": "Hhem", "minicheck": "Mini", "llm_text": "Text", "checks": "Checks",
           "llm_origin": "Origin", "prov_verify": "PV"}
DEPLOYED = {"drafts": "Drafts", "figure_checks": "FigChecks", "figure_fail": "FigFail", "verdicts": "Verdicts",
            "verdict_fail": "VerdictFail", "drafts_sent_back": "SentBack", "runs_sent_back": "RunsSentBack",
            "runs_final_clean": "RunsFinalClean", "figure_fail_number_match": "FailAbsent",
            "figure_fail_binding": "FailBinding", "figure_fail_recomputation": "FailComputed",
            "figure_fail_value_match": "FailValue", "verdicts_on_graph": "OnGraph", "approval_approve": "Approved",
            "approval_reject": "Rejected", "approval_edit": "Returned", "routings": "Routings",
            "routing_left_out": "LeftOut", "sentences": "Sentences", "type_fact": "TFact", "type_derived": "TDerived",
            "type_assessment": "TAssess", "type_outlook": "TOutlook"}


def load(name):
    return json.loads((DATA / f"{name}.json").read_text())


def pct(a, b, digits=0):
    return f"{100 * a / b:.{digits}f}"


def num(x):
    return f"{x:,}"


def median(rows, key):
    return statistics.median(r[key] for r in rows)


def mcnemar(b, c):
    n, k = b + c, min(b, c)
    return 1.0 if n == 0 else min(1.0, 2 * sum(comb(n, i) for i in range(k + 1)) / 2 ** n)


def ptext(x):
    return "$p<0.001$" if x < 0.001 else f"$p={x:.3f}$"


def runs(m):
    real = [r for r in load("census") if r["run"].startswith("lab-2026")
            and not json.loads((ROOT / "data" / "runs" / r["run"] / "meta.json").read_text()).get("copy_of")]
    m["NRunsAll"] = len(real)
    m["NPublished"] = sum(r["status"] == "published" for r in real)
    m["NTickers"] = len({r["ticker"] for r in real if r["ticker"]})
    for key, name in DEPLOYED.items():
        m["Dep" + name] = num(load("deployment").get(key, 0))
    labels = load("identity-labels")
    m["IdOtherItems"] = sum(len(v["another_entity"]) for v in labels.values())
    m["IdOtherRuns"] = sum(bool(v["another_entity"]) for v in labels.values())
    m["IdTickerItems"] = sum(len(v["same_entity_by_ticker"]) for v in labels.values())
    m["IdTickerRuns"] = sum(bool(v["same_entity_by_ticker"]) for v in labels.values())
    faults = [f for f in load("faults") if f["run"] != "lab-20261116T191210-b89ded"]
    assert all(f["failed"] for f in faults), "a contract check missed an injected fault"
    m["FaultN"] = len(faults)
    m["FaultSpanOk"] = sum(all(s["status"] != "ERROR" for s in f["spans"]) for f in faults)


def numbers(m):
    fig = load("figures")
    assert set(load("judge-u/key")) == {r["run"] for r in fig["proof_runs"]}, "RQ1 and RQ2 use different runs"
    m["FigRuns"] = len(fig["proof_runs"])
    perturbed = fig["perturb"].values()
    for typ, short in (("structured", "St"), ("text", "Tx")):
        m[f"Bind{short}N"] = num(sum(v.get(f"n_{typ}", 0) for v in perturbed))
        m[f"Bind{short}Caught"] = num(sum(v.get(f"binding_{typ}", 0) for v in perturbed))
    ps = load("proof-sources")
    m["PubSt"], m["PubStProven"] = ps["structured"], ps["structured_proven"]
    m["PubTx"], m["PubTxPage"] = ps["finding"], ps["finding_page"]
    return fig["methods_final"].get("statement match", 0)


def matrix(m):
    mx = load("matrix")
    for row, cell in mx.items():
        m[f"Mx{ROWS[row]}N"] = num(cell.get("n", 0))
        for col, short in COLUMNS.items():
            m[f"Mx{ROWS[row]}{short}"] = num(cell.get(col, 0))
    assert mx["summary"]["n"] - mx["summary"]["checks"] == 1, "the text describes one summary that only the verifier flagged"
    ctrl = mx["control"]
    m["MxCtrlBoth"] = num(ctrl["checks"] + ctrl["llm_origin"] - ctrl["prov_verify"])
    for row, short in (("all", "All"), ("sentence", "Sent"), ("evidence", "Evid")):
        m[f"Mc{short}Text"] = ptext(mcnemar(mx[row]["only_pv_llm_text"], mx[row]["only_llm_text_pv"]))
        m[f"Mc{short}Mini"] = ptext(mcnemar(mx[row]["only_pv_minicheck"], mx[row]["only_minicheck_pv"]))
    valid = {(r["run"], r["id"]): r.get("valid", True) for r in load("levels-local") if r["set"] == "judge-u"}
    built = [(run, k["id"]) for run, ks in load("judge-u/key").items() for k in ks if k["kind"] != "control"]
    m["MxBuilt"], m["MxLeftOut"] = len(built), sum(not valid[c] for c in built)
    m["UCalls"] = sum(1 for f in (DATA / "judge-u").glob("lab-*.json") if not f.name.endswith(".reply.json"))
    flags = load("ctrl-flags")["tally"]
    m["CFNoPage"], m["CFLacks"] = flags.get("page not fetched", 0), flags.get("origin lacks the content", 0)
    rep = load("judge-u-repeat")
    m["RepeatAgree"], m["RepeatN"], m["RepeatRuns"] = rep["agree"], rep["n"], rep["runs"]
    again = rep["errors"]
    m["RepeatErrors"], m["RepeatPV"], m["RepeatPVAgain"] = again["n"], again["prov_verify_first"], again["prov_verify_again"]
    m["RepeatText"], m["RepeatTextAgain"] = again["text_first"], again["text_again"]


def inference(m):
    inf = load("inference")
    claims = [c for r in inf for c in r["claims"]]
    m["InfRuns"] = len(inf)
    m["InfClaims"] = len(claims)
    m["InfSameTool"] = sum(c["asserted_tool"] == c["depends_tool"] for c in claims)
    m["InfSameToolPct"] = pct(m["InfSameTool"], len(claims))
    m["InfAddsTool"] = sum(c["depends_only"] > 0 for c in claims)
    m["InfAddsToolMax"] = max(c["depends_only"] for c in claims)
    m["InfAccDiff"] = sum(not c["same_accountable"] for c in claims)
    m["InfUntypedMed"] = f"{median(claims, 'untyped_nodes'):g}"
    m["InfLineageMed"] = f"{median(claims, 'asserted_nodes'):g}"
    m["InfFactsMed"] = num(int(median(inf, "facts")))
    m["InfClosedMed"] = num(int(median(inf, "closed")))
    m["InfSecMed"] = f"{median(inf, 'seconds'):.2f}"
    m["InfSecMax"] = f"{max(r['seconds'] for r in inf):.2f}"

    imp = load("impact")
    m["ImpShared"] = imp["shared_documents"]
    m["ImpDirect"] = num(imp["pairs_direct"])
    m["ImpInferred"] = num(imp["pairs_inferred"])
    filing = next(t for t in imp["top"] if "aapl-20260627" in t["doc"])
    m["ImpExRuns"], m["ImpExDirect"], m["ImpExInferred"] = filing["runs"], filing["direct"], filing["inferred"]
    m["ImpLineage"] = num(imp["pairs_lineage"])
    m["ImpOnly"] = num(imp["pairs_inferred"] - imp["pairs_lineage"])
    m["ImpExLineage"], m["ImpExOnly"] = filing["lineage"], filing["inferred"] - filing["lineage"]

    links = load("link-levels")
    got = links["reach"]
    assert got["sentences|rules_add"] == m["InfAddsTool"], "link levels and inference disagree on rule-added outputs"
    assert got["sentences|recorded"] == 0, "the abstract says that the recorded links reach no origin"
    m["LkJoinDesk"], m["LkJoinFindings"] = got["joined|desk"], got["joined|findings"]
    for group, short in (("item", "Item"), ("item_filings_analyst", "ItemFil"), ("item_solvency_analyst", "ItemSolv"),
                         ("item_market_analyst", "ItemMkt"), ("item_research_team", "ItemRes")):
        m[f"Lk{short}N"], m[f"Lk{short}Declared"], m[f"Lk{short}Matched"] = (got[f"{group}|n"], got[f"{group}|declared"],
                                                                         got[f"{group}|matched"])
    m["LkJoinedN"], m["LkJoinedAgree"] = num(got["joined_records|n"]), num(got["joined_records|agree"])
    m["LkItemFilOnly"] = got["item_filings_analyst|matched"] - got["item_filings_analyst|declared"]
    assert got["item|matched"] == got["item|n"], "the text says that the inferred links reach the origin of every changed item"
    for group, short in (("sentences", "Sent"), ("before", "Err"), ("filings_analyst", "Fil"), ("solvency_analyst", "Solv"),
                         ("market_analyst", "Mkt"), ("research_team", "Res")):
        m[f"Lk{short}N"] = num(got[f"{group}|n"])
        for level, name in (("recorded", "Recorded"), ("declared", "Declared"), ("matched", "Matched"), ("rules", "Rules")):
            m[f"Lk{short}{name}"] = num(got[f"{group}|{level}"])
    for level, name in (("declared", "Declared"), ("matched", "Matched"), ("rules", "Rules")):
        m[f"LkOut{name}"] = num(got[f"sentences|{level}_outputs"])
        m[f"LkPairs{name}"] = num(links["pairs"][level])
        m[f"LkFiling{name}"] = links["filing"][level]
    assert links["pairs"]["rules"] == imp["pairs_inferred"] and links["filing"]["rules"] == filing["inferred"]
    m["LkPairsOnlyRules"] = num(links["pairs"]["rules"] - links["pairs"]["matched"])
    m["LkFilingOnlyRules"] = links["filing"]["rules"] - links["filing"]["matched"]
    m["LkFilingUncited"] = links["filing"]["rules"] - filing["direct"]

    cost = load("lineage-cost")
    assert sum(r["same"] for r in cost) == sum(r["claims"] for r in cost) == m["InfClaims"], "closure differs from traversal"
    m["LcEdgesMed"] = num(round(median(cost, "edges")))
    m["LcRowsMed"] = num(round(median(cost, "closure_rows")))
    m["LcRatio"] = f"{statistics.median(r['closure_rows'] / r['edges'] for r in cost):.1f}"
    m["LcBuildMs"] = f"{1000 * median(cost, 'build_s'):.1f}"
    m["LcTraverseUs"] = f"{1e6 * median(cost, 'traverse_s'):.0f}"
    m["LcUntypedUs"] = f"{1e6 * median(cost, 'untyped_s'):.0f}"
    m["LcLookupUs"] = f"{1e6 * median(cost, 'lookup_s'):.1f}"

    order = load("order-bound")
    total = {k: sum(r[k] for r in order) for k in ("pairs", "later", "sentences_with_later", "added", "added_later",
                                                    "added_sentences")}
    assert total["added_sentences"] == m["InfAddsTool"], "order-bound and inference disagree on rule-added inputs"
    m["ObPairs"] = num(total["pairs"])
    m["ObLater"] = total["later"]
    m["ObLaterPct"] = f"{100 * total['later'] / total['pairs']:.1f}"
    m["ObSentences"] = total["sentences_with_later"]
    m["ObAdded"] = total["added"]
    m["ObAddedLater"] = total["added_later"]
    m["ObLineageLater"] = total["later"] - total["added_later"]


def record(m, statement_matches):
    seal = load("seal")
    m["ChainLen"] = seal["length"]
    m["ChainIntact"] = seal["intact"]
    m["ChainLinked"] = seal["linked"]
    m["ChainChanged"] = seal["changed_detected"]
    m["ChainInner"] = seal["inner"]
    m["ChainResealed"] = seal["reseal_detected"]
    m["ChainRemoved"] = seal["removal_detected"]
    m["ChainSecPer"] = f"{seal['verify_seconds'] / seal['length']:.2f}"

    shapes = load("shapes")
    m["ShapeRecords"] = len(shapes)
    m["ShapeConform"] = sum(r["conforms"] for r in shapes)
    m["ShapeBroken"] = sum(len(r["broken"]) for r in shapes)
    m["ShapeRejected"] = sum(v["rejected"] for r in shapes for v in r["broken"].values())
    m["ShapeSecMax"] = f"{max(r['seconds'] for r in shapes):.1f}"

    marks = load("marks")
    m["MarkDeclared"] = f"{marks['declared']:,}"
    m["MarkInferred"] = f"{marks['inferred']:,}"
    m["MarkObserved"] = f"{marks['used'] + marks['generated']:,}"

    audits = load("audits")
    assert audits["a1"]["numbers"] == statement_matches, "audit A1 differs from the figure census"
    assert (audits["a2"]["direct"], audits["a2"]["inferred"]) == (m["ImpExDirect"], m["ImpExInferred"])
    m["AudStmtN"] = audits["a1"]["numbers"]
    m["AudStmtRuns"] = audits["a1"]["runs"]
    for agent, count in audits["a1"]["agents"].items():
        m["AudStmt" + "".join(w.title() for w in agent.split("_"))] = count
    m["AudChecksN"] = len(audits["a3"]["checks"])
    m["AudAccN"] = len(audits["a3"]["accountable"])

    why = load("why")
    shapley = [j for j in why if j["method"] == "shapley"]
    phis = [p["shapley"] for j in shapley for p in j["result"]["players"]]
    m["WhyClaims"] = len({(j["run"], j["claim_id"]) for j in why})
    m["WhyReplays"] = sum(j["result"].get("replays", 0) for j in shapley) + sum(
        j["result"]["repeats"] * (1 + len(j["result"]["removed"])) for j in why if j["method"] == "counterfactual")
    m["WhyPhiMin"], m["WhyPhiMax"] = f"{min(phis):.2f}", f"{max(phis):.2f}"


def setup(m):
    m["ParWrongPct"] = round((WRONG_FACTOR - 1) * 100)
    m["ParMiniThreshold"] = MINICHECK_THRESHOLD
    prompt = (Path(__file__).resolve().parent / "vendor" / "report_figure.py").read_text()
    m["ParClaimsMin"], m["ParClaimsMax"] = re.search(r"Write (\d+) to (\d+) claims", prompt).groups()
    m["HostCores"] = os.cpu_count()
    kb = int(next(line for line in open("/proc/meminfo") if line.startswith("MemTotal")).split()[1])
    m["HostMemGB"] = round(kb / 1e6)


def third(m):
    names = {"tradingagents": "Ta", "tradingagents-declared": "TaDec", "adk": "Adk", "adk-declared": "AdkDec"}
    if (DATA / "third-trail-injected-flags.json").exists():
        names["trail-injected"] = "Tri"
    methods = {"PV": "prov_verify", "Text": "llm_text", "Search": "span_search", "Presence": "presence", "Nli": "nli",
               "Hhem": "hhem", "Mini": "minicheck", "Checks": "checks", "Origin": "llm_origin", "Spans": "spans",
               "Lineage": "lineage"}
    for name, key in names.items():
        cells, tally = load(f"third-{name}-matrix"), load(f"third-{name}/tally")
        flags = load(f"third-{name}-flags")
        m[f"Tp{key}Runs"], m[f"Tp{key}NumSent"] = tally["runs"], num(tally["numeric_sentences"])
        m[f"Tp{key}Bound"] = num(tally["bound_sentences"])
        m[f"Tp{key}RunsWithCases"] = sum(1 for v in load(f"third-{name}/cases").values() if v)
        m[f"Tp{key}BoundPct"] = pct(tally["bound_sentences"], tally["numeric_sentences"])
        for cell, label in (("all", "Err"), ("control", "Ctrl")):
            m[f"Tp{key}{label}N"] = num(cells[cell]["n"])
            for short, column in methods.items():
                m[f"Tp{key}{label}{short}"] = num(cells[cell].get(column, 0))
        for row, label in (("writer_number", "WNum"), ("analyst_number", "ANum"), ("analyst_direction", "ADir")):
            cell = cells.get(row, {})
            m[f"Tp{key}{label}N"] = cell.get("n", 0)
            m[f"Tp{key}{label}PV"], m[f"Tp{key}{label}Text"] = cell.get("prov_verify", 0), cell.get("llm_text", 0)
            m[f"Tp{key}{label}Origin"], m[f"Tp{key}{label}Mini"] = cell.get("llm_origin", 0), cell.get("minicheck", 0)
        direction = [cells[r] for r in ("writer_direction", "analyst_direction") if r in cells]
        m[f"Tp{key}DirN"] = sum(c["n"] for c in direction)
        m[f"Tp{key}DirPV"] = sum(c["prov_verify"] for c in direction)
        m[f"Tp{key}DirText"] = sum(c["llm_text"] for c in direction)
        m[f"Tp{key}DirChecks"] = sum(c["checks"] for c in direction)
        errors = [f for f in flags if f["row"] != "control"]
        b_ = sum(f["prov_verify"] and not f["llm_text"] for f in errors)
        c_ = sum(f["llm_text"] and not f["prov_verify"] for f in errors)
        m[f"Tp{key}Mc"] = ptext(mcnemar(b_, c_))
        origin_b = sum(f["llm_origin"] and not f["llm_text"] for f in errors)
        origin_c = sum(f["llm_text"] and not f["llm_origin"] for f in errors)
        m[f"Tp{key}McOrigin"] = ptext(mcnemar(origin_b, origin_c))
        assert cells["all"]["n"] == sum(c["n"] for r, c in cells.items() if r not in ("all", "control"))
    trail, tflags = load("third-trail-matrix"), load("third-trail-flags")
    for cat, label in (("Tool-related", "Tool"), ("Language-only", "Lang"), ("control", "Ctrl")):
        m[f"TpTr{label}N"], m[f"TpTr{label}Rec"], m[f"TpTr{label}Text"] = (trail[cat]["n"], trail[cat]["provenance"],
                                                                         trail[cat]["text"])
        m[f"TpTr{label}NoOut"] = trail[cat]["no_tool_output"]
    errs = [f for f in tflags if f["category"] != "control"]
    m["TpTrErrN"] = len(errs)
    m["TpTrErrRec"] = sum(f["provenance"] for f in errs)
    m["TpTrErrText"] = sum(f["text"] for f in errs)
    m["TpTrErrNoOut"] = trail["Tool-related"]["no_tool_output"] + trail["Language-only"]["no_tool_output"]
    m["TpTrTraces"] = len({f["trace"] for f in tflags})
    base = ROOT / "data" / "third" / "trail" / "benchmarking"
    m["TpTrAll"] = len(list(base.glob("processed_annotations_*/*.json")))
    source = (Path(__file__).resolve().parent / "third_party" / "cases.py").read_text()
    m["TpPerCell"] = int(re.search(r"^PER_CELL = (\d+)", source, re.M).group(1))
    m["TpTrMc"] = ptext(mcnemar(sum(f["provenance"] and not f["text"] for f in errs),
                                sum(f["text"] and not f["provenance"] for f in errs)))
    ctrl = [f for f in tflags if f["category"] == "control"]
    m["TpTrCtrlMc"] = ptext(mcnemar(sum(f["provenance"] and not f["text"] for f in ctrl),
                                    sum(f["text"] and not f["provenance"] for f in ctrl)))
    if all(f.get("prov_verify") is not None and f.get("minicheck") is not None for f in tflags):
        out_e = [f for f in errs if f["outputs_before"]]
        for name, group in (("Err", errs), ("Ctrl", ctrl), ("ErrOut", out_e),
                            ("ErrNoOutput", [f for f in errs if not f["outputs_before"]]),
                            ("CtrlOut", [f for f in ctrl if f["outputs_before"]])):
            m[f"TpTr{name}Count"] = len(group)
            for key, label in (("text", "Task"), ("provenance", "AllOut"), ("origin", "Origin"), ("code", "Code"),
                               ("prov_verify", "PV"), ("nli", "Nli"), ("hhem", "Hhem"), ("minicheck", "Mini")):
                m[f"TpTr{name}{label}"] = sum(bool(f[key]) for f in group)
        m["TpTrCodeAlone"] = sum(f["code"] and not f["origin"] for f in errs)
        for name, group in (("Err", errs), ("Ctrl", ctrl)):
            for a, label in (("origin", "Origin"), ("prov_verify", "PV")):
                m[f"TpTr{name}Mc{label}"] = ptext(mcnemar(sum(f[a] and not f["text"] for f in group),
                                                          sum(f["text"] and not f[a] for f in group)))
    pflags_path = DATA / "third-trail-prov-flags.json"
    pflags = json.loads(pflags_path.read_text()) if pflags_path.exists() else []
    if pflags and all(f["llm_text"] is not None and f["llm_origin"] is not None for f in pflags):
        perr = [f for f in pflags if f["category"] != "control"]
        pctl = [f for f in pflags if f["category"] == "control"]
        cols = (("prov_verify", "PV"), ("checks", "Checks"), ("llm_origin", "Origin"), ("llm_text", "Text"),
                ("span_search", "Search"), ("presence", "Presence"), ("nli", "Nli"), ("hhem", "Hhem"),
                ("minicheck", "Mini"), ("lineage", "Lineage"), ("spans", "Spans"), ("figure", "Figure"),
                ("claimed_source", "Claimed"), ("handoff", "Handoff"))
        groups = (("Err", perr), ("Ctrl", pctl), ("ErrOut", [f for f in perr if f["outputs_before"]]),
                  ("ErrNoOut", [f for f in perr if not f["outputs_before"]]),
                  ("CtrlOut", [f for f in pctl if f["outputs_before"]]))
        for name, group in groups:
            m[f"TpTrp{name}N"] = len(group)
            for key, label in cols:
                m[f"TpTrp{name}{label}"] = sum(bool(f[key]) for f in group)
        for name, group in (("Err", perr), ("Ctrl", pctl)):
            for a, label in (("prov_verify", "PV"), ("llm_origin", "Origin")):
                m[f"TpTrp{name}Mc{label}"] = ptext(mcnemar(sum(f[a] and not f["llm_text"] for f in group),
                                                           sum(f["llm_text"] and not f[a] for f in group)))
        rows = json.loads((DATA / "third-trail-prov-checks.json").read_text())
        m["TpTrpLinkedSteps"] = sum(r["linked"] > 0 for r in rows)
        rec = load("third-trail-prov-records")
        m["TpTrpRecords"], m["TpTrpToolCalls"], m["TpTrpModelCalls"] = rec["records"], num(rec["tool"]), num(rec["model"])
        m["TpTrpFailedCalls"], m["TpTrpInferred"] = rec["failed"], rec["inferred"]
    both = [load(f"third-{n}-matrix")["all"] for n in ("tradingagents", "adk")]
    if (DATA / "third-trail-injected-matrix.json").exists():
        three = both + [load("third-trail-injected-matrix")["all"]]
        m["TpThreeN"], m["TpThreePV"] = num(sum(c["n"] for c in three)), num(sum(c["prov_verify"] for c in three))
        m["TpThreeText"] = num(sum(c["llm_text"] for c in three))
    m["TpBothN"] = num(sum(c["n"] for c in both))
    m["TpBothPV"] = num(sum(c["prov_verify"] for c in both))
    m["TpBothText"] = num(sum(c["llm_text"] for c in both))
    rep = load("third-repeat")
    m["TpRepN"] = num(sum(c["decisions"] for c in rep.values()))
    m["TpRepSame"] = num(sum(c["same"] for c in rep.values()))
    cost = load("third-cost")
    for system, key in (("tradingagents", "Ta"), ("adk", "Adk")):
        c = cost[system]
        m[f"Tp{key}Records"] = c["records"]
        m[f"Tp{key}Facts"], m[f"Tp{key}Closed"] = num(round(c["facts"])), num(round(c["closed"]))
        m[f"Tp{key}CloseS"] = f"{c['close_s']:.2f}"
        m[f"Tp{key}TraverseUs"], m[f"Tp{key}LookupUs"] = f"{c['traverse_us']:.1f}", f"{c['lookup_us']:.2f}"
    later = load("third-later")
    m["TpLaterN"], m["TpLaterReport"] = num(later["numbers"]), num(later["in_report"])
    m["TpLaterTool"], m["TpLaterDebate"], m["TpLaterNowhere"] = later["in_tool_only"], later["debate_only"], later["nowhere"]
    m["TpEmptyRuns"] = later["empty_report_runs"]
    assert later["numbers"] == later["in_report"] + later["in_tool_only"] + later["debate_only"] + later["nowhere"]
    own = load("third-own")
    for system, key in (("tradingagents", "Ta"), ("adk", "Adk")):
        o = own[system]
        m[f"TpOwn{key}Claims"], m[f"TpOwn{key}Judged"] = o["claims"], o["judged"]
        m[f"TpOwn{key}Flagged"] = len(o["flagged"])
        m[f"TpOwn{key}Partial"] = o.get("partially_supported", 0)
        m[f"TpOwn{key}Supported"] = o.get("supported", 0)
        m[f"TpOwn{key}Contra"], m[f"TpOwn{key}Unsup"] = o.get("contradicted", 0), o.get("unsupported", 0)
        m[f"TpOwn{key}FlagRuns"] = len({f["run"] for f in o["flagged"]})
    human = load("third-own-human")["labels"]
    assert len(human) == sum(len(own[s]["flagged"]) for s in ("tradingagents", "adk"))
    m["TpOwnHumanN"] = len(human)
    m["TpOwnHumanAgree"] = sum(h["agree"] for h in human)
    m["TpOwnHumanMiss"] = len(human) - m["TpOwnHumanAgree"]


def main():
    m = {}
    runs(m)
    statement_matches = numbers(m)
    matrix(m)
    inference(m)
    record(m, statement_matches)
    setup(m)
    third(m)
    n = lambda key: int(str(m[key]).replace(",", ""))
    sums = [("DepFigFail", ["DepFailAbsent", "DepFailBinding", "DepFailComputed", "DepFailValue"]),
            ("DepSentences", ["DepTFact", "DepTDerived", "DepTAssess", "DepTOutlook"]),
            ("MxSentN", ["MxWNumN", "MxWBindN"]),
            ("MxEvidN", ["MxMktN", "MxFilN", "MxSolvN", "MxEntityN", "MxInputsN", "MxSummaryN", "MxDirN"]),
            ("MxAllN", ["MxSentN", "MxEvidN"]), ("MxCtrlOrigin", ["CFNoPage", "CFLacks"]),
            ("LkItemN", ["LkItemFilN", "LkItemSolvN", "LkItemMktN", "LkItemResN"]),
            ("LkItemDeclared", ["LkItemFilDeclared", "LkItemSolvDeclared", "LkItemMktDeclared", "LkItemResDeclared"])]
    for total, parts in sums:
        assert n(total) == sum(n(k) for k in parts), f"{total} differs from the sum of its parts"
    assert n("MxCtrlPV") == n("MxCtrlChecks") + n("MxCtrlOrigin") - n("MxCtrlBoth")
    assert n("LkSentMatched") - n("LkSentDeclared") == n("LkJoinDesk") + n("LkJoinFindings")
    assert n("MxBuilt") - n("MxLeftOut") == n("MxAllN") and n("LkItemN") == n("MxEvidN")
    OUT.write_text("".join(f"\\newcommand{{\\{k}}}{{{v}}}\n" for k, v in m.items()))
    out = Path(os.environ.get("THESIS_OUT", THESIS))
    if out.exists():
        (out / "gen-verify.tex").write_text("".join(f"\\newcommand{{\\Ver{k}}}{{{v}}}\n" for k, v in m.items()))
    print(len(m), "macros")


if __name__ == "__main__":
    main()
