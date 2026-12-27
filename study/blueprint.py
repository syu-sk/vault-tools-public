"""blueprint.py — load and validate a module's Blueprint.md (Study Engine v3, proposal §4.2, §4.3, §4.8)."""
from __future__ import annotations

import re
import statistics
from dataclasses import dataclass, field
from pathlib import Path

import notes

TYPES = ("mcq", "numeric", "matrix", "short", "worked", "code")
AUTO_TYPES = ("mcq", "numeric", "matrix")
BASES = ("papers", "notes")
COLUMNS = ["Id", "Archetype", "Basis", "Topics", "Sources", "Type", "Marks share %", "Seen in",
           "Examined", "Notes"]
_ID_RE = re.compile(r"^a\d{2}$")


@dataclass
class Archetype:
    id: str
    name: str
    basis: str
    topics: list[str]
    sources: list[tuple[str, str]]
    type: str
    share: float
    seen: str
    examined: bool
    notes: str

    def to_dict(self) -> dict:
        return {"id": self.id, "name": self.name, "basis": self.basis, "topics": self.topics,
                "sources": [f"{n}#{h}" for n, h in self.sources], "type": self.type,
                "share": self.share, "seen_in": self.seen, "examined": self.examined,
                "notes": self.notes}


@dataclass
class Blueprint:
    path: Path
    module: str
    semester: str
    active: bool
    exam_format: str
    confidence: str
    archetypes: list[Archetype] = field(default_factory=list)

    @property
    def dir(self) -> Path:
        return self.path.parent

    def by_id(self) -> dict[str, Archetype]:
        return {a.id: a for a in self.archetypes}

    def examined(self) -> list[Archetype]:
        return [a for a in self.archetypes if a.examined]


def find_modules(vault: Path) -> tuple[dict[str, Path], list[str]]:
    """{module code: Blueprint.md path} from Study/*/*/Blueprint.md, plus duplicate-code errors."""
    found: dict[str, list[Path]] = {}
    for p in sorted((Path(vault) / "Study").glob("*/*/Blueprint.md")):
        found.setdefault(p.parent.name, []).append(p)
    errors = [f"module code {m} has a blueprint in more than one semester: "
              + ", ".join(str(p.parent.parent.name) for p in ps)
              for m, ps in found.items() if len(ps) > 1]
    return {m: ps[0] for m, ps in found.items()}, errors


def _split_row(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


def _parse_bool(v) -> bool | None:
    v = str(v).strip().lower()
    return True if v == "true" else False if v == "false" else None


def load(path: Path, vault: Path | None = None) -> tuple[Blueprint | None, list[str]]:
    """Parse and validate. Returns (blueprint or None if unreadable, problems). With `vault`
    given, Sources are checked against the notes."""
    path = Path(path)
    errs: list[str] = []
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        return None, [f"{path}: cannot read ({exc.__class__.__name__})"]
    fm, body = notes.parse_frontmatter(text)
    if fm.get("type") != "study-blueprint":
        errs.append("frontmatter: type must be study-blueprint")
    module = str(fm.get("module", "")).strip()
    semester = str(fm.get("semester", "")).strip()
    if module != path.parent.name:
        errs.append(f"frontmatter: module {module!r} does not match the folder {path.parent.name!r}")
    if semester != path.parent.parent.name:
        errs.append(f"frontmatter: semester {semester!r} does not match the folder {path.parent.parent.name!r}")
    active = _parse_bool(fm.get("active", ""))
    if active is None:
        errs.append("frontmatter: active must be true or false")
    confidence = str(fm.get("confidence", "")).strip()
    if confidence not in ("high", "low"):
        errs.append("frontmatter: confidence must be high or low")
    bp = Blueprint(path, module or path.parent.name, semester or path.parent.parent.name,
                   bool(active), str(fm.get("exam_format", "")), confidence or "high")

    lines = body.splitlines()
    hdr = next((i for i, l in enumerate(lines) if l.strip().startswith("| Id |")), None)
    if hdr is None:
        return bp, errs + ["table: no header row starting with '| Id |'"]
    cols = _split_row(lines[hdr])
    if cols != COLUMNS:
        return bp, errs + [f"table: columns must be {' | '.join(COLUMNS)}"]
    seen_ids: set[str] = set()
    for n, line in enumerate(lines[hdr + 2:], start=1):
        if not line.strip().startswith("|"):
            break
        c = dict(zip(COLUMNS, _split_row(line)))
        aid = c.get("Id", "")
        where = f"row {aid or n}"
        if not _ID_RE.match(aid):
            errs.append(f"{where}: id must be 'a' plus two digits")
        if aid in seen_ids:
            errs.append(f"{where}: duplicate id")
        seen_ids.add(aid)
        typ = c.get("Type", "")
        if typ not in TYPES:
            errs.append(f"{where}: unknown type {typ!r} (one of {', '.join(TYPES)})")
        basis = c.get("Basis", "")
        if basis not in BASES:
            errs.append(f"{where}: unknown basis {basis!r} (papers or notes)")
        ex = c.get("Examined", "")
        if ex not in ("yes", "no"):
            errs.append(f"{where}: Examined must be yes or no")
        try:
            share = float(c.get("Marks share %", ""))
            if share < 0:
                raise ValueError
        except ValueError:
            errs.append(f"{where}: marks share must be a number of at least 0")
            share = 0.0
        if ex == "no" and share != 0:
            errs.append(f"{where}: a row that is not examined must have share 0")
        srcs = []
        for s in [s.strip() for s in c.get("Sources", "").split(";") if s.strip()]:
            note, sep, head = s.partition("#")
            if not sep or not note.strip() or not head.strip():
                errs.append(f"{where}: source {s!r} must be <note>#<H2 heading>")
            else:
                srcs.append((note.strip(), head.strip()))
        if not srcs:
            errs.append(f"{where}: Sources is empty")
        if not c.get("Archetype", ""):
            errs.append(f"{where}: Archetype name is empty")
        bp.archetypes.append(Archetype(
            aid, c.get("Archetype", ""), basis,
            [t.strip() for t in c.get("Topics", "").split(",") if t.strip()],
            srcs, typ, share, c.get("Seen in", ""), ex == "yes", c.get("Notes", "")))

    examined = bp.examined()
    if not examined:
        errs.append("table: no examined rows")
    else:
        total = sum(a.share for a in examined)
        if abs(total - 100) > 0.5:
            errs.append(f"shares: examined rows sum to {total:g}, not 100")
    p_rows = [a for a in examined if a.basis == "papers"]
    n_rows = [a for a in examined if a.basis == "notes"]
    if n_rows:
        shares = [a.share for a in n_rows]
        if max(shares) - min(shares) > 0.05:
            errs.append("shares: notes rows must have equal shares")
        if p_rows:
            if sum(shares) > 15.05:
                errs.append(f"shares: notes rows sum to {sum(shares):g}, more than 15")
            med = statistics.median(a.share for a in p_rows)
            for a in n_rows:
                if a.share > med + 0.05:
                    errs.append(f"row {a.id}: notes share {a.share:g} is above the papers median {med:g}")

    if vault is not None:
        cache: dict[str, dict | None] = {}
        for a in bp.archetypes:
            for note, head in a.sources:
                if note not in cache:
                    cache[note] = notes.section_hashes(vault, bp.semester, bp.module, note)
                hs = cache[note]
                if hs is None:
                    errs.append(f"row {a.id}: source note not found: Documents/{bp.semester}/{bp.module}/{note}.md")
                elif head not in hs:
                    errs.append(f"row {a.id}: no H2 heading {head!r} in {note}.md")
    return bp, errs
