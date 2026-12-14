import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PAPER = ROOT / "paper"


def tt(text):
    rep = {"\\": "\\textbackslash{}", "{": "\\{", "}": "\\}", "_": "\\_", "#": "\\#", "%": "\\%", "$": "\\$",
           "&": "\\&", "~": "\\textasciitilde{}", "^": "\\textasciicircum{}"}
    return "".join(rep.get(ch, ch) for ch in text)


def code_block(text):
    lines = [tt(line).replace(" ", "~") for line in text.splitlines()]
    return "{\\ttfamily\\tiny\\raggedright " + "\\\\\n".join(lines) + "\\par}"


def audits(out=PAPER, prefix="gen-fig-", rows=False, anon=True):
    import ast
    from types import SimpleNamespace
    tree = ast.parse((ROOT / "code" / "audits.py").read_text())
    A = SimpleNamespace(**{t.targets[0].id: t.value.value for t in tree.body
                           if isinstance(t, ast.Assign) and isinstance(t.value, ast.Constant)
                           and isinstance(t.targets[0], ast.Name)})
    a = json.loads((ROOT / "data" / "audits.json").read_text())
    a1 = a["a1"]
    rows1 = [f"{tt(k)} & {v}" for k, v in a1["agents"].items()]
    ans1 = ("\\begin{tabular}{@{}lr@{}}\\toprule agent who wrote the statement & numbers \\\\ \\midrule\n"
            + " \\\\\n".join(rows1) + f" \\\\ \\midrule all, in {a1['runs']} runs & {a1['numbers']} \\\\ \\bottomrule\\end{{tabular}}")
    a2 = a["a2"]
    filing = json.loads((ROOT / "data" / "link-levels.json").read_text())["filing"]
    assert filing["rules"] == a2["inferred"], "the audit and the link levels disagree on the filing"
    ans2 = ("\\begin{tabular}{@{}lr@{}}\\toprule sentences & count \\\\ \\midrule\n"
            f"citing the filing & {a2['direct']} \\\\\n"
            f"reached by a traversal of the links & {filing['matched']} \\\\\n"
            f"that may depend on it, with the rules & {a2['inferred']} \\\\\n"
            f"runs reached & {a2['runs']} \\\\ \\bottomrule\\end{{tabular}}")
    a3 = a["a3"]
    rows3 = [f"{tt(l)} & {tt(o)} & {tt(b.split('-')[0])}" for l, o, b in a3["checks"]]
    ans3 = ("\\begin{tabular}{@{}lll@{}}\\toprule check & outcome & by \\\\ \\midrule\n" + " \\\\\n".join(rows3)
            + " \\\\ \\bottomrule\\end{tabular}\\\\[2pt]\n{\\scriptsize\\raggedright accountable: "
            + ", ".join(tt(x) for x in a3["accountable"]) + "\\par}")
    q3 = A.Q3_CHECKS % "C1" + "\n" + A.Q3_ACC % "C1"

    def panel(title, query, answer):
        if rows:
            return ("\\noindent\\begin{minipage}[t]{\\textwidth}\n{\\small\\textbf{" + title + "}}\\\\[3pt]\n"
                    "\\begin{minipage}[t]{0.52\\textwidth}\\vspace{0pt}\\fbox{\\parbox{\\dimexpr\\linewidth-2\\fboxsep-2\\fboxrule}{"
                    + code_block(query).replace("\\tiny", "\\scriptsize") + "}}\\end{minipage}\\hfill\n"
                    "\\begin{minipage}[t]{0.45\\textwidth}\\vspace{0pt}{\\scriptsize\\setlength{\\tabcolsep}{2.5pt}" + answer
                    + "}\\end{minipage}\n\\end{minipage}")
        return ("\\begin{minipage}[t]{0.32\\textwidth}\n{\\scriptsize\\textbf{" + title + "}}\\\\[2pt]\n"
                "\\fbox{\\parbox{\\dimexpr\\linewidth-2\\fboxsep-2\\fboxrule}{" + code_block(query) + "}}\\\\[3pt]\n"
                "{\\scriptsize\\setlength{\\tabcolsep}{2pt}" + answer + "}\n\\end{minipage}")
    body = ("\\\\[10pt]\n" if rows else "\\hfill\n").join([
        panel("(a) Which published numbers does only the statement of an agent support, and who wrote it?", A.Q1, ans1),
        panel("(b) Which published sentences may depend on the June-quarter 10-Q of Apple?", A.Q2, ans2),
        panel("(c) What stood between sentence C1 of an Apple report and its publication, and who is accountable for it?",
              q3, ans3)])
    if anon:
        body = body.replace("provvoc:", "\\vp{}:").replace("lab\\_report", "\\vagent{}")
    Path(out / f"{prefix}audits.tex").write_text(body + "\n")


def matrix(out=PAPER, prefix="gen-fig-", hit="blue", alarm="orange", system="\\name{}", w=1.17):
    f = ROOT / "data" / "matrix.json"
    if not f.exists():
        return
    m = json.loads(f.read_text())
    sections = [("Writer", [("writer_number", "Wrong number"), ("writer_binding", "Number bound to other evidence")]),
                ("Market analyst", [("market_value", "Changed value")]),
                ("Filings analyst", [("filings_value", "Changed value"), ("inputs", "Rate from wrong inputs")]),
                ("Solvency analyst", [("solvency_value", "Changed value")]),
                ("Any analyst", [("entity", "Item of another company")]),
                ("Research team", [("summary", "Misstated summary"), ("direction", "Reversed finding")]),
                ("All agents", [("notrace", "No trace in the cited text"), ("all", "All errors")]),
                ("", [("control", "Correct sentences flagged")])]
    cols = [("spans", "Failed\\\\calls"), ("span_search", "Search of\\\\outputs"), ("closure", "Transitive\\\\closure"),
            ("lineage", "Lineage\\\\graph"), ("presence", "Presence\\\\search"), ("nli", "NLI\\\\model"), ("hhem", "HHEM"),
            ("minicheck", "MiniCheck"), ("llm_text", "LLM\\\\verifier"), ("prov_verify", f"\\textbf{{{system}}}")]
    h, x0 = 0.42, 5.9
    lines = ["\\begin{tikzpicture}[font=\\footnotesize]"]
    groups = [(0, 2, "Logs and spans"), (2, 3, "Index"), (3, 4, "Provenance:\\\\links only"), (4, 9, "Cited text"),
              (9, 10, "Provenance:\\\\origin and rules")]
    for a, b, name in groups:
        xa, xb = x0 + a * w + 0.05, x0 + b * w - 0.05
        lines.append(f"\\draw[gray] ({xa:.2f},1.25) -- ({xb:.2f},1.25);")
        lines.append(f"\\node[align=center, font=\\scriptsize\\bfseries] at ({(xa + xb) / 2:.2f},1.6) {{{name}}};")
    for j, (_, label) in enumerate(cols):
        lines.append(f"\\node[align=center, font=\\scriptsize] at ({x0 + (j + 0.5) * w:.2f},0.7) {{{label}}};")
    y = 0.3
    for title, rows in sections:
        first = True
        for key, label in rows:
            if key not in m or not m[key].get("n"):
                continue
            y -= h + (0.12 if first else 0)
            cell = m[key]
            n = cell["n"]
            if first and title:
                lines.append(f"\\node[anchor=west, font=\\scriptsize\\itshape] at (0,{y:.2f}) {{{title}}};")
            first = False
            lines.append(f"\\node[anchor=east, font=\\scriptsize] at ({x0 - 0.1:.2f},{y:.2f}) {{{label} ({n})}};")
            for j, (c, _) in enumerate(cols):
                pct = 100 * cell.get(c, 0) / n
                col = alarm if key == "control" else hit
                shade = int(round(pct * 0.8))
                txt = "white" if shade > 45 else "black"
                bold = "\\bfseries" if c == "prov_verify" else ""
                lines.append(f"\\fill[{col}!{shade}!white] ({x0 + j * w + 0.03:.2f},{y - h / 2 + 0.03:.2f}) rectangle "
                             f"({x0 + (j + 1) * w - 0.03:.2f},{y + h / 2 - 0.03:.2f});")
                lines.append(f"\\node[text={txt}, font=\\scriptsize{bold}] at ({x0 + (j + 0.5) * w:.2f},{y:.2f}) {{{pct:.0f}\\%}};")
    k = len(cols) - 1
    lines.append(f"\\draw[black, line width=1pt] ({x0 + k * w:.2f},{y - h / 2:.2f}) rectangle ({x0 + (k + 1) * w:.2f},1.0);")
    lines.append("\\end{tikzpicture}")
    Path(out / f"{prefix}matrix.tex").write_text("\n".join(lines) + "\n")

if __name__ == "__main__":
    audits()
    matrix()
    import os
    diss = Path(os.environ.get("THESIS_OUT", "thesis"))
    if diss.exists():
        audits(diss, "gen-verify-fig-", rows=True, anon=False)
        matrix(diss, "gen-verify-fig-", "lyNative", "lyDeclared", "Report Lab", w=1.2)
