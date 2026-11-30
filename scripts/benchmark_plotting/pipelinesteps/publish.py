"""Write a batch: staging dir -> figures -> manifest.json -> atomic rename -> index.html."""
import html
import json
import re
import shutil
import stat
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import matplotlib.pyplot as plt


def batch_name(output_dir: Path, description: str) -> str:
    # Timestamp plus description; a numeric suffix keeps the name unique.
    description = re.sub(r"[^A-Za-z0-9_.=-]+", "-", description).strip("-")
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%SZ")
    name = f"{stamp}_{description}" if description else stamp
    unique, suffix = name, 0
    while (Path(output_dir) / unique).exists():
        suffix += 1
        unique = f"{name}_{suffix:02d}"
    return unique


def publish(output_dir: Path, name: str, figures: dict, manifest: dict) -> Path:
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".plotting-", dir=output_dir))
    try:
        # Save every figure into the staging directory and release it.
        for relative_path, figure in figures.items():
            target = staging / relative_path
            target.parent.mkdir(parents=True, exist_ok=True)
            figure.savefig(target, dpi=160, bbox_inches="tight")
            plt.close(figure)

        # Manifest next to the figures.
        manifest = {**manifest, "batch_id": name, "generated_at": datetime.now(timezone.utc).isoformat(),
                    "figures": sorted(figures)}
        (staging / "manifest.json").write_text(json.dumps(manifest, indent=2, default=str) + "\n", encoding="utf-8")

        # The staging directory starts private; published batches follow their parent's permissions.
        staging.chmod(stat.S_IMODE(output_dir.stat().st_mode))
        final = output_dir / name
        staging.rename(final)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    write_index(output_dir)
    return final


def read_manifests(output_dir: Path) -> list[dict]:
    # Every batch manifest below the output directory, newest first; staging directories are skipped.
    records, skipped = [], 0
    for path in sorted(Path(output_dir).rglob("manifest.json")):
        relative = path.relative_to(output_dir)
        if any(part.startswith(".") for part in relative.parts):
            continue
        try:
            manifest = json.loads(path.read_text(encoding="utf-8"))
            record = {key: manifest[key] for key in ("batch_id", "generated_at", "kind", "config", "notices", "figures")}
        except (OSError, ValueError, KeyError, TypeError):
            skipped += 1
            continue
        record["folder"] = relative.parent.as_posix()
        records.append(record)
    if skipped:
        print(f"Index skipped {skipped} manifest(s) not in the current format", file=sys.stderr)
    return sorted(records, key=lambda record: record["generated_at"], reverse=True)


def index_row(record: dict) -> str:
    # One table row: name, time, kind, settings, notices, figure links.
    config = record["config"]
    summary = "; ".join(f"{key}: {', '.join(map(str, config[key]))}" for key in ("metrics", "plots") if key in config)
    links = " ".join(f'<a href="{html.escape(record["folder"] + "/" + figure)}">{html.escape(figure)}</a>'
                     for figure in record["figures"])
    notices = "<br>".join(html.escape(notice) for notice in record["notices"]) or "none"
    return ("<tr>"
            f'<td><a href="{html.escape(record["folder"] + "/manifest.json")}">{html.escape(record["batch_id"])}</a></td>'
            f'<td>{html.escape(record["generated_at"])}</td><td>{html.escape(record["kind"])}</td>'
            f'<td>{html.escape(summary)}<details><summary>config</summary><pre>{html.escape(json.dumps(config, indent=1, default=str))}</pre></details></td>'
            f"<td>{notices}</td><td>{links}</td></tr>")


def write_index(output_dir: Path) -> Path:
    # Rescan the manifests and rewrite index.html atomically.
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    rows = "\n".join(index_row(record) for record in read_manifests(output_dir))
    document = ('<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Benchmark plots</title>'
                "<style>body{font-family:sans-serif;margin:24px}table{border-collapse:collapse}"
                "td,th{border:1px solid #ccc;padding:6px;vertical-align:top;font-size:13px}"
                "pre{font-size:11px}</style></head><body><h1>Benchmark plots</h1><table>"
                "<tr><th>Batch</th><th>Generated</th><th>Kind</th><th>Settings</th><th>Notices</th><th>Figures</th></tr>"
                f"\n{rows}\n</table></body></html>\n")
    temporary = output_dir / ".index.html.tmp"
    temporary.write_text(document, encoding="utf-8")
    temporary.chmod(0o644)
    temporary.replace(output_dir / "index.html")
    return output_dir / "index.html"
