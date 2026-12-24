"""Local, auditable CV evidence and city lookup. Never sends documents anywhere."""

import csv
import re
import shutil
import subprocess
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile

# Each key describes one concept. Add local terminology in profile.aliases.
ALIASES = {
    "software engineer": [
        "software developer",
        "softwareentwickler",
        "développeur logiciel",
    ],
    "full stack": ["full-stack", "fullstack"],
    "backend": ["back-end", "back end"],
    "frontend": ["front-end", "front end"],
    "data analyst": ["datenanalyst", "analyste de données"],
    "registered nurse": ["infirmier diplômé", "infirmière diplômée"],
    "project manager": ["projektleiter", "chef de projet"],
    "machine learning": ["maschinelles lernen", "apprentissage automatique"],
    "PostgreSQL": ["Postgres"],
    "React": ["React.js", "ReactJS"],
    "Node.js": ["NodeJS"],
    "Next.js": ["NextJS"],
    "TypeScript": ["Type Script"],
    "JavaScript": ["Java Script"],
    "Kubernetes": ["K8s"],
    "AWS": ["Amazon Web Services"],
    "Excel": ["Microsoft Excel"],
}
SKILLS = (
    "Python SQL Java C++ C# Swift Kotlin HTML CSS Docker Git Redis MongoDB "
    "FastAPI Django Flask Supabase pandas Vercel PyTorch TensorFlow GitLab "
    "Azure Tableau SAP Figma Jira UiPath Rust Go PowerShell"
).split() + [
    "React Native",
    "GitHub Actions",
    "Power BI",
    "machine learning",
    "PostgreSQL",
    "React",
    "Node.js",
    "Next.js",
    "TypeScript",
    "JavaScript",
    "Kubernetes",
    "AWS",
    "Excel",
]


def read_cv(path):
    path = Path(path).resolve()
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        if shutil.which("pdftotext"):
            return subprocess.run(
                ["pdftotext", "-enc", "UTF-8", str(path), "-"],
                capture_output=True,
                check=True,
                timeout=30,
            ).stdout.decode()
        try:
            from pypdf import PdfReader
        except ImportError as exc:
            raise ValueError(
                "Install Poppler or pypdf, or use an exported text CV"
            ) from exc
        return "\n".join(page.extract_text() or "" for page in PdfReader(path).pages)
    if suffix == ".docx":
        with ZipFile(path) as doc:
            if doc.getinfo("word/document.xml").file_size > 10_000_000:
                raise ValueError("DOCX document exceeds size limit")
            root = ElementTree.fromstring(doc.read("word/document.xml"))
        return "\n".join(
            "".join(t.text or "" for t in p.iterfind(".//{*}t"))
            for p in root.iterfind(".//{*}p")
        )
    if suffix in (".md", ".txt"):
        return path.read_text(encoding="utf8")
    raise ValueError("Use a text PDF, DOCX, TXT or Markdown CV")


def lookup(path, clean):
    """Return unambiguous city coordinates keyed by exact normalised name."""
    result = {}
    with open(path, encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            pos = [float(row["lat"]), float(row["lon"])]
            if not (-90 <= pos[0] <= 90 and -180 <= pos[1] <= 180):
                raise ValueError("Invalid city coordinates")
            for city in [row["city"], *row.get("aliases", "").split("|")]:
                name = clean(city)
                if name:
                    result[name] = pos if result.get(name, pos) == pos else None
    return result


def concepts(terms, text, clean, extra=None):
    families = {}
    for term, variants in {**ALIASES, **(extra or {})}.items():
        family = [term, *variants]
        for v in family:
            families[clean(v)] = family
    target = clean(text)
    matches = {}
    occupied = []
    used = set()
    for term in sorted(terms, key=len, reverse=True):
        family = families.get(clean(term), [term])
        group = clean(family[0])
        if not group or group in used:
            continue
        for variant in sorted(family, key=len, reverse=True):
            if not variant.strip():
                continue
            pattern = r"(?<![\w+#])" + re.escape(clean(variant)) + r"(?![\w+#])"
            spans = [
                m.span()
                for m in re.finditer(pattern, target)
                if all(m.end() <= a or m.start() >= b for a, b in occupied)
            ]
            if spans:
                # Repetition of a longer phrase cannot establish a second skill.
                occupied.extend(spans)
                matches[term] = variant
                used.add(group)
                break
    return matches


def extract(path, profile, clean):
    text = read_cv(path)
    if not text.strip():
        raise ValueError("No text found. Use OCR or provide a text export.")
    vocab = [*profile.get("skills", []), *profile.get("skill_vocabulary", []), *SKILLS]
    # Suggestions only. Do not silently promote mentions to verified skills.
    return concepts(vocab, text, clean, profile.get("aliases"))
