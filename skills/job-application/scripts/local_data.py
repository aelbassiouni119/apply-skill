"""Optional, offline word embeddings and GeoNames populated-place import."""

import argparse
import csv
import json
import math
import re
import tempfile
from pathlib import Path


def import_places(source, destination):
    """Stream an unzipped cities*.txt file. Keep ambiguous names for lookup."""
    count = 0
    with source.open(encoding="utf-8-sig") as data, tempfile.NamedTemporaryFile(
        mode="w", encoding="utf8", newline="", dir=destination.parent, delete=False
    ) as out:
        temp = Path(out.name)
        try:
            writer = csv.writer(out)
            writer.writerow(["city", "lat", "lon", "aliases"])
            for n, line in enumerate(data, 1):
                fields = line.rstrip("\r\n").split("\t")
                if len(fields) != 19:
                    raise ValueError(f"Expected 19 GeoNames fields on line {n}")
                if fields[6] != "P":
                    continue
                _, name, ascii_name, _, lat, lon, _, _, country, _, region = fields[:11]
                if not name or not (
                    -90 <= float(lat) <= 90 and -180 <= float(lon) <= 180
                ):
                    raise ValueError(f"Invalid place on line {n}")
                aliases = [
                    ascii_name,
                    f"{name} {country}",
                    f"{name} {region} {country}",
                ]
                writer.writerow([name, lat, lon, "|".join(aliases)])
                count += 1
            if not count:
                raise ValueError("No populated places")
            out.close()
            temp.replace(destination)
        finally:
            temp.unlink(missing_ok=True)
    return count


def load_vectors(path, clean):
    raw = json.loads(path.read_text(encoding="utf8"))
    if not isinstance(raw, dict) or not raw:
        raise ValueError("Expected a word-to-vector JSON object")
    result = {}
    size = None
    for word, vector in raw.items():
        if (
            not isinstance(vector, list)
            or not vector
            or len(vector) != (size or len(vector))
            or any(type(x) not in (int, float) for x in vector)
        ):
            raise ValueError(
                "Vectors must have equal nonzero dimensions and numeric entries"
            )
        size = len(vector)
        norm = math.hypot(*vector)
        if not norm or not math.isfinite(norm):
            raise ValueError("Expected finite nonzero vectors")
        result[clean(word)] = [v / norm for v in vector]
    return result


def related(vectors, targets, text, clean):
    """Best distinct word pair. Repetition cannot increase cosine similarity."""

    def known(value):
        return set(re.findall(r"[\w+#]+", clean(value))).intersection(vectors)

    best = (0.0, "", "")
    words = known(text)
    for term in known(" ".join(targets)):
        for word in words - {term}:
            score = sum(a * b for a, b in zip(vectors[term], vectors[word]))
            best = max(best, (score, term, word))
    score, term, word = best
    if score > 0:
        return dict(target=term, listing=word, cosine=round(score, 4))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Convert local GeoNames cities text to CSV"
    )
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    try:
        print(import_places(args.source, args.destination), "places")
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
