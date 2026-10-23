#!/usr/bin/env python3
"""Download the SwitchBot app's "Sweeper" React Native bundle and print code around search terms.

The bundle lands in rn_bundle/ (gitignored) and is only ever read as text.

    uv run python tools/fetch_bundle.py [--terms a,b,c] [--skip-download] [--width 260] [--limit 8]
"""

from __future__ import annotations

import argparse
import asyncio
import io
import zipfile
from pathlib import Path

from s20map.config import Settings
from s20map.switchbot.client import SwitchBotClient

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "rn_bundle"
PLUGIN = "Sweeper"
DEFAULT_TERMS = ["updateMap(", "roomMergeOrDivision", "setMapRotation(", "getS3Policy", "functionID:10"]


async def download() -> Path:
    settings = Settings(data_dir=ROOT / "data")
    username, password = settings.switchbot_credentials
    async with SwitchBotClient(username, password, session_path=settings.data_dir / "session.json") as client:
        plugins = await client.rn_plugins()
        match = next((p for p in plugins if p.get("rnPluginName") == PLUGIN), None)
        if not match:
            raise SystemExit(f"{PLUGIN} not offered; got {[p.get('rnPluginName') for p in plugins]}")
        version = match["rnPluginVersion"]
        print(f"{PLUGIN} {version}: downloading")
        data = await client.download(await client.rn_plugin_download_url(PLUGIN, version))
    OUT.mkdir(exist_ok=True)
    (OUT / f"{PLUGIN}-{version}.zip").write_bytes(data)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        archive.extractall(OUT / "unpacked")
    for nested in list((OUT / "unpacked").rglob("*.zip")):
        with zipfile.ZipFile(nested) as archive:
            archive.extractall(nested.with_suffix(""))
    return biggest_bundle()


def biggest_bundle() -> Path:
    candidates = [p for pat in ("*.bundle", "*.jsbundle", "*.js", "*.hbc") for p in OUT.rglob(pat)]
    if not candidates:
        raise SystemExit(f"No JS bundle under {OUT}")
    return max(candidates, key=lambda p: p.stat().st_size)


def snippets(bundle: Path, terms: list[str], width: int, limit: int) -> str:
    text = bundle.read_text(encoding="utf-8", errors="replace")
    out = [f"bundle: {bundle} ({len(text):,} chars)"]
    for term in terms:
        positions, start = [], 0
        while len(positions) < limit and (idx := text.find(term, start)) >= 0:
            positions.append(idx)
            start = idx + len(term)
        out.append(f"\n===== {term!r}: {text.count(term)} occurrence(s) =====")
        for idx in positions:
            out.append(f"\n@{idx}:\n{text[max(0, idx - width) : idx + len(term) + width]}\n")
    return "\n".join(out)


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--terms")
    parser.add_argument("--skip-download", action="store_true")
    parser.add_argument("--width", type=int, default=260)
    parser.add_argument("--limit", type=int, default=8)
    args = parser.parse_args()

    bundle = biggest_bundle() if args.skip_download else asyncio.run(download())
    terms = [t for t in (args.terms.split(",") if args.terms else DEFAULT_TERMS) if t]
    report = snippets(bundle, terms, args.width, args.limit)
    (OUT / "snippets.txt").write_text(report)
    print(report)


if __name__ == "__main__":
    main()
