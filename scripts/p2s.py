#!/usr/bin/env python3
"""Paper-to-slides pipeline: deterministic stages for an academic deck.

Subcommands
  extract  PDF  -> work/pages.json (per-page text)
  plan     text -> work/plan.json  (draft storyline + evidence candidates)
  build    plan -> output/*.pptx   (editable deck, notes, evidence sidecar)
  verify   deck -> work/verify.json (structure, numbers, overflow, render)
  result   case -> output/result.json (honest, contract-shaped summary)
  all      extract + plan + build + verify in one process

The agent owns judgement (which claim leads which page). These stages only make
the mechanical parts reproducible and checkable. Nothing here invents content:
every slide must carry evidence anchors pointing back at the source text.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import OrderedDict
from pathlib import Path

# --------------------------------------------------------------------------- #
# small utilities
# --------------------------------------------------------------------------- #

EMU_PER_INCH = 914400
DECK_W_IN = 13.333
DECK_H_IN = 7.5


def log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def read_json(path: Path):
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


def die(message: str, code: int = 2) -> "NoReturn":
    print(f"error: {message}", file=sys.stderr)
    raise SystemExit(code)


# --------------------------------------------------------------------------- #
# stage: extract
# --------------------------------------------------------------------------- #

def _extract_with_pdftotext(pdf: Path) -> tuple[list[str], dict]:
    exe = shutil.which("pdftotext")
    if not exe:
        raise FileNotFoundError("pdftotext not found")
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "out.txt"
        proc = subprocess.run(
            [exe, "-layout", "-enc", "UTF-8", str(pdf), str(out)],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"pdftotext failed: {proc.stderr.strip()[:200]}")
        text = out.read_text(encoding="utf-8", errors="replace")
    return _split_pages(text), {}


def _extract_with_pypdf(pdf: Path) -> tuple[list[str], dict]:
    try:
        from pypdf import PdfReader  # type: ignore
    except Exception as exc:  # pragma: no cover - depends on environment
        raise FileNotFoundError(f"pypdf unavailable: {exc}") from exc
    reader = PdfReader(str(pdf))
    pages = []
    for page in reader.pages:
        try:
            pages.append(page.extract_text() or "")
        except Exception:
            pages.append("")
    if not any(p.strip() for p in pages):
        raise RuntimeError("pypdf extracted no text (scanned PDF? needs OCR)")
    meta = {}
    try:
        raw = reader.metadata or {}
        title = raw.get("/Title") or raw.get("title")
        if isinstance(title, str):
            meta["title"] = title.strip()
    except Exception:
        pass
    return pages, meta


def _split_pages(text: str) -> list[str]:
    # pdftotext separates pages with form feed.
    parts = text.split("\f")
    if parts and not parts[-1].strip():
        parts.pop()
    return parts


def stage_extract(args: argparse.Namespace) -> int:
    source = Path(args.pdf).expanduser()
    if not source.exists():
        die(f"input not found: {source}")
    work = Path(args.work)
    work.mkdir(parents=True, exist_ok=True)

    # A plain-text dump (for example from a platform pdf-text tool) is accepted
    # directly when no PDF backend exists in the environment.
    if source.suffix.lower() in (".txt", ".md"):
        raw = source.read_text(encoding="utf-8", errors="replace")
        parts = [p for p in re.split(r"\f|=====\s*PAGE\s+\d+\s*=====", raw)]
        pages = [p.strip("\n") for p in parts if p.strip()]
        meta: dict = {}
        used = "text"
        payload = OrderedDict(
            source_pdf=str(source),
            backend=used,
            page_count=len(pages),
            metadata_title=meta.get("title") or None,
            pages=[OrderedDict(page=i + 1, text=t) for i, t in enumerate(pages)],
        )
        write_json(work / "pages.json", payload)
        (work / "text.txt").write_text(raw, encoding="utf-8")
        log(f"extract: {len(pages)} text chunks -> {work / 'pages.json'}")
        return 0

    pages: list[str] | None = None
    meta: dict = {}
    used = None
    errors = []
    for name, fn in (("pdftotext", _extract_with_pdftotext), ("pypdf", _extract_with_pypdf)):
        try:
            pages, meta = fn(source)
            used = name
            break
        except Exception as exc:
            errors.append(f"{name}: {exc}")

    if pages is None:
        die("no PDF text backend worked; " + " | ".join(errors))

    payload = OrderedDict(
        source_pdf=str(source),
        backend=used,
        page_count=len(pages),
        metadata_title=meta.get("title") or None,
        pages=[OrderedDict(page=i + 1, text=t) for i, t in enumerate(pages)],
    )
    write_json(work / "pages.json", payload)
    (work / "text.txt").write_text(
        "\n\n".join(f"===== PAGE {i + 1} =====\n{t}" for i, t in enumerate(pages)),
        encoding="utf-8",
    )
    log(f"extract: {len(pages)} pages via {used} -> {work / 'pages.json'}")
    return 0


# --------------------------------------------------------------------------- #
# stage: plan
# --------------------------------------------------------------------------- #

SECTION_ALIASES = {
    "abstract": "abstract",
    "introduction": "introduction",
    "related work": "related",
    "background": "background",
    "method": "method",
    "methods": "method",
    "methodology": "method",
    "approach": "method",
    "experiments": "experiments",
    "experiment": "experiments",
    "results": "results",
    "result": "results",
    "discussion": "discussion",
    "conclusion": "conclusion",
    "conclusions": "conclusion",
    "limitations": "limitations",
    "references": "references",
}

HEADING_RE = re.compile(
    r"^\s*(?P<num>\d{1,2}\.?)?\s*(?P<title>"
    + "|".join(re.escape(k) for k in sorted(SECTION_ALIASES, key=len, reverse=True))
    + r")\s*$",
    re.IGNORECASE,
)

# "3 Model Architecture", "5.1 Training Data" — numbered headings that carry a role.
NUMBERED_HEADING_RE = re.compile(r"^\s*(?P<num>\d{1,2}(?:\.\d{1,2})*)\s+(?P<title>[A-Z][^\n]{2,60})$")

# Boilerplate that must never be mistaken for a title or a heading.
BOILERPLATE_RE = re.compile(
    r"(attribution|permission|copyright|©|arxiv|doi\.org|https?://|licen[cs]e|preprint|"
    r"all rights reserved|provided proper|journalistic|reproduce the tables)",
    re.IGNORECASE,
)

ROLE_KEYWORDS = (
    ("method", ("model architecture", "model", "method", "approach", "framework", "architecture", "algorithm")),
    ("experiments", ("training", "experiment", "setup", "implementation", "dataset", "evaluation setup")),
    ("results", ("result", "evaluation", "ablation", "analysis", "performance")),
    ("limitations", ("limitation", "threat to validity")),
    ("discussion", ("discussion",)),
    ("conclusion", ("conclusion", "future work", "summary")),
    ("related", ("related work", "prior work")),
    ("background", ("background", "preliminar")),
)


def classify_heading(text: str) -> str:
    low = text.lower()
    for role, words in ROLE_KEYWORDS:
        if any(word in low for word in words):
            return role
    return "section"

CAPTION_RE = re.compile(
    r"(?m)^[ \t]*(?P<kind>Figure|Fig\.|Table)[ \t]*(?P<num>\d{1,2})[ \t]*[.:]?[ \t]*"
    r"(?P<caption>[^\n]{0,300})",
    re.IGNORECASE,
)

UNIT_RE = (
    r"%|percent|K|°C|eV|keV|MeV|GeV|nm|µm|μm|um|mm|cm|km|m|ms|µs|μs|us|ns|ps|s|"
    r"Hz|kHz|MHz|GHz|THz|T|mT|A|mA|V|mV|kV|W|mW|kW|J|kJ|MPa|GPa|Pa|kg|g|mg|µg|μg|ug|"
    r"mol|mmol|µM|μM|uM|mM|M|dB|GB|MB|KB|TB|tokens?|parameters?|layers?|epochs?"
)
NUMERIC_RE = re.compile(
    rf"(?P<num>\d+(?:\.\d+)?)\s*(?P<unit>{UNIT_RE})\b",
    re.IGNORECASE,
)


def flatten_lines(pages: list[str]) -> list[dict]:
    out: list[dict] = []
    for page_no, text in enumerate(pages, start=1):
        for raw in text.splitlines():
            line = raw.strip()
            if line:
                out.append(OrderedDict(page=page_no, text=line))
    return out


def _is_noise_line(line: str) -> bool:
    """Table rows, figure stamps, references — never prose for a slide."""
    if CAPTION_RE.match(line):
        return True
    if BOILERPLATE_RE.search(line) and len(line) < 160:
        return True
    if re.match(r"^\[\d+\]", line):
        return True
    if re.match(r"^\(?\d{4}\)?\s", line):
        return True
    digits = sum(c.isdigit() for c in line)
    if len(line) < 60 and digits >= 4:
        return True
    if len(line) < 25 and not re.search(r"[.!?。]$", line):
        return True
    return False


def normalize_space(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def split_sentences(text: str) -> list[str]:
    text = normalize_space(text)
    if not text:
        return []
    parts = re.split(r"(?<=[.!?。！？])\s+(?=[A-Z0-9\u4e00-\u9fff(])", text)
    return [p.strip() for p in parts if len(p.strip()) > 2]


def detect_sections(pages: list[str]) -> list[dict]:
    """Headings located in the flattened line stream, each with a [start, end) span."""
    lines = flatten_lines(pages)
    sections: list[dict] = []
    for index, item in enumerate(lines):
        line = item["text"]
        if len(line) > 70 or BOILERPLATE_RE.search(line):
            continue
        key = None
        match = HEADING_RE.match(line)
        if match:
            key = SECTION_ALIASES[match.group("title").lower().strip(" .:")]
        else:
            numbered = NUMBERED_HEADING_RE.match(line)
            if numbered:
                key = classify_heading(numbered.group("title"))
        if key:
            sections.append(
                OrderedDict(key=key, page=item["page"], heading=line.strip(" ."), start=index)
            )
    for i, section in enumerate(sections):
        section["end"] = sections[i + 1]["start"] if i + 1 < len(sections) else len(lines)
    return sections


def section_for_page(sections: list[dict], page: int) -> str:
    current = "unknown"
    for item in sections:
        if item["page"] <= page:
            current = item["key"]
        else:
            break
    return current


def find_reference_sentence(pages: list[str], figure: dict) -> dict | None:
    """The body sentence that cites this figure/table — the reason it is on a slide."""
    number = figure["number"]
    keyword = "Table" if figure.get("kind") == "table" else r"Figure|Fig\."
    pattern = re.compile(rf"\b(?:{keyword})\s*{number}\b", re.IGNORECASE)
    for page_no, text in enumerate(pages, start=1):
        for sentence in split_sentences(text):
            cleaned = sentence.strip()
            if not (30 <= len(cleaned) <= 240):
                continue
            if HEADING_RE.match(cleaned) or CAPTION_RE.match(cleaned):
                continue
            if re.match(r"^(figure|table|fig\.)\s*\d+", cleaned, re.I):
                continue
            if pattern.search(cleaned):
                return OrderedDict(page=page_no, text=cleaned)
    return None


def collect_figures(pages: list[str], sections: list[dict]) -> list[dict]:
    found: "OrderedDict[str, dict]" = OrderedDict()
    for page_no, text in enumerate(pages, start=1):
        for match in CAPTION_RE.finditer(text):
            kind = "table" if match.group("kind").lower().startswith("table") else "figure"
            label = f"{'Table' if kind == 'table' else 'Figure'} {match.group('num')}"
            # Captions wrap and are followed by headings or body: cut at either.
            tail = normalize_space(text[match.start() : match.start() + 700])
            tail = re.sub(r"^(?:Figure|Fig\.|Table)\s*\d+\s*[.:]?\s*", "", tail, flags=re.I)
            tail = re.split(r"\s\d{1,2}(?:\.\d{1,2})?\s+[A-Z][a-z]", " " + tail)[0].strip()
            sentence_end = re.search(r"\.\s+(?=[A-Z(])", tail)
            caption = tail[: sentence_end.start() + 1] if sentence_end else tail
            caption = caption[:320].strip(" ,;:")
            if len(caption) < 8:
                continue
            key = f"{kind}:{match.group('num')}"
            if key in found and len(found[key]["caption"]) >= len(caption):
                continue
            found[key] = OrderedDict(
                label=label,
                kind=kind,
                number=match.group("num"),
                caption=caption,
                page=page_no,
                section=section_for_page(sections, page_no),
            )
    return list(found.values())


def collect_numbers(pages: list[str]) -> list[dict]:
    claims = []
    for page_no, text in enumerate(pages, start=1):
        for sentence in split_sentences(text):
            if len(sentence) > 320:
                continue
            if NUMERIC_RE.search(sentence):
                claims.append(OrderedDict(page=page_no, text=sentence))
    return claims


def _clean_title_candidate(line: str) -> str:
    return normalize_space(line).strip(" .-—|")


def _title_score(line: str, position: int) -> int:
    """Higher is better. Rejects boilerplate, dates, author lines, affiliations."""
    text = _clean_title_candidate(line)
    if not (10 <= len(text) <= 180):
        return -10
    if BOILERPLATE_RE.search(text):
        return -10
    if re.match(r"^(keywords?|cite as|submitted|accepted|published|edited by)\b", text, re.I):
        return -10
    if re.search(r"@|\b(university|institute|department|laborator|inc\.|ltd)\b", text, re.I):
        return -8
    if re.fullmatch(r"[\d\s.,/–-]+", text):
        return -10
    words = text.split()
    score = 0
    if 3 <= len(words) <= 18:
        score += 4
    if text[:1].isupper():
        score += 1
    if position <= 6:
        score += 3
    if text.endswith("."):
        score -= 1
    if sum(c.isdigit() for c in text) > 6:
        score -= 2
    return score


def pick_title_block(pages: list[str], meta_title: str | None = None) -> dict:
    first = pages[0] if pages else ""
    lines = [normalize_space(l) for l in first.splitlines() if l.strip()]

    title = ""
    if meta_title:
        candidate = _clean_title_candidate(meta_title)
        # Reject tool-generated metadata such as "Microsoft Word - draft.docx".
        if 10 <= len(candidate) <= 200 and not re.match(
            r"^(microsoft word|untitled|document\d*)\b", candidate, re.I
        ):
            title = candidate

    if not title:
        scored = []
        for position, line in enumerate(lines[:16]):
            score = _title_score(line, position)
            if score > 0:
                scored.append((score, -position, _clean_title_candidate(line)))
        if scored:
            scored.sort(reverse=True)
            title = scored[0][2]

    authors = ""
    if title:
        for i, line in enumerate(lines[:16]):
            if _clean_title_candidate(line) == title and i + 1 < len(lines):
                authors = lines[i + 1][:200]
                break

    abstract = ""
    joined = "\n".join(pages[:2])
    match = re.search(
        r"abstract[\s:.\-]*\n?(.{80,2500}?)(?:\n\s*(?:1\s+)?introduction)", joined, re.I | re.S
    )
    if match:
        abstract = normalize_space(match.group(1))[:1600]
    return OrderedDict(title=title or "Untitled", authors=authors, abstract=abstract)


def best_section(
    sections: list[dict],
    lines: list[dict],
    keys: tuple[str, ...],
    limit: int = 1600,
    prefer: str = "first",
    min_body: int = 200,
) -> tuple[dict | None, str]:
    """Pick a section body among `keys`.

    prefer="first" returns the first candidate with a substantial body, which
    matches reading order ("3 Model" beats a later "Model Variations" ablation).
    prefer="longest" is the fallback for papers whose headings are unreliable.
    """
    candidates: list[tuple[dict, str]] = []
    for section in sections:
        if section["key"] not in keys:
            continue
        body: list[str] = []
        size = 0
        for item in lines[section["start"] + 1 : section["end"]]:
            text = item["text"]
            if _is_noise_line(text):
                continue
            body.append(text)
            size += len(text)
            if size > limit * 2:
                break
        candidates.append((section, normalize_space(" ".join(body))))

    if not candidates:
        return None, ""
    if prefer == "first":
        for section, text in candidates:
            if len(text) >= min_body:
                return section, text[:limit]
    section, text = max(candidates, key=lambda pair: len(pair[1]))
    return section, text[:limit]


def trim_text(text: str, limit: int) -> str:
    """Cut on a word boundary; ellipsis only when something was dropped."""
    text = text.strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    space = cut.rfind(" ")
    if space > limit * 0.6:
        cut = cut[:space]
    return cut.rstrip(" ,;:.-") + "…"


def pick_claim_and_bullets(
    text: str, max_bullets: int = 2, claim_max: int = 170, bullet_max: int = 100
) -> tuple[str, list[str]]:
    """A whole sentence as the claim when one fits; short paraphrases never."""
    sentences = [s.strip() for s in split_sentences(text) if len(s.strip()) >= 25]
    if not sentences:
        return "", []
    claim = next((s for s in sentences if len(s) <= claim_max), sentences[0])
    rest = [s for s in sentences if s != claim][:max_bullets]
    return trim_text(claim, claim_max), [trim_text(s, bullet_max) for s in rest]


def draft_plan(work: Path, args: argparse.Namespace) -> dict:
    data = read_json(work / "pages.json")
    pages = [p["text"] for p in data["pages"]]
    lines = flatten_lines(pages)
    sections = detect_sections(pages)
    figures = collect_figures(pages, sections)
    numbers = collect_numbers(pages)
    head = pick_title_block(pages, data.get("metadata_title"))

    lang = args.lang or "zh"
    max_slides = max(6, args.max_slides)
    labels = (
        {
            "question": "研究问题",
            "method": "方法路线",
            "result": "关键结果",
            "limit": "局限与讨论",
            "conclusion": "结论",
            "outline": "汇报主线",
        }
        if lang == "zh"
        else {
            "question": "Research question",
            "method": "Approach",
            "result": "Key result",
            "limit": "Limitations",
            "conclusion": "Conclusion",
            "outline": "Storyline",
        }
    )

    slides: list[dict] = []

    def add(kind: str, title: str, claim: str, bullets: list[str], evidence: list[dict], notes: str):
        slides.append(
            OrderedDict(
                index=len(slides) + 1,
                kind=kind,
                title=title,
                claim=claim,
                bullets=bullets,
                evidence=evidence,
                notes=notes,
            )
        )

    add(
        "title",
        head["title"],
        (head["authors"] or "")[:120],
        [],
        [OrderedDict(page=1, section="title", quote=head["title"])],
        "开场：说明这是对原文的转述式汇报，所有数据来自原文，页脚标注出处。",
    )

    abstract = head["abstract"]
    if not abstract:
        _, abstract = best_section(sections, lines, ("abstract", "introduction"), 1400)
    question_claim, question_bullets = pick_claim_and_bullets(abstract, 2)
    add(
        "content",
        labels["question"],
        question_claim,
        question_bullets,
        [OrderedDict(page=1, section="abstract", quote=(abstract or "")[:220])],
        "先交代问题与动机，再说明本报告只重排原文主线，不新增结论。",
    )

    method_section, method_text = best_section(sections, lines, ("method", "approach"), 1800)
    method_claim, method_bullets = pick_claim_and_bullets(method_text, 2)
    if method_claim:
        add(
            "content",
            labels["method"],
            method_claim,
            method_bullets,
            [
                OrderedDict(
                    page=method_section["page"] if method_section else 1,
                    section="method",
                    quote=method_text[:220],
                )
            ],
            "按原文顺序讲清输入、关键步骤与判据；不确定的细节明确说“原文未给”。",
        )

    results_budget = max(1, min(3, max_slides - len(slides) - 2))
    chosen = figures[:results_budget]
    if chosen:
        for fig in chosen:
            ref = find_reference_sentence(pages, fig)
            evidence = [
                OrderedDict(
                    page=fig["page"],
                    section=fig["section"],
                    quote=fig["caption"][:240],
                    figure=fig["label"],
                )
            ]
            if ref:
                evidence.append(
                    OrderedDict(page=ref["page"], section=section_for_page(sections, ref["page"]), quote=ref["text"][:240])
                )
            add(
                "figure" if fig["kind"] == "figure" else "table",
                f"{fig['label']} · {trim_text(fig['caption'], 52)}",
                trim_text(ref["text"], 170) if ref else "",
                [],
                evidence,
                f"先读图注（{fig['label']}，原文第 {fig['page']} 页），再说明它支撑哪一句正文主张"
                + (f"（第 {ref['page']} 页）。" if ref else "。"),
            )
    else:
        for claim in numbers[:results_budget]:
            add(
                "content",
                labels["result"],
                claim["text"][:140],
                [],
                [OrderedDict(page=claim["page"], section=section_for_page(sections, claim["page"]), quote=claim["text"][:220])],
                "把这句话对应的图或表指出来；数字与单位按原文念。",
            )

    limit_section, limit_text = best_section(sections, lines, ("limitations", "discussion"), 900)
    limit_claim, limit_bullets = pick_claim_and_bullets(limit_text, 2)
    if limit_claim:
        add(
            "content",
            labels["limit"],
            limit_claim,
            limit_bullets,
            [
                OrderedDict(
                    page=limit_section["page"] if limit_section else len(pages),
                    section="limitations",
                    quote=limit_text[:220],
                )
            ],
            "主动交代边界，避免把作者已声明的限制说成普适结论。",
        )

    conclusion_section, conclusion_text = best_section(sections, lines, ("conclusion", "summary"), 1000)
    conclusion_claim, conclusion_bullets = pick_claim_and_bullets(conclusion_text, 2)
    if not conclusion_claim:
        conclusion_claim, conclusion_bullets = pick_claim_and_bullets(abstract, 2)
    add(
        "content",
        labels["conclusion"],
        conclusion_claim,
        conclusion_bullets,
        [
            OrderedDict(
                page=conclusion_section["page"] if conclusion_section else len(pages),
                section="conclusion",
                quote=conclusion_text[:220],
            )
        ],
        "收束主线：问题—做法—证据—边界，一句话讲完，不引入新结论。",
    )

    return OrderedDict(
        schema="paper2slides/plan/v1",
        language=lang,
        source=OrderedDict(
            pdf=data.get("source_pdf"),
            pages=data.get("page_count"),
            backend=data.get("backend"),
        ),
        sections=sections,
        figures=figures,
        number_claims=numbers[:40],
        slides=slides,
        hints=OrderedDict(
            max_slides=max_slides,
            draft=True,
            note="Draft generated mechanically. The agent should rewrite titles/claims/bullets for storyline quality, keep evidence anchors truthful.",
        ),
    )


def stage_plan(args: argparse.Namespace) -> int:
    work = Path(args.work)
    if not (work / "pages.json").exists():
        die(f"missing {work / 'pages.json'}; run extract first")
    plan = draft_plan(work, args)
    if args.template:
        plan["template"] = str(Path(args.template).expanduser())
    out = Path(args.out) if args.out else work / "plan.json"
    write_json(out, plan)
    log(f"plan: {len(plan['slides'])} slides -> {out}")
    return 0


# --------------------------------------------------------------------------- #
# stage: build
# --------------------------------------------------------------------------- #

def _set_run_font(run, size_pt: float, bold: bool = False, color=None, ea: str = "Microsoft YaHei"):
    from pptx.util import Pt
    from pptx.dml.color import RGBColor
    from pptx.oxml.ns import qn

    run.font.size = Pt(size_pt)
    run.font.bold = bold
    run.font.name = "Arial"
    if color is not None:
        run.font.color.rgb = RGBColor(*color)
    rpr = run._r.get_or_add_rPr()
    for tag in ("a:ea", "a:cs"):
        element = rpr.find(qn(tag))
        if element is None:
            element = rpr.makeelement(qn(tag), {})
            rpr.append(element)
        element.set("typeface", ea)


def _textbox(slide, left_in: float, top_in: float, width_in: float, height_in: float):
    from pptx.util import Inches

    box = slide.shapes.add_textbox(
        Inches(left_in), Inches(top_in), Inches(width_in), Inches(height_in)
    )
    frame = box.text_frame
    frame.word_wrap = True
    return box, frame


def _estimate_lines(text: str, width_in: float, size_pt: float) -> int:
    """Rough but conservative line count: CJK ~1 em, Latin ~0.52 em."""
    cjk = len(re.findall(r"[\u4e00-\u9fff]", text))
    latin = max(0, len(text) - cjk)
    units = cjk * 1.0 + latin * 0.52
    per_line = max(1.0, (width_in * 72.0) / max(size_pt, 8) )

    return max(1, int(units / per_line) + 1)


def _fit_size(texts: list[str], width_in: float, height_in: float, sizes: list[float]) -> float:
    for size in sizes:
        lines = sum(_estimate_lines(t, width_in, size) for t in texts)
        needed_in = (lines * size * 1.22) / 72.0
        if needed_in <= height_in:
            return size
    return sizes[-1]


ACCENT = (0x1F, 0x3A, 0x5F)
ACCENT_2 = (0xC0, 0x39, 0x2B)
INK = (0x22, 0x22, 0x22)
MUTED = (0x6B, 0x72, 0x80)


def _blank_template(prs):
    from pptx.util import Inches

    prs.slide_width = Inches(DECK_W_IN)
    prs.slide_height = Inches(DECK_H_IN)
    return prs.slide_layouts[6]


def _template_layouts(prs):
    """Map template placeholders to roles without assuming layout names."""
    mapping = {}
    for index, layout in enumerate(prs.slide_layouts):
        names = []
        for shape in layout.shapes:
            if not shape.is_placeholder:
                continue
            try:
                names.append(shape.placeholder_format.type)
            except Exception:
                continue
        has_title = any("TITLE" in str(n) for n in names)
        has_body = any(("BODY" in str(n)) or ("OBJECT" in str(n)) for n in names)
        if has_title and not has_body and "title" not in mapping:
            mapping["title"] = index
        if has_title and has_body and "content" not in mapping:
            mapping["content"] = index
    mapping.setdefault("title", 0)
    mapping.setdefault("content", len(prs.slide_layouts) - 1)
    return mapping


LAYOUT = OrderedDict(
    title_top=0.55,
    title_h=0.95,
    rule_y=1.58,
    claim_y=1.80,
    claim_h=0.80,
    body_y=2.62,
    body_h=3.55,
    fig_y=4.48,
    fig_h=1.65,
    footer_y=6.88,
)


def build_title_slide(slide, plan_slide: dict, template_mode: bool, total: int):
    from pptx.util import Inches
    from pptx.dml.color import RGBColor

    if template_mode:
        if slide.shapes.title is not None:
            slide.shapes.title.text = plan_slide["title"]
            for paragraph in slide.shapes.title.text_frame.paragraphs:
                for run in paragraph.runs:
                    _set_run_font(run, 34, bold=True, color=ACCENT)
        subtitle = plan_slide.get("claim") or ""
        for shape in slide.placeholders:
            if shape.placeholder_format.idx != 0 and subtitle:
                shape.text = subtitle
                for paragraph in shape.text_frame.paragraphs:
                    for run in paragraph.runs:
                        _set_run_font(run, 18, color=MUTED)
                break
        return

    box, frame = _textbox(slide, 0.85, 1.95, DECK_W_IN - 1.7, 1.6)
    run = frame.paragraphs[0].add_run()
    run.text = plan_slide["title"]
    _set_run_font(run, 40, bold=True, color=ACCENT)

    rule, _ = _textbox(slide, 0.85, 3.62, 2.6, 0.07)
    rule.fill.solid()
    rule.fill.fore_color.rgb = RGBColor(*ACCENT_2)

    subtitle = plan_slide.get("claim") or ""
    if subtitle:
        sub_box, sub_frame = _textbox(slide, 0.85, 3.86, DECK_W_IN - 1.7, 0.9)
        sub_run = sub_frame.paragraphs[0].add_run()
        sub_run.text = subtitle
        _set_run_font(sub_run, 16, color=MUTED)

    footnote = plan_slide.get("notes") or ""
    if footnote:
        foot_box, foot_frame = _textbox(slide, 0.85, DECK_H_IN - 1.05, DECK_W_IN - 1.7, 0.5)
        foot_run = foot_frame.paragraphs[0].add_run()
        foot_run.text = "转述式汇报 · 全部数据与图注来自原文，页脚标注出处"
        _set_run_font(foot_run, 11, color=RGBColor(0x8A, 0x92, 0xA0))


def build_slide_title(slide, plan_slide: dict, template_mode: bool, slide_no: int, total: int) -> float:
    """Draw the slide title; return the y (inches) where the claim may start."""
    from pptx.util import Inches
    from pptx.dml.color import RGBColor

    if template_mode:
        if slide.shapes.title is not None:
            slide.shapes.title.text = plan_slide["title"]
            for paragraph in slide.shapes.title.text_frame.paragraphs:
                for run in paragraph.runs:
                    _set_run_font(run, 30, bold=True, color=ACCENT)
        return LAYOUT["claim_y"]

    title = plan_slide["title"]
    width = DECK_W_IN - 1.7
    size = 30 if len(title) <= 48 else 25 if len(title) <= 72 else 21
    lines = _estimate_lines(title, width, size)
    title_h = lines * size * 1.28 / 72.0 + 0.06

    box, frame = _textbox(slide, 0.85, LAYOUT["title_top"], width, title_h)
    run = frame.paragraphs[0].add_run()
    run.text = title
    _set_run_font(run, size, bold=True, color=ACCENT)

    rule_y = LAYOUT["title_top"] + title_h + 0.14
    rule, _ = _textbox(slide, 0.85, rule_y, 2.1, 0.06)
    rule.fill.solid()
    rule.fill.fore_color.rgb = RGBColor(*ACCENT_2)
    return rule_y + 0.20


def build_body(slide, plan_slide: dict, template_mode: bool, claim_y: float | None = None):
    from pptx.util import Inches
    from pptx.dml.color import RGBColor

    bullets = [b for b in plan_slide.get("bullets") or [] if b]
    claim = plan_slide.get("claim") or ""
    width = DECK_W_IN - 1.7
    claim_y = claim_y if claim_y is not None else LAYOUT["claim_y"]
    body_floor = LAYOUT["fig_y"] - 0.12 if plan_slide["kind"] in ("figure", "table") else LAYOUT["footer_y"] - 0.30
    body_top = claim_y + (LAYOUT["claim_h"] + 0.10 if claim else 0.0)
    body_h = max(1.6, body_floor - body_top)

    if template_mode:
        body_placeholder = None
        for shape in slide.placeholders:
            if shape.placeholder_format.idx != 0:
                body_placeholder = shape
                break
        if body_placeholder is None:
            return
        # Write into the template's own placeholder: it already owns bullet
        # formatting, indentation and font size. Overlaying a textbox here is
        # what produced doubled bullets and collided text in testing.
        text_frame = body_placeholder.text_frame
        text_frame.clear()
        first = True
        if claim:
            paragraph = text_frame.paragraphs[0]
            run = paragraph.add_run()
            run.text = claim
            _set_run_font(run, 16, bold=False, color=MUTED)
            first = False
        for text in bullets:
            paragraph = text_frame.paragraphs[0] if first else text_frame.add_paragraph()
            run = paragraph.add_run()
            run.text = text
            _set_run_font(run, 18, color=INK)
            first = False
        return

    frame = None

    if claim:
        box, claim_frame = _textbox(slide, 0.85, claim_y, width, LAYOUT["claim_h"])
        run = claim_frame.paragraphs[0].add_run()
        run.text = claim
        _set_run_font(run, 16, bold=False, color=MUTED)

    if bullets:
        size = _fit_size(bullets, width, body_h, [20, 18, 16, 15, 14])
        if frame is None:
            box, frame = _textbox(slide, 0.85, body_top, width, body_h)
        frame.word_wrap = True
        for i, text in enumerate(bullets):
            paragraph = frame.paragraphs[0] if i == 0 else frame.add_paragraph()
            paragraph.space_after = __import__("pptx").util.Pt(10)
            run = paragraph.add_run()
            run.text = f"• {text}"
            _set_run_font(run, size, color=INK)


def build_figure_placeholder(slide, plan_slide: dict, work: Path):
    """A visible frame that says where the original figure/table lives.

    The deck never copies pixels out of the paper, so the frame states the exact
    source location instead of pretending to show data.
    """
    from pptx.util import Inches, Pt
    from pptx.dml.color import RGBColor
    from pptx.enum.text import PP_ALIGN
    from pptx.enum.shapes import MSO_SHAPE

    label = None
    for anchor in plan_slide.get("evidence") or []:
        if anchor.get("figure"):
            label = anchor["figure"]
            break
    if not label:
        return
    page = next((a.get("page") for a in plan_slide.get("evidence") or [] if a.get("page")), None)

    top = LAYOUT["fig_y"] - 0.55
    height = (LAYOUT["footer_y"] - 0.35) - top
    frame_shape = slide.shapes.add_shape(
        MSO_SHAPE.ROUNDED_RECTANGLE, Inches(0.85), Inches(top), Inches(DECK_W_IN - 1.7), Inches(height)
    )
    frame_shape.fill.background()
    frame_shape.line.color.rgb = RGBColor(0xC9, 0xD0, 0xDA)
    frame_shape.line.width = Pt(1)
    frame_shape.shadow.inherit = False

    text_frame = frame_shape.text_frame
    text_frame.word_wrap = True
    paragraph = text_frame.paragraphs[0]
    paragraph.alignment = PP_ALIGN.CENTER
    run = paragraph.add_run()
    run.text = label + (f"　（原文第 {page} 页）" if page else "")
    _set_run_font(run, 16, bold=True, color=RGBColor(0x55, 0x5F, 0x70))

    second = text_frame.add_paragraph()
    second.alignment = PP_ALIGN.CENTER
    run2 = second.add_run()
    run2.text = "此处按论文原始图/表复核；未复制像素，以免误导读图"
    _set_run_font(run2, 11, color=RGBColor(0x8A, 0x92, 0xA0))


def build_footer(slide, plan_slide: dict, slide_no: int, total: int):
    from pptx.util import Inches
    from pptx.dml.color import RGBColor

    anchors = plan_slide.get("evidence") or []
    pages = sorted({str(a["page"]) for a in anchors if a.get("page")})
    section = next((a.get("section") for a in anchors if a.get("section")), "")
    if section in ("section", "unknown", ""):
        section = "正文"
    bits = []
    if section and section != "unknown":
        bits.append(section)
    if pages:
        bits.append("p." + ",".join(pages))
    evidence_text = " · ".join(bits)

    box, frame = _textbox(slide, 0.85, DECK_H_IN - 0.62, DECK_W_IN - 2.6, 0.34)
    run = frame.paragraphs[0].add_run()
    run.text = f"依据：{evidence_text}" if evidence_text else "依据：原文"
    _set_run_font(run, 10, color=MUTED)

    num_box, num_frame = _textbox(slide, DECK_W_IN - 1.35, DECK_H_IN - 0.62, 0.7, 0.34)
    num_frame.paragraphs[0].alignment = 3  # right
    num_run = num_frame.paragraphs[0].add_run()
    num_run.text = f"{slide_no}/{total}"
    _set_run_font(num_run, 10, color=RGBColor(*MUTED))


def add_notes(slide, plan_slide: dict):
    notes = plan_slide.get("notes") or ""
    anchors = plan_slide.get("evidence") or []
    lines = [notes] if notes else []
    if anchors:
        src = "; ".join(
            f"p.{a.get('page')} {a.get('section','')}".strip() for a in anchors if a.get("page")
        )
        if src:
            lines.append(f"\n出处：{src}")
    lines.append("\n（如被追问细节，先回到原文对应页核对，再回答。）")
    slide.notes_slide.notes_text_frame.text = "\n".join(lines).strip()


def stage_build(args: argparse.Namespace) -> int:
    try:
        from pptx import Presentation
        from pptx.util import Inches
    except Exception as exc:
        die(f"python-pptx is required for build: {exc}")

    plan = read_json(Path(args.plan))
    work = Path(args.work)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)

    template_path = args.template or plan.get("template")
    template_mode = False
    if template_path:
        tp = Path(template_path).expanduser()
        if tp.exists():
            prs = Presentation(str(tp))
            template_mode = True
            layouts = _template_layouts(prs)
        else:
            log(f"template not found, using built-in theme: {tp}")
            prs = Presentation()
            layouts = None
    else:
        prs = Presentation()
        layouts = None

    if not template_mode:
        _blank_template(prs)

    slides = plan["slides"]
    total = len(slides)

    for plan_slide in slides:
        if template_mode:
            role = "title" if plan_slide["kind"] == "title" else "content"
            slide = prs.slides.add_slide(prs.slide_layouts[layouts[role]])
        else:
            slide = prs.slides.add_slide(prs.slide_layouts[6])

        if plan_slide["kind"] == "title":
            build_title_slide(slide, plan_slide, template_mode, total)
        else:
            claim_y = build_slide_title(slide, plan_slide, template_mode, plan_slide["index"], total)
            build_body(slide, plan_slide, template_mode, claim_y)
            if plan_slide["kind"] in ("figure", "table"):
                build_figure_placeholder(slide, plan_slide, work)
            build_footer(slide, plan_slide, plan_slide["index"], total)
        add_notes(slide, plan_slide)

    prs.save(str(out))

    evidence = OrderedDict(
        schema="paper2slides/evidence/v1",
        deck=out.name,
        source=plan.get("source"),
        template=template_mode,
        slides=[
            OrderedDict(
                index=s["index"],
                title=s["title"],
                claim=s.get("claim", ""),
                evidence=s.get("evidence", []),
                notes_chars=len(s.get("notes") or ""),
            )
            for s in slides
        ],
    )
    write_json(out.with_suffix(".evidence.json"), evidence)
    log(f"build: {total} slides -> {out} ({'template' if template_mode else 'built-in theme'})")
    return 0


# --------------------------------------------------------------------------- #
# stage: verify
# --------------------------------------------------------------------------- #

def _numbers_in(text: str) -> set[str]:
    return {m.group("num") for m in NUMERIC_RE.finditer(text)} | set(
        re.findall(r"\b\d+(?:\.\d+)?\b", text)
    )


def _render(deck: Path, work: Path) -> dict:
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        return OrderedDict(available=False, reason="LibreOffice (soffice) not on PATH")
    outdir = work / "render"
    outdir.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [soffice, "--headless", "--convert-to", "pdf", "--outdir", str(outdir), str(deck)],
        capture_output=True,
        text=True,
    )
    pdf = sorted(outdir.glob("*.pdf"))
    result = OrderedDict(
        available=True,
        converted=proc.returncode == 0 and bool(pdf),
        pdf=str(pdf[-1]) if pdf else None,
        log=(proc.stdout or proc.stderr or "")[:400],
    )
    if pdf and shutil.which("pdftoppm"):
        png_prefix = outdir / "slide"
        subprocess.run(
            ["pdftoppm", "-png", "-r", "80", str(pdf[-1]), str(png_prefix)],
            capture_output=True,
            text=True,
        )
        result["pngs"] = len(list(outdir.glob("slide*.png")))
    return result


def stage_verify(args: argparse.Namespace) -> int:
    try:
        from pptx import Presentation
    except Exception as exc:
        die(f"python-pptx is required for verify: {exc}")

    deck = Path(args.deck)
    if not deck.exists():
        die(f"deck not found: {deck}")
    work = Path(args.work)
    source_text = ""
    if args.source:
        data = read_json(Path(args.source))
        source_text = "\n".join(p["text"] for p in data["pages"])
    source_numbers = _numbers_in(source_text) if source_text else None

    prs = Presentation(str(deck))
    slide_width_in = prs.slide_width / EMU_PER_INCH
    issues: list[dict] = []
    rows: list[dict] = []

    for i, slide in enumerate(prs.slides, start=1):
        texts = []
        titles = []
        for shape in slide.shapes:
            if not shape.has_text_frame:
                continue
            value = shape.text_frame.text.strip()
            if not value:
                continue
            texts.append(value)
            if shape == slide.shapes.title or (value and len(value) < 120 and not titles):
                titles.append(value)
        body_text = "\n".join(texts)
        notes = slide.notes_slide.notes_text_frame.text if slide.has_notes_slide else ""

        missing_numbers = []
        if source_numbers is not None:
            for number in _numbers_in(body_text):
                if number not in source_numbers and len(number) >= 2:
                    missing_numbers.append(number)

        overflow = []
        for shape in slide.shapes:
            if not shape.has_text_frame or not shape.text_frame.text.strip():
                continue
            width_in = shape.width / EMU_PER_INCH
            height_in = shape.height / EMU_PER_INCH
            size_pt = None
            for paragraph in shape.text_frame.paragraphs:
                for run in paragraph.runs:
                    if run.font.size is not None:
                        size_pt = run.font.size.pt
                        break
                if size_pt:
                    break
            if not size_pt:
                continue
            lines = _estimate_lines(shape.text_frame.text, width_in, size_pt)
            needed = lines * size_pt * 1.22 / 72.0
            if needed > height_in * 1.08:
                overflow.append(OrderedDict(shape=shape.name, needed_in=round(needed, 2), has_in=round(height_in, 2)))

        row = OrderedDict(
            index=i,
            title=(titles[0] if titles else "")[:120],
            chars=len(body_text),
            notes_chars=len(notes),
            overflow=overflow,
            numbers_not_in_source=sorted(set(missing_numbers)),
        )
        rows.append(row)

        if not titles:
            issues.append(OrderedDict(slide=i, level="error", code="missing_title", detail="slide has no title text"))
        if not notes:
            issues.append(OrderedDict(slide=i, level="warn", code="missing_notes", detail="slide has no speaker notes"))
        if row["numbers_not_in_source"]:
            issues.append(
                OrderedDict(
                    slide=i,
                    level="warn",
                    code="number_unverified",
                    detail="numbers on slide not found in source text: " + ", ".join(row["numbers_not_in_source"][:6]),
                )
            )
        if overflow:
            issues.append(
                OrderedDict(slide=i, level="warn", code="possible_overflow", detail=f"{len(overflow)} text shape(s) may overflow")
            )

    render = _render(deck, work) if not args.no_render else OrderedDict(available=False, reason="skipped")

    report = OrderedDict(
        schema="paper2slides/verify/v1",
        deck=str(deck),
        slide_count=len(prs.slides),
        slide_width_in=round(slide_width_in, 3),
        slides=rows,
        issues=issues,
        render=render,
        ok=not any(i["level"] == "error" for i in issues),
    )
    out = Path(args.out) if args.out else work / "verify.json"
    write_json(out, report)

    errors = [i for i in issues if i["level"] == "error"]
    warns = [i for i in issues if i["level"] == "warn"]
    log(f"verify: {len(prs.slides)} slides, {len(errors)} errors, {len(warns)} warnings -> {out}")
    return 0 if not errors else 1


# --------------------------------------------------------------------------- #
# stage: result
# --------------------------------------------------------------------------- #

def stage_result(args: argparse.Namespace) -> int:
    """Compose result.json from whatever the case declared, plus honest extras."""
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)

    contract_keys: list[str] = []
    case_id = None
    case_payload = {}
    if args.case:
        case_path = Path(args.case)
        if case_path.exists():
            case_payload = read_json(case_path)
            contract = case_payload.get("output_contract") or case_payload.get("outputContract") or {}
            if isinstance(contract, dict):
                contract_keys = list(contract.keys())
            case_id = (
                case_payload.get("case_id")
                or case_payload.get("id")
                or case_payload.get("caseId")
            )

    evidence_path = Path(args.deck).with_suffix(".evidence.json")
    evidence = read_json(evidence_path) if evidence_path.exists() else None
    verify_path = Path(args.verify) if args.verify else None
    verify = read_json(verify_path) if verify_path and verify_path.exists() else None

    result = OrderedDict()
    result["case_id"] = case_id
    result["status"] = args.status
    result["deck"] = str(Path(args.deck))
    result["evidence_map"] = str(evidence_path)
    if verify:
        result["verify_report"] = str(verify_path)
        result["render"] = verify.get("render")
        result["issues"] = verify.get("issues", [])
    if evidence:
        result["slides"] = [
            OrderedDict(
                index=s["index"],
                title=s["title"],
                claim=s.get("claim"),
                evidence=s.get("evidence"),
            )
            for s in evidence.get("slides", [])
        ]
    result["sources"] = OrderedDict(
        pdf=args.pdf,
        note="所有主张均标注原文页码；未复制原文图表像素，页面中给出图/表编号供复核。",
    )
    result["uncertainty"] = args.uncertainty or []
    result["changes"] = [
        "由 plan.json 驱动生成，页面文字可逐页编辑",
        "讲稿与页面文字分离，讲稿含过渡与被追问时的补充证据",
    ]
    if contract_keys:
        result["output_contract_keys"] = contract_keys
        missing = [k for k in contract_keys if k not in result]
        result["output_contract_missing"] = missing
        result["output_contract_note"] = (
            "契约字段见 output_contract_keys；本文件优先保证 deck/evidence_map/status/case_id 等可核验字段，"
            "其余字段请在评审前按 case.json 的 output_contract 逐项补齐。"
        )
    if case_payload:
        result["case_input_keys"] = list(case_payload.keys())

    write_json(out, result)
    log(f"result: {out}")
    return 0


# --------------------------------------------------------------------------- #
# stage: all
# --------------------------------------------------------------------------- #

def stage_all(args: argparse.Namespace) -> int:
    work = Path(args.work)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    pdf = args.pdf
    if not pdf:
        die("--pdf is required for 'all'")
    stage_extract(argparse.Namespace(pdf=pdf, work=str(work)))
    plan_args = argparse.Namespace(
        work=str(work), out=str(work / "plan.json"), max_slides=args.max_slides,
        lang=args.lang, template=args.template,
    )
    stage_plan(plan_args)
    deck = out / (args.name or "slides.pptx")
    stage_build(
        argparse.Namespace(
            plan=str(work / "plan.json"), work=str(work), out=str(deck), template=args.template
        )
    )
    stage_verify(
        argparse.Namespace(
            deck=str(deck), work=str(work), source=str(work / "pages.json"),
            out=str(work / "verify.json"), no_render=args.no_render,
        )
    )
    return 0


# --------------------------------------------------------------------------- #
# cli
# --------------------------------------------------------------------------- #

def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="p2s", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("extract", help="PDF -> per-page text")
    p.add_argument("--pdf", required=True)
    p.add_argument("--work", default="work")
    p.set_defaults(func=stage_extract)

    p = sub.add_parser("plan", help="text -> draft plan.json")
    p.add_argument("--work", default="work")
    p.add_argument("--out")
    p.add_argument("--max-slides", type=int, default=9)
    p.add_argument("--lang", choices=["zh", "en"], default="zh")
    p.add_argument("--template")
    p.set_defaults(func=stage_plan)

    p = sub.add_parser("build", help="plan.json -> pptx")
    p.add_argument("--plan", required=True)
    p.add_argument("--work", default="work")
    p.add_argument("--out", required=True)
    p.add_argument("--template")
    p.set_defaults(func=stage_build)

    p = sub.add_parser("verify", help="check deck structure, numbers, render")
    p.add_argument("--deck", required=True)
    p.add_argument("--work", default="work")
    p.add_argument("--source")
    p.add_argument("--out")
    p.add_argument("--no-render", action="store_true")
    p.set_defaults(func=stage_verify)

    p = sub.add_parser("result", help="compose result.json")
    p.add_argument("--case")
    p.add_argument("--deck", required=True)
    p.add_argument("--pdf", default="")
    p.add_argument("--verify")
    p.add_argument("--out", required=True)
    p.add_argument("--status", default="partial")
    p.add_argument("--uncertainty", nargs="*", default=[])
    p.set_defaults(func=stage_result)

    p = sub.add_parser("all", help="extract + plan + build + verify")
    p.add_argument("--pdf", required=True)
    p.add_argument("--work", default="work")
    p.add_argument("--out", default="output")
    p.add_argument("--max-slides", type=int, default=9)
    p.add_argument("--lang", choices=["zh", "en"], default="zh")
    p.add_argument("--template")
    p.add_argument("--name")
    p.add_argument("--no-render", action="store_true")
    p.set_defaults(func=stage_all)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
