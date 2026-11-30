"""Build a bounded PDF index for selecting evidence before rasterizing full pages."""

import re
from collections import Counter

import fitz

MAX_INDEX_PAGES = 96
MAX_CANDIDATES = 32


def page_index(data: bytes, question: str) -> tuple[list[int], dict[int, str]]:
    terms = set(re.findall(r"[^\W_]{3,}", question.casefold())) - {
        "the",
        "how",
        "what",
        "does",
        "which",
        "for",
        "and",
        "are",
        "can",
        "from",
        "with",
        "this",
        "paper",
        "explain",
        "about",
        "would",
        "their",
        "that",
        "into",
    }
    with fitz.open(stream=data, filetype="pdf") as doc:
        if not len(doc) or doc.needs_pass:
            raise ValueError("Choose a readable, unlocked PDF.")
        first = list(range(1, min(3, len(doc)) + 1))
        if len(doc) <= 3:
            return first, {}
        scored = []
        for i in range(min(len(doc), MAX_INDEX_PAGES)):
            body = doc[i].get_text()[:18000]
            # Retain section/figure labels and the passage most relevant to the question,
            # even when that passage starts midway down the page.
            lines = [line.strip() for line in body.splitlines() if line.strip()]
            landmarks = [
                line
                for line in lines
                if re.match(r"^(?:\d+(?:\.\d+)*\s+[A-Z]|(?:Figure|Table)\s+\d+)", line)
            ]
            flat = " ".join(lines)
            if not flat:
                continue
            chunks = [flat[start : start + 500] for start in range(0, len(flat), 450)]

            def matches(chunk: str) -> int:
                counts = Counter(re.findall(r"[^\W_]+", chunk.casefold()))
                return sum(min(2, counts[t]) for t in terms)

            best = max(chunks, key=matches)
            score = matches(best)
            opening = flat[:850]
            snippet = opening + "\n" + " ".join(landmarks)[:220]
            if best not in opening:
                snippet += "\n" + best
            scored.append((score, i + 1, snippet))
        if not scored:
            return first, {}
        ranked = sorted(scored, key=lambda row: (-row[0], row[1]))
        shortlist = ranked[:MAX_CANDIDATES]
        fallback = [n for _, n, _ in ranked[:3]] if ranked[0][0] else first
        return sorted(fallback), {
            n: snippet for _, n, snippet in sorted(shortlist, key=lambda row: row[1])
        }
