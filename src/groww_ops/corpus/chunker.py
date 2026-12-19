"""Section-aware and table-preserving corpus chunker (Phase 2)."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from bs4 import BeautifulSoup, Tag

from groww_ops.corpus.fetcher import FetchResult
from groww_ops.domain.models import CorpusChunk, OfficialSource
from groww_ops.guardrails.pii import redact_pii

_GROWW_CUTOFF_RE = re.compile(
    r"(?:Vaishnavi Tech Park|Share Market Indices\s+F&O|"
    r"Invest with India's #1 Stock Broker|Recent Posts\s+Milestone Gears|"
    r"Do you like this edition\?|All Topics\s+FnO)",
    re.IGNORECASE,
)


def _strip_html_fragment(raw_html: str) -> str:
    if not raw_html:
        return ""
    soup = BeautifulSoup(raw_html, "html.parser")
    return " ".join(soup.get_text(" ").split())


def _chunk_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _split_long_section(
    prefix: str, body: str, max_chars: int
) -> list[str]:
    clean_body = " ".join(body.split())
    if not clean_body:
        return []
    full = f"{prefix}: {clean_body}"
    if len(full) <= max_chars:
        return [full]

    budget = max(200, max_chars - len(prefix) - 4)
    words = clean_body.split(" ")
    pieces: list[str] = []
    current: list[str] = []
    curr_len = 0
    for word in words:
        add_len = len(word) + (1 if current else 0)
        if current and curr_len + add_len > budget:
            pieces.append(f"{prefix}: {' '.join(current)}")
            current = [word]
            curr_len = len(word)
        else:
            current.append(word)
            curr_len += add_len
    if current:
        pieces.append(f"{prefix}: {' '.join(current)}")
    return pieces


def _extract_hdfc_structured_sections(
    source: OfficialSource, fetch_result: FetchResult
) -> list[tuple[str, str]]:
    """Build self-contained scheme sections from HDFC __NEXT_DATA__ and FAQ JSON-LD."""
    sections: list[tuple[str, str]] = []
    data = (fetch_result.structured_data or {}).get("singleFundResponse", {}).get("data", {})
    details = data.get("details", []) if isinstance(data, dict) else []

    overview_obj: dict[str, Any] = {}
    managers_list: list[dict[str, Any]] = []
    for item in details:
        if isinstance(item, dict):
            if "Overview" in item and isinstance(item["Overview"], dict):
                overview_obj = item["Overview"]
            if "managers" in item and isinstance(item["managers"], list):
                managers_list = item["managers"]

    ov_desc = _strip_html_fragment(str(overview_obj.get("overviewDescription", "")))
    ov_data = overview_obj.get("data", {}) if isinstance(overview_obj.get("data"), dict) else {}

    if ov_desc or ov_data:
        aum = ov_data.get("aum", "")
        aum_date = ov_data.get("aumAsMonth", "")
        inc_date = ov_data.get("inceptionDate", "")
        ov_parts = [p for p in (ov_desc,) if p]
        if aum:
            ov_parts.append(f"AUM: Rs. {aum} Cr {aum_date}.")
        if inc_date:
            ov_parts.append(f"Inception Date: {inc_date}.")
        if ov_parts:
            sections.append(("Overview & Investment Objective", " ".join(ov_parts)))

    # Expense Ratio (TER) & Minimum Investment
    ter_direct = ov_data.get("terDirecct") or ov_data.get("terDirect")
    ter_regular = ov_data.get("terRegular")
    min_sip = ov_data.get("minimumSip")
    lock_in = _strip_html_fragment(str(ov_data.get("lockInValue") or ov_data.get("lockIn") or ""))
    entry_load = _strip_html_fragment(str(ov_data.get("entryLoad", "")))
    ter_info = _strip_html_fragment(str(ov_data.get("terinfo", "")))

    fee_parts: list[str] = []
    if ter_direct is not None:
        fee_parts.append(f"Direct Plan Total Expense Ratio (TER): {ter_direct}%.")
    if ter_regular is not None:
        fee_parts.append(f"Regular Plan TER: {ter_regular}%.")
    if min_sip:
        fee_parts.append(f"Minimum SIP amount: Rs. {min_sip}.")
    if entry_load:
        fee_parts.append(f"Entry load: {entry_load}")
    if lock_in:
        fee_parts.append(f"Lock-in period: {lock_in}")
    if ter_info:
        fee_parts.append(ter_info)
    if fee_parts:
        sections.append(("Expense Ratio (TER) & Minimum Investment", " ".join(fee_parts)))

    # Exit Load
    exit_load = _strip_html_fragment(str(ov_data.get("exitLoad") or ""))
    exit_load_val = _strip_html_fragment(str(ov_data.get("exitLoadValue") or ""))
    if exit_load or exit_load_val:
        sections.append(("Exit Load", " ".join(p for p in (exit_load, exit_load_val) if p)))

    # Benchmark, Riskometer & Suitability
    benchmarks = ov_data.get("benchmark") or []
    bench_str = (
        ", ".join(str(b) for b in benchmarks)
        if isinstance(benchmarks, list)
        else str(benchmarks)
    )
    risks = ov_data.get("risk") or []
    risk_names = [
        str(r.get("name")) for r in risks if isinstance(r, dict) and r.get("name")
    ]
    suitable = ov_data.get("sutiableFor") or ov_data.get("suitableFor") or []
    suggested_for = ov_data.get("suggestedFor") or ""
    bench_parts: list[str] = []
    if bench_str:
        bench_parts.append(f"Benchmark index: {bench_str}.")
    if risk_names:
        bench_parts.append(f"Riskometer rating: {', '.join(risk_names)} risk.")
    if suitable:
        bench_parts.append(f"Suitable for: {', '.join(str(s) for s in suitable)}.")
    if suggested_for:
        bench_parts.append(f"Suggested investment horizon: {suggested_for}.")
    if bench_parts:
        sections.append(("Benchmark & Riskometer", " ".join(bench_parts)))

    # Fund Managers
    if managers_list:
        mgr_strs = []
        for m in managers_list:
            name = m.get("managerName", "")
            since = m.get("since", "")
            desig = m.get("desgination") or m.get("designation") or ""
            if name:
                mgr_strs.append(f"{name} {since} ({desig})".strip())
        if mgr_strs:
            sections.append(("Fund Managers", "Managed by: " + "; ".join(mgr_strs) + "."))

    # FAQPage JSON-LD from HTML
    soup = BeautifulSoup(fetch_result.html, "html.parser")
    for ld_script in soup.find_all("script", type="application/ld+json"):
        if not ld_script.string:
            continue
        try:
            ld_json = json.loads(ld_script.string)
        except json.JSONDecodeError:
            continue
        if isinstance(ld_json, dict) and ld_json.get("@type") == "FAQPage":
            faq_parts: list[str] = []
            for q in ld_json.get("mainEntity", []):
                if isinstance(q, dict):
                    q_name = str(q.get("name", "")).strip()
                    ans = str((q.get("acceptedAnswer") or {}).get("text", "")).strip()
                    if q_name and ans:
                        faq_parts.append(f"{q_name} {ans}")
            if faq_parts:
                sections.append(("FAQs & How to Invest", " ".join(faq_parts)))

    return sections


def _extract_table_chunks(table: Tag) -> list[str]:
    """Extract table rows while repeating header row context if split (P2-01)."""
    rows = table.find_all("tr")
    if not rows:
        return []

    header_cells = [c.get_text(" ", strip=True) for c in rows[0].find_all(["th", "td"])]
    header_line = " | ".join(c for c in header_cells if c)
    lines: list[str] = []
    for row in rows[1:] if header_line else rows:
        cells = [c.get_text(" ", strip=True) for c in row.find_all(["th", "td"])]
        row_text = " | ".join(c for c in cells if c)
        if row_text:
            lines.append(f"[{header_line}] -> {row_text}" if header_line else row_text)
    if not lines and header_line:
        lines.append(header_line)
    return lines


def _extract_html_sections(
    source: OfficialSource, html: str
) -> list[tuple[str, str]]:
    """Extract heading-anchored sections from general HTML pages (AMFI/SEBI/Groww)."""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(
        ["script", "style", "noscript", "svg", "header", "nav", "footer", "aside", "input"]
    ):
        tag.decompose()

    root = soup.find("article") or soup.find("main") or soup.body or soup
    sections: list[tuple[str, list[str]]] = []
    current_heading = source.title
    current_parts: list[str] = []

    def _flush() -> None:
        nonlocal current_parts
        joined = " ".join(current_parts).strip()
        if source.id.startswith("groww_"):
            cutoff = _GROWW_CUTOFF_RE.search(joined)
            if cutoff:
                joined = joined[: cutoff.start()].strip()
        if joined:
            sections.append((current_heading, [joined]))
        current_parts = []

    stop_parsing = False
    for el in root.descendants:
        if stop_parsing or not isinstance(el, Tag):
            continue
        if el.name in {"h1", "h2", "h3", "h4"}:
            heading_text = " ".join(el.get_text(" ").split())
            if source.id.startswith("groww_") and _GROWW_CUTOFF_RE.search(heading_text):
                stop_parsing = True
                break
            if heading_text:
                _flush()
                current_heading = heading_text
        elif el.name == "table":
            # Only process top-level tables (skip nested)
            if el.find_parent("table") is None:
                table_lines = _extract_table_chunks(el)
                if table_lines:
                    current_parts.extend(table_lines)
        elif el.name in {"p", "li"}:
            # Skip elements inside tables (handled above)
            if el.find_parent("table") is not None:
                continue
            if el.name == "li":
                # Let traversal descend into <li> items that wrap a heading (e.g. FAQ accordions).
                if el.find(["h1", "h2", "h3", "h4"]) is not None:
                    continue
                parent_li = el.find_parent("li")
                if parent_li is not None and parent_li.find(["h1", "h2", "h3", "h4"]) is None:
                    continue
            else:
                if el.find_parent("p") is not None:
                    continue
                parent_li = el.find_parent("li")
                if parent_li is not None and parent_li.find(["h1", "h2", "h3", "h4"]) is None:
                    continue
            txt = " ".join(el.get_text(" ").split())
            if source.id.startswith("groww_") and _GROWW_CUTOFF_RE.search(txt):
                cutoff = _GROWW_CUTOFF_RE.search(txt)
                if cutoff and cutoff.start() > 0:
                    current_parts.append(txt[: cutoff.start()].strip())
                stop_parsing = True
                break
            if txt:
                current_parts.append(txt)

    _flush()

    flattened: list[tuple[str, str]] = [
        (heading, " ".join(parts)) for heading, parts in sections if " ".join(parts).strip()
    ]
    if not flattened:
        fallback_txt = " ".join(root.get_text(" ").split())
        if source.id.startswith("groww_"):
            cutoff = _GROWW_CUTOFF_RE.search(fallback_txt)
            if cutoff:
                fallback_txt = fallback_txt[: cutoff.start()].strip()
        if fallback_txt:
            flattened.append((source.title, fallback_txt))
    return flattened


def chunk_source(
    source: OfficialSource,
    fetch_result: FetchResult,
    *,
    max_chunk_chars: int = 1100,
) -> list[CorpusChunk]:
    """Split a fetched official source into section-aware, self-contained CorpusChunks."""
    raw_sections: list[tuple[str, str]] = []
    if fetch_result.structured_data and source.id.startswith("hdfc_"):
        raw_sections.extend(_extract_hdfc_structured_sections(source, fetch_result))

    html_sections = _extract_html_sections(source, fetch_result.html)
    if not raw_sections:
        raw_sections = html_sections
    else:
        # Include non-trivial narrative/FAQ sections from HDFC HTML (keep short FAQ answers >=15).
        for heading, text in html_sections:
            if len(text) >= 15 and not text.startswith("Home >") and text != "No data available":
                raw_sections.append((heading, text))

    chunks: list[CorpusChunk] = []
    seen_texts: set[str] = set()
    chunk_idx = 0

    for section_heading, body in raw_sections:
        clean_heading = section_heading[:200].strip() or source.title
        prefix = f"{source.title} — {clean_heading}"
        for piece in _split_long_section(prefix, body, max_chunk_chars):
            safe_piece, _ = redact_pii(piece)
            if safe_piece in seen_texts:
                continue
            seen_texts.add(safe_piece)
            chunks.append(
                CorpusChunk(
                    id=f"{source.id}__chunk_{chunk_idx:03d}",
                    source_id=source.id,
                    section_heading=clean_heading,
                    text=safe_piece,
                    content_hash=_chunk_hash(safe_piece),
                    chunk_index=chunk_idx,
                )
            )
            chunk_idx += 1

    return chunks
