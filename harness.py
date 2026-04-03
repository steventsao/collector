#!/usr/bin/env python3
"""
Eval harness for collector agent.
Runs the agent, then grades output against evals.json assertions automatically.

Usage:
  python harness.py                     # run eval 1 (default)
  python harness.py --eval-id 1         # specific eval
  python harness.py --grade-only /path  # grade existing output without re-running
  python harness.py --all               # run all evals
"""
import json, os, sys, subprocess, time, re, glob
from pathlib import Path
from datetime import date

EVALS_PATH = Path(__file__).parent / "evals" / "evals.json"
COLLECT_SCRIPT = Path(__file__).parent / "collect.mjs"


def load_evals():
    return json.loads(EVALS_PATH.read_text())


def run_agent(prompt: str, name: str, output_dir: str) -> tuple[bool, float]:
    """Run collect.mjs, return (success, duration_seconds)."""
    cmd = ["node", str(COLLECT_SCRIPT), prompt, "--name", name, "--output", output_dir]
    print(f"\n{'='*60}")
    print(f"Running: {' '.join(cmd[:6])}...")
    print(f"{'='*60}\n")
    start = time.time()
    result = subprocess.run(cmd, capture_output=False, text=True, timeout=600)
    elapsed = time.time() - start
    return result.returncode == 0, elapsed


# ── Assertion checkers ─────────────────────────────────────────
# Each returns (passed: bool, evidence: str)

def check_pdfs_downloaded(task_dir: str) -> tuple[bool, str]:
    raw = Path(task_dir) / "raw"
    pdfs = list(raw.glob("*.pdf"))
    sizes = [(p.name, p.stat().st_size) for p in pdfs if p.stat().st_size > 0]
    if len(sizes) >= 1:
        desc = ", ".join(f"{n} ({s//1024}KB)" for n, s in sizes)
        return True, f"{len(sizes)} PDFs: {desc}"
    return False, f"Found {len(pdfs)} PDFs, {len(sizes)} with content"


def check_docling_extracted(task_dir: str) -> tuple[bool, str]:
    ext = Path(task_dir) / "extracted"
    mds = list(ext.glob("*.md"))
    if mds:
        lines = {m.name: sum(1 for _ in open(m)) for m in mds}
        desc = ", ".join(f"{n} ({l} lines)" for n, l in lines.items())
        return True, desc
    return False, "No .md files in extracted/"


def check_vault_structure(task_dir: str) -> tuple[bool, str]:
    vault = Path(task_dir) / "vault"
    required = [
        vault / ".obsidian" / "app.json",
        vault / "Index.md",
        vault / "documents",
        vault / "wiki",
    ]
    missing = [str(r.relative_to(vault)) for r in required if not r.exists()]
    if not missing:
        extras = []
        if (vault / "pages").exists():
            extras.append("pages/")
        if (vault / "canvas").exists():
            extras.append("canvas/")
        return True, f"All required dirs present" + (f", plus {', '.join(extras)}" if extras else "")
    return False, f"Missing: {', '.join(missing)}"


def check_documents_have_frontmatter(task_dir: str) -> tuple[bool, str]:
    docs = list((Path(task_dir) / "vault" / "documents").glob("*.md"))
    results = []
    for d in docs:
        text = d.read_text()
        has_fm = text.startswith("---") and "---" in text[3:100]
        has_title = "title:" in text[:500]
        has_source = "source:" in text[:500]
        results.append((d.name, has_fm and has_title and has_source))
    passed = all(r[1] for r in results)
    evidence = "; ".join(f"{n}: {'OK' if ok else 'MISSING'}" for n, ok in results)
    return passed, evidence


def check_documents_preserve_content(task_dir: str) -> tuple[bool, str]:
    ext_dir = Path(task_dir) / "extracted"
    doc_dir = Path(task_dir) / "vault" / "documents"
    if not ext_dir.exists() or not doc_dir.exists():
        return False, "Missing extracted/ or vault/documents/"

    ext_lines = sum(sum(1 for _ in open(f)) for f in ext_dir.glob("*.md"))
    doc_lines = sum(sum(1 for _ in open(f)) for f in doc_dir.glob("*.md"))

    if ext_lines == 0:
        return False, "No extracted content"

    ratio = doc_lines / ext_lines
    passed = ratio >= 0.8  # allow 20% for frontmatter overhead vs minor trimming
    return passed, f"extracted={ext_lines} lines, vault={doc_lines} lines, ratio={ratio:.2f}"


def check_wiki_articles_exist(task_dir: str) -> tuple[bool, str]:
    wiki = Path(task_dir) / "vault" / "wiki"
    articles = list(wiki.glob("*.md")) if wiki.exists() else []
    passed = len(articles) >= 3
    names = [a.stem for a in articles]
    return passed, f"{len(articles)} articles: {', '.join(names)}"


def check_wiki_grounded_citations(task_dir: str) -> tuple[bool, str]:
    wiki = Path(task_dir) / "vault" / "wiki"
    if not wiki.exists():
        return False, "No wiki/ directory"
    total = 0
    per_file = {}
    for f in wiki.glob("*.md"):
        count = len(re.findall(r'\[\[documents/', f.read_text()))
        per_file[f.stem] = count
        total += count
    passed = total >= 5 and all(c >= 1 for c in per_file.values())
    evidence = ", ".join(f"{n}: {c}" for n, c in per_file.items())
    return passed, f"{total} total citations ({evidence})"


def check_wiki_no_hallucination(task_dir: str) -> tuple[bool, str]:
    # Structural proxy: every wiki article must have at least 1 citation.
    # True hallucination detection requires LLM-as-judge (manual).
    wiki = Path(task_dir) / "vault" / "wiki"
    if not wiki.exists():
        return False, "No wiki/"
    for f in wiki.glob("*.md"):
        text = f.read_text()
        if "[[documents/" not in text:
            return False, f"{f.stem} has zero document citations — likely hallucinated"
    return True, "All articles cite documents (structural check only — manual review recommended)"


def check_page_images_extracted(task_dir: str) -> tuple[bool, str]:
    pages = Path(task_dir) / "vault" / "pages"
    if not pages.exists():
        return False, "No pages/ directory"
    imgs = list(pages.glob("*.png")) + list(pages.glob("*.jpg"))
    return len(imgs) >= 1, f"{len(imgs)} images in vault/pages/"


def check_index_links_all(task_dir: str) -> tuple[bool, str]:
    index = Path(task_dir) / "vault" / "Index.md"
    if not index.exists():
        return False, "No Index.md"
    text = index.read_text()
    doc_links = re.findall(r'\[\[documents/[^\]]+\]\]', text)
    wiki_links = re.findall(r'\[\[wiki/[^\]]+\]\]', text)

    docs = list((Path(task_dir) / "vault" / "documents").glob("*.md"))
    wikis = list((Path(task_dir) / "vault" / "wiki").glob("*.md"))

    passed = len(doc_links) >= len(docs) and len(wiki_links) >= len(wikis)
    return passed, f"{len(doc_links)} doc links (need {len(docs)}), {len(wiki_links)} wiki links (need {len(wikis)})"


def check_canvas_exists(task_dir: str) -> tuple[bool, str]:
    canvases = list((Path(task_dir) / "vault" / "canvas").glob("*.canvas")) if (Path(task_dir) / "vault" / "canvas").exists() else []
    if not canvases:
        return False, "No .canvas files"
    try:
        data = json.loads(canvases[0].read_text())
        has_nodes = "nodes" in data and len(data["nodes"]) > 0
        has_edges = "edges" in data and len(data["edges"]) > 0
        return has_nodes and has_edges, f"{len(data.get('nodes',[]))} nodes, {len(data.get('edges',[]))} edges"
    except json.JSONDecodeError as e:
        return False, f"Invalid JSON: {e}"


def check_canvas_references_files(task_dir: str) -> tuple[bool, str]:
    canvases = list((Path(task_dir) / "vault" / "canvas").glob("*.canvas")) if (Path(task_dir) / "vault" / "canvas").exists() else []
    if not canvases:
        return False, "No canvas"
    data = json.loads(canvases[0].read_text())
    file_nodes = [n for n in data.get("nodes", []) if n.get("type") == "file"]
    vault = Path(task_dir) / "vault"
    valid = [n for n in file_nodes if (vault / n["file"]).exists()]
    passed = len(valid) >= 2
    return passed, f"{len(valid)}/{len(file_nodes)} file nodes reference existing vault files"


CHECKERS = {
    "pdfs-downloaded": check_pdfs_downloaded,
    "docling-extracted": check_docling_extracted,
    "vault-structure": check_vault_structure,
    "documents-have-frontmatter": check_documents_have_frontmatter,
    "documents-preserve-content": check_documents_preserve_content,
    "wiki-articles-exist": check_wiki_articles_exist,
    "wiki-grounded-citations": check_wiki_grounded_citations,
    "wiki-no-hallucination": check_wiki_no_hallucination,
    "page-images-extracted": check_page_images_extracted,
    "index-links-all": check_index_links_all,
    "canvas-exists": check_canvas_exists,
    "canvas-references-files": check_canvas_references_files,
}


def grade(task_dir: str, assertions: list) -> dict:
    """Grade a task output against assertions. Returns grading.json structure."""
    expectations = []
    for a in assertions:
        checker = CHECKERS.get(a["id"])
        if checker:
            passed, evidence = checker(task_dir)
        else:
            passed, evidence = False, f"No automated checker for '{a['id']}'"
        expectations.append({
            "id": a["id"],
            "text": a["text"],
            "passed": passed,
            "evidence": evidence,
        })
    p = sum(1 for e in expectations if e["passed"])
    t = len(expectations)
    return {
        "expectations": expectations,
        "summary": {"passed": p, "failed": t - p, "total": t, "pass_rate": round(p / t, 3) if t else 0},
    }


def main():
    import argparse
    parser = argparse.ArgumentParser(description="Collector eval harness")
    parser.add_argument("--eval-id", type=int, default=1)
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--grade-only", type=str, help="Grade existing output dir")
    parser.add_argument("--output", type=str, default="/tmp/collector-evals")
    args = parser.parse_args()

    evals_data = load_evals()
    eval_ids = [e["id"] for e in evals_data["evals"]] if args.all else [args.eval_id]

    for eid in eval_ids:
        ev = next((e for e in evals_data["evals"] if e["id"] == eid), None)
        if not ev:
            print(f"Eval {eid} not found"); continue

        task_dir = args.grade_only or os.path.join(args.output, f"eval-{eid}")

        if not args.grade_only:
            success, duration = run_agent(ev["prompt"], f"eval-{eid}", args.output)
            if not success:
                print(f"\n❌ Agent failed for eval {eid}")
                continue
        else:
            duration = 0

        # Grade
        result = grade(task_dir, ev["assertions"])
        result["run_id"] = f"eval-{eid}"
        result["date"] = str(date.today())
        result["model"] = os.environ.get("COLLECTOR_MODEL", "claude-opus-4-6")
        result["duration_seconds"] = round(duration, 1)
        result["prompt"] = ev["prompt"]

        # Print report
        s = result["summary"]
        print(f"\n{'='*60}")
        print(f"EVAL {eid} — {s['passed']}/{s['total']} passed ({s['pass_rate']*100:.0f}%)")
        print(f"{'='*60}")
        for e in result["expectations"]:
            icon = "✅" if e["passed"] else "❌"
            print(f"  {icon} {e['id']}: {e['evidence']}")

        # Save
        out_path = Path(task_dir) / "grading.json"
        out_path.write_text(json.dumps(result, indent=2))
        print(f"\n  Saved: {out_path}")


if __name__ == "__main__":
    main()
